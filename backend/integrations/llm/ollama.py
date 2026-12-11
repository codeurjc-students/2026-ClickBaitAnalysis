"""Backend del modelo de lenguaje: el servidor Ollama de la GPU (`OllamaClient`).

Implementa `LLMBackend` contra la API de chat de Ollama. En despliegue se llega
por el túnel inverso de #181, en `host.docker.internal:11434` desde el
contenedor de la API, y Ollama sólo está arrancado mientras alguien tiene
abierta una sesión con `gpu-sesion`: «apagado» es su estado normal, no una
avería.

Dos caminos, a propósito:

- **El chat pasa por `BaseAPI.make_request`**, como `nlp/remote.py`: hereda los
  mensajes públicos de #89 y el log `api.call`. Y NO reintenta: una llamada al
  modelo cuesta segundos de GPU, y repetirla tras un timeout la duplicaría.
- **La disponibilidad no**, porque `make_request` convierte cualquier fallo en
  una frase, y aquí hace falta saber QUÉ pasó: una conexión rechazada significa
  que nadie escucha, que la sesión está cerrada. Va con `httpx` directamente.

No lee `settings`: recibe su configuración, como los detectores NLP (#119). Y
`num_ctx` va SIEMPRE explícito: Ollama 0.34.2 elige el suyo según la VRAM
(32.768 en la A40, #181), y con uno pequeño recorta el catálogo de
herramientas sin avisar (spike rehecho en la A40, PR #176).

La temperatura y el `presence_penalty` se mandan si se dan (#192); si no, decide
el Modelfile del modelo. La factoría los da siempre, así que el agente los
manda siempre. Que aquí sean opcionales es para los guiones de `spikes/` que
se midieron sin mandarlos: repetirlos tiene que seguir midiendo lo mismo.

El tope de salida (`num_predict`, #208) también se manda sólo si se da: cuenta
el razonamiento y la respuesta. Cuando Ollama para por él, o por la ventana
llena, lo dice con `done_reason: "length"`, y la respuesta sale marcada como
`truncated`: puede traer media frase que parecería una respuesta entera.

**En vivo sólo si alguien escucha** (`on_chunk`): entonces se pide con
`stream: True` y se avisa de cada trozo, y al final se monta lo mismo que daría
la respuesta entera, así que el agente recibe la misma `LLMResponse`. Sin
`on_chunk` va el camino de siempre, por `make_request`: los guiones de
`spikes/` llaman así, y repetirlos tiene que seguir midiendo lo mismo.
"""

import asyncio
import json
import traceback

import httpx
import structlog

from backend.core.base_api import BaseAPI
from backend.core.errors import describe_http_response, public_message
from backend.core.models import ToolResult
from backend.integrations.llm.base import (
    Availability,
    LLMBackend,
    LLMResponse,
    Message,
    OnChunk,
    ToolCall,
    ToolSpec,
)

log = structlog.get_logger()

# La disponibilidad se pregunta cada vez que hace falta: una conexión rechazada
# se sabe en 0,1 ms (#181). Si en dos segundos no contesta, para quien espera es
# lo mismo que apagado.
AVAILABILITY_CUTOFF = 2.0


class OllamaClient(BaseAPI, LLMBackend):
    MAX_RETRIES = 0

    def __init__(
        self,
        url: str,
        model: str,
        *,
        num_ctx: int,
        keep_alive: str,
        timeout: float,
        temperature: float | None = None,
        presence_penalty: float | None = None,
        num_predict: int | None = None,
    ) -> None:
        super().__init__()
        # `make_request` compone `BASE_URL + endpoint`: sin la barra final, la
        # ruta quedaría pegada al puerto.
        self.BASE_URL = url.rstrip("/") + "/"
        self.TIMEOUT = timeout
        self.model = model
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.temperature = temperature
        self.presence_penalty = presence_penalty
        self.num_predict = num_predict

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        think: bool = False,
        on_chunk: OnChunk | None = None,
    ) -> ToolResult:
        body: dict = {
            "model": self.model,
            "messages": [_message_to_ollama(message) for message in messages],
            "stream": on_chunk is not None,
            "think": think,
            "keep_alive": self.keep_alive,
            "options": self._options(),
        }
        if tools:
            body["tools"] = [_tool_to_ollama(tool) for tool in tools]

        result = (
            await self.make_request("api/chat", "POST", json=body)
            if on_chunk is None
            else await self._live(body, on_chunk)
        )
        if not result.success:
            return result

        try:
            return ToolResult.ok(_read_response(result.unwrap()))
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            # La respuesta cruda va al log y NO a la salida pública: un fallo
            # que viaja como valor se publica tal cual, así que lo sanea quien
            # lo crea (#185).
            log.warning(
                "llm.respuesta_inesperada",
                modelo=self.model,
                tipo=type(error).__name__,
                detalle=str(error),
                respuesta=str(result.data)[:1000],
            )
            return ToolResult.fail(f"El modelo `{self.model}` {public_message(error)}.")

    async def _live(self, body: dict, on_chunk: OnChunk) -> ToolResult:
        """`make_request` con `stream: True`: avisa de cada trozo y devuelve lo
        que habría devuelto la respuesta entera, con las mismas frases públicas
        y los mismos registros, y sin reintentos.

        El corte cuenta la llamada ENTERA, como sin stream: el de httpx sólo
        mediría el silencio entre dos trozos. El texto llega repartido y las
        llamadas a herramientas en sus trozos; las medidas y `done_reason`, en
        la última línea, la de `done`.
        """
        text: list[str] = []
        calls: list[dict] = []
        last: dict = {}
        try:
            async with (
                self._limiter,
                asyncio.timeout(self.TIMEOUT),
                httpx.AsyncClient(timeout=self.TIMEOUT) as client,
                client.stream(
                    "POST", f"{self.BASE_URL}api/chat", json=body
                ) as response,
            ):
                self._call_count += 1
                if response.is_error:
                    await response.aread()  # el registro de abajo lee el cuerpo
                    response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    last = json.loads(line)
                    message = last.get("message") or {}
                    chunk = message.get("content") or ""
                    reasoning = message.get("thinking") or ""
                    if chunk or reasoning:
                        on_chunk(chunk, reasoning)
                    text.append(chunk)
                    calls.extend(message.get("tool_calls") or [])
                if not last.get("done"):
                    # Una línea de error de Ollama acaba aquí: va al registro,
                    # no a la frase pública (#89).
                    raise ValueError(f"sin la línea final: {str(last)[:1000]}")
                log.info(
                    "api.call",
                    api=type(self).__name__,
                    endpoint="api/chat",
                    call_count=self._call_count,
                    remaining_quota=self._remaining,
                )
        except (TimeoutError, httpx.TimeoutException) as error:
            log.warning(
                "api.timeout",
                api=type(self).__name__,
                endpoint="api/chat",
                detalle=str(error),
            )
            return ToolResult.fail(
                f"La llamada a la API externa {public_message(error)}."
            )
        except httpx.HTTPStatusError as error:
            log.warning(
                "api.error_http",
                api=type(self).__name__,
                endpoint="api/chat",
                status=error.response.status_code,
                cuerpo=error.response.text[:1000],
            )
            return ToolResult.fail(
                f"La API externa respondió {describe_http_response(error)}."
            )
        except Exception as error:
            log.warning(
                "api.error",
                api=type(self).__name__,
                endpoint="api/chat",
                tipo=type(error).__name__,
                detalle=str(error),
                traza="".join(traceback.format_exception(error)),
            )
            return ToolResult.fail(
                f"La llamada a la API externa {public_message(error)}."
            )

        message = last.get("message") or {}
        return ToolResult.ok(
            {
                **last,
                "message": {
                    **message,
                    "content": "".join(text),
                    "tool_calls": calls,
                },
            }
        )

    def _options(self) -> dict:
        options: dict = {"num_ctx": self.num_ctx}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if self.presence_penalty is not None:
            options["presence_penalty"] = self.presence_penalty
        if self.num_predict is not None:
            options["num_predict"] = self.num_predict
        return options

    async def availability(self) -> Availability:
        try:
            async with httpx.AsyncClient(timeout=AVAILABILITY_CUTOFF) as client:
                version = await client.get(f"{self.BASE_URL}api/version")
                version.raise_for_status()
                labels = await client.get(f"{self.BASE_URL}api/tags")
                labels.raise_for_status()
                names = {model["name"] for model in labels.json()["models"]}
        except httpx.ConnectError as error:
            if _refused(error):
                return Availability(
                    "unreachable",
                    "El asistente está apagado: el servidor del modelo se arranca "
                    "bajo demanda y ahora no está en marcha.",
                    self.model,
                )
            return self._unavailable(error)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
            return self._unavailable(error)

        if _with_tag(self.model) not in {_with_tag(name) for name in names}:
            return Availability(
                "model_missing",
                f"El servidor del modelo está en marcha, pero no tiene `{self.model}`.",
                self.model,
            )
        return Availability("available", "El asistente está disponible.", self.model)

    def _unavailable(self, error: Exception) -> Availability:
        log.warning(
            "llm.disponibilidad.fallo",
            url=self.BASE_URL,
            tipo=type(error).__name__,
            detalle=str(error),
        )
        return Availability(
            "unreachable",
            f"La consulta al servidor del modelo {public_message(error)}.",
            self.model,
        )


def _refused(error: BaseException) -> bool:
    """Si en la cadena de causas hay una conexión rechazada.

    Es lo único que significa «nadie escucha»: la máquina contesta, pero no hay
    ningún Ollama detrás (#181). Un nombre que no resuelve también da
    `ConnectError`, y decir entonces «está apagado» sería mentir: es un fallo
    de configuración. Por eso sólo este caso recibe la frase de la sesión.
    """
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, ConnectionRefusedError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _with_tag(name: str) -> str:
    """`qwen3.5` y `qwen3.5:latest` son el mismo modelo para Ollama."""
    return name if ":" in name else f"{name}:latest"


def _message_to_ollama(message: Message) -> dict:
    output: dict = {"role": message["role"], "content": message["content"]}
    if "tool_calls" in message:
        output["tool_calls"] = [
            {"function": {"name": call["name"], "arguments": call["arguments"]}}
            for call in message["tool_calls"]
        ]
    if "tool_name" in message:
        output["tool_name"] = message["tool_name"]
    return output


def _tool_to_ollama(tool: ToolSpec) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": tool["parameters"],
        },
    }


def _read_response(data: dict) -> LLMResponse:
    message = data["message"]
    calls: list[ToolCall] = []
    for call in message.get("tool_calls") or []:
        function = call["function"]
        arguments = function.get("arguments") or {}
        # Ollama los manda como objeto; otros servidores, como texto JSON.
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict):
            raise TypeError(f"argumentos de «{function['name']}» sin forma de objeto")
        calls.append({"name": function["name"], "arguments": arguments})

    return {
        "content": message.get("content") or "",
        "tool_calls": calls,
        "metrics": {
            # `None` si no viene, y no 0: un cero inventado se leería como «no
            # leyó nada».
            "prompt_tokens": data.get("prompt_eval_count"),
            "output_tokens": data.get("eval_count"),
            "load_s": data.get("load_duration", 0) / 1e9,
            "total_s": data.get("total_duration", 0) / 1e9,
        },
        "truncated": data.get("done_reason") == "length",
    }
