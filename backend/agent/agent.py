"""El agente conversacional: el bucle de *tool calling* sobre el descubrimiento
MCP (#188, R13).

Recibe una consulta y el texto de los turnos anteriores, descubre las
herramientas por MCP, deja que el modelo pida las que necesite, las ejecuta y le
devuelve los resultados, hasta que responde o se agotan las vueltas. El
esqueleto es el del spike (`spikes/tool_calling_fase3.py`); el plano, §12 de
`docs/arquitectura.md`.

Lo que no se deduce leyendo el bucle:

- **El veredicto no pasa por aquí** (R13.4). El modelo narra; las tarjetas
  salen del resultado de cada herramienta, que va ENTERO a la traza. Lo que lee
  el modelo se puede recortar (`max_result_chars`) y lleva las cifras con tres
  decimales (`decimals_for_the_model`); la traza, nunca.
- **No lee `settings`**: recibe backend, servidores, prompt y cortes en
  `AgentConfig` (regla de #119), y `tests/test_architecture.py` lo vigila. Lo
  monta la API, en `api/chat.py` (#189).
- **Avisa de cada paso según ocurre**, con `on_step`, y no sabe quién escucha:
  la API lo usa para que la traza crezca mientras la interfaz la lee. Con
  `on_text`, avisa también de cada trozo que escribe el modelo, con el número
  de su vuelta: es lo que deja ver la respuesta según se escribe.
- **Un error de una herramienta vuelve al modelo como resultado**, para que
  pueda corregir los argumentos o contarlo, y va a la traza como mensaje
  público. Lo imprevisto se registra entero ANTES de publicar la frase (#89).
- **Cada herramienta se ejecuta en el servidor que la publicó**, no buscándola
  en todos: `execute_tool` recorre los servidores en orden, y hasta #292 uno
  caído lo hacía fallar antes de llegar al bueno. Ahora lo salta, pero el
  catálogo ya dice dónde está cada herramienta, y preguntar a los demás costaría
  una conexión por servidor. Por eso el catálogo se descubre una vez por
  consulta y guarda de dónde vino cada herramienta.
- **Como mucho seis vueltas**, como en el spike. Agotadas, termina con la traza
  entera y sin narración, y las tarjetas salen igual (R6.13). La vuelta en
  que se le pide la respuesta (#208) cuenta dentro de las seis.
- **Una respuesta cortada no se da por buena** (#208): si el servidor la paró
  por un límite con media frase escrita, publicarla como entera sería un fallo
  silencioso. Acaba como vacía, que la pantalla ya sabe enseñar.
- **El modelo razona antes de contestar (`think=True`), y es explícito.**
  Medido en la A40 el 2026-09-26 (`spikes/agente_a40.py`): sin razonar, el 27B
  eligió bien 13 de 26 consultas y en los fallos **se inventó el resultado de
  las herramientas sin llamarlas**, con posiciones y probabilidades falsas.
  Razonando, 25/26. Sin mandar el campo, como el spike, también 25/26 y con
  una salida parecida: todo indica que Ollama razona por defecto con este
  modelo, y que el spike se midió así sin saberlo. Se escribe igualmente, como
  `num_ctx`, para no depender del defecto.
- **Las descripciones se envían sin la sangría del docstring**, que FastMCP
  manda tal cual: son espacios que el modelo paga en cada petición y no dicen
  nada. Lo que enseña la pantalla de Sistema no cambia.
"""

import functools
import inspect
import json
import math
import time
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from backend.agent.trace import (
    AgentResult,
    FinalStatus,
    Step,
    ToolStep,
    Turn,
)
from backend.core.errors import describe_error, public_message
from backend.core.mcp import tools
from backend.integrations.llm.base import (
    LLMBackend,
    LLMResponse,
    Message,
    ToolCall,
    ToolSpec,
)

log = structlog.get_logger()

# El cortafuegos del spike: un agente que no converge no debe girar sin fin. En
# el spike, los bucles completos no pasaron de 2–3 vueltas.
MAX_ROUNDS = 6

NO_TOOLS = (
    "No se pudo consultar ninguna herramienta, así que el asistente no tiene con "
    "qué analizar."
)

# Va como mensaje de sistema justo antes de la consulta, sólo si hay historial
# (#192). Ollama 0.34.2 pinta un mensaje de sistema que no es el primero en su
# sitio, con el renderizador de `qwen3.5`.
HISTORY_NOTICE = (
    "Los turnos anteriores de esta conversación sólo conservan el texto de tus "
    "respuestas: los resultados de las herramientas en que se basaban ya no "
    "están, y no sirven para esta consulta. Todo veredicto, cifra, pista o "
    "categoría que des ahora tiene que salir de una herramienta llamada en este "
    "turno. Si se pide analizar un titular, llama a las herramientas aunque ya "
    "hayas analizado otros antes."
)

# Lo que devuelve, en el historial, cada herramienta de un turno anterior: el
# nombre de la llamada sí llega (`Turn.tools`), su resultado no (#192).
RESULT_FROM_ANOTHER_TURN = "(Resultado de un turno anterior: ya no está disponible.)"

# Lo que se le dice cuando contesta sin texto, o cortado (#208). Va como
# mensaje de sistema, como el aviso del historial: no lo escribió la persona.
ASK_FOR_ANSWER = (
    "No has escrito la respuesta. Escríbela ahora para el usuario, con lo que ya "
    "tienes."
)


@dataclass(frozen=True)
class AgentConfig:
    """Todo lo que el agente necesita, dado por quien lo monta.

    Dos cortes y no uno, como en la API: descubrir tarda milésimas, y ejecutar
    puede tener que cargar un modelo la primera vez (`mcp_execute_timeout`).

    `max_result_chars` acota lo que el MODELO lee de cada resultado, y va
    `None`, entero, por lo medido en la A40: el bucle más largo (una noticia y
    su análisis completo) llegó a 5.842 de 8.192 tokens; y recortando a 1.500
    caracteres, como el spike, el corte cayó en mitad de un valor —el modelo
    leyó `"incoherent": fa`— y dejó fuera el umbral y el veredicto global, y
    el modelo llamó «incoherente» a una similitud de 0,311 con umbral 0,3. Se
    conserva para poder reproducir esa medida.

    `decimals_for_the_model` redondea las cifras que LEE el modelo (#192): las
    copiaba enteras («0,9996088089831324») y hacían la respuesta ilegible, y
    pedirle en el prompt que redondee no lo garantiza. Tres decimales conservan
    lo que decide —una similitud de 0,311 frente al umbral de 0,3— y lo que no
    es 0 ni 1 no se redondea a 0 ni a 1, para no leer una certeza que la
    herramienta no dio. `None` lo desactiva, para medir con y sin.

    `history_notice` le recuerda al modelo, cuando hay turnos anteriores, que
    de ellos sólo queda el texto (#192). Con historial se inventaba el análisis:
    trajo la noticia y narró un veredicto con cifras falsas sin llamar a
    ninguna señal en 4 de 10 conversaciones, y en 0 de 12 sin historial. Lo
    que ve de los turnos anteriores son respuestas con veredictos y ninguna
    llamada delante, y las imita. `None` lo desactiva, para medir con y sin.

    `ask_for_answer_if_empty` es el texto con que se le pide la respuesta, una
    vez por conversación, cuando contesta sin texto o cortado (#208). Con
    historial, 3 de 57 conversaciones acabaron vacías en #192: el modelo
    escribió la respuesta dentro del razonamiento y no la sacó. Medido en la
    A40 repitiendo la vuelta exacta que falló, rescató las 6 vacías 5 de 5; y
    en la comprobación final, con el tope de salida, las vacías bajaron de 5 a
    2 de 40 (`spikes/fidelidad.py`, 2026-10-04). `None` lo desactiva, para
    medir con y sin.
    """

    backend: LLMBackend
    servers: Sequence[str]
    prompt: str
    discovery_timeout: float
    execute_timeout: float
    max_rounds: int = MAX_ROUNDS
    think: bool = True
    max_result_chars: int | None = None
    decimals_for_the_model: int | None = 3
    history_notice: str | None = HISTORY_NOTICE
    ask_for_answer_if_empty: str | None = ASK_FOR_ANSWER


# Cada herramienta del catálogo, con la URL del servidor que la publicó.
Catalog = dict[str, tuple[ToolSpec, str]]


async def respond(
    query: str,
    history: Sequence[Turn],
    config: AgentConfig,
    on_step: Callable[[Step], None] | None = None,
    on_text: Callable[[int, str, str], None] | None = None,
) -> AgentResult:
    """Contesta una consulta usando las herramientas que el modelo pida."""
    start = time.perf_counter()
    steps: list[Step] = []

    def record(step: Step) -> None:
        steps.append(step)
        if on_step is not None:
            on_step(step)

    def finish(
        status: FinalStatus, rounds: int, answer: str = "", detail: str | None = None
    ) -> AgentResult:
        total = time.perf_counter() - start
        log.info(
            "agent.fin",
            estado=status,
            vueltas=rounds,
            herramientas=sum(step["kind"] == "tool" for step in steps),
            total_s=round(total, 2),
        )
        return {
            "status": status,
            "answer": answer,
            "detail": detail,
            "steps": steps,
            "rounds": rounds,
            "total_s": total,
        }

    catalog = await _discover(config)
    if not catalog:
        return finish("failed", rounds=0, detail=NO_TOOLS)
    tools = [tool_spec for tool_spec, _ in catalog.values()]

    notice: list[Message] = (
        [{"role": "system", "content": config.history_notice}]
        if history and config.history_notice
        else []
    )
    messages: list[Message] = [
        {"role": "system", "content": config.prompt},
        *(message for turn in history for message in _previous_turn(turn)),
        *notice,
        {"role": "user", "content": query},
    ]

    answer_requested = False
    for round_number in range(1, config.max_rounds + 1):
        result = await config.backend.chat(
            messages,
            tools,
            think=config.think,
            on_chunk=None
            if on_text is None
            else functools.partial(on_text, round_number),
        )
        if not result.success:
            # El cliente ya lo redactó para publicarse (#185).
            return finish("failed", rounds=round_number, detail=result.error)

        response: LLMResponse = result.unwrap()
        requested = [call["name"] for call in response["tool_calls"]]
        record(
            {
                "kind": "model",
                "round": round_number,
                "content": response["content"],
                "tool_calls": requested,
                "metrics": response["metrics"],
            }
        )
        log.info(
            "agent.vuelta",
            vuelta=round_number,
            pide=requested,
            prompt_tokens=response["metrics"]["prompt_tokens"],
            total_s=round(response["metrics"]["total_s"], 2),
        )

        if not response["tool_calls"]:
            if response["content"].strip() and not response["truncated"]:
                return finish(
                    "answered", rounds=round_number, answer=response["content"]
                )
            # Vacía o cortada (#208): se le pide la respuesta una vez, si
            # quedan vueltas; si no, termina como vacía.
            if (
                config.ask_for_answer_if_empty
                and not answer_requested
                and round_number < config.max_rounds
            ):
                answer_requested = True
                log.info(
                    "agent.respuesta_pedida",
                    vuelta=round_number,
                    motivo="cortada" if response["truncated"] else "vacia",
                )
                messages.append({"role": "assistant", "content": response["content"]})
                messages.append(
                    {"role": "system", "content": config.ask_for_answer_if_empty}
                )
                continue
            return finish("empty_answer", rounds=round_number)

        messages.append(
            {
                "role": "assistant",
                "content": response["content"],
                "tool_calls": response["tool_calls"],
            }
        )
        for call in response["tool_calls"]:
            step = await _execute(call, round_number, catalog, config.execute_timeout)
            record(step)
            messages.append(
                {
                    "role": "tool",
                    "tool_name": call["name"],
                    "content": _for_the_model(
                        step, config.max_result_chars, config.decimals_for_the_model
                    ),
                }
            )

    return finish("max_rounds", rounds=config.max_rounds)


def _previous_turn(turn: Turn) -> list[Message]:
    """Un turno del historial, como lo leerá el modelo.

    Una respuesta que usó herramientas va con sus llamadas delante —sin
    argumentos— y un resultado que dice que ya no está, que es la forma que
    tuvo cuando se generó (#192). Sin `tools`, sólo el texto, como hasta #192.
    """
    names = turn.get("tools") or []
    if turn["role"] != "assistant" or not names:
        return [{"role": turn["role"], "content": turn["content"]}]
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"name": name, "arguments": {}} for name in names],
        },
        *(
            {"role": "tool", "tool_name": name, "content": RESULT_FROM_ANOTHER_TURN}
            for name in names
        ),
        {"role": "assistant", "content": turn["content"]},
    ]


async def _discover(config: AgentConfig) -> Catalog:
    """El catálogo de todos los servidores que respondan; los caídos se saltan.

    Si dos servidores publican el mismo nombre, gana el primero de la lista: es
    el mismo orden en que los recorre `execute_tool`.
    """
    catalogs = await tools.discover_all(config.servers, config.discovery_timeout)
    found: Catalog = {}
    for url, catalog in zip(config.servers, catalogs, strict=True):
        if isinstance(catalog, BaseException):
            log.warning(
                "agent.servidor_inalcanzable",
                url=url,
                motivo=describe_error(catalog),
            )
            continue
        for tool in catalog.tools:
            tool_spec: ToolSpec = {
                "name": tool.name,
                "description": inspect.cleandoc(tool.description or ""),
                "parameters": tool.inputSchema,
            }
            found.setdefault(tool.name, (tool_spec, url))
    return found


async def _execute(
    call: ToolCall, round_number: int, catalog: Catalog, cutoff: float
) -> ToolStep:
    """Ejecuta una herramienta y cuenta cómo fue, sin lanzar nunca.

    Cada final posible acaba en un paso: el modelo necesita saber qué pasó para
    corregirse, y la interfaz, para enseñarlo. Los mensajes de error son
    públicos, así que nunca llevan el texto de una excepción de librería (#163).
    """
    name, arguments = call["name"], call["arguments"]
    start = time.perf_counter()
    server: str | None = None
    data = None
    error: str | None = None

    if name not in catalog:
        error = f"No hay ninguna herramienta llamada «{name}» en el catálogo."
    else:
        _, url = catalog[name]
        try:
            invocation = await tools.execute_tool(
                name, arguments, servers=[url], timeout=cutoff
            )
        except tools.InvalidArguments as problems:
            # El mismo texto que publica el 422 de `/tools/{name}/execute`: son
            # los mensajes del validador sobre los argumentos del propio modelo.
            error = f"Los argumentos no encajan en el esquema de «{name}»: {problems}"
        except tools.ToolTimeout:
            error = f"«{name}» tardó demasiado en responder."
        except tools.ServerUnavailable:
            # Cayó entre el catálogo y la llamada (R1.8, #292). Hasta #292 su
            # error de conexión llegaba aquí como imprevisto.
            error = f"«{name}»: el servidor que la publicó no responde."
        except tools.ToolNotFound:
            error = f"«{name}» ya no está en el servidor que la publicó."
        except Exception as exception:
            log.error(
                "agent.herramienta.imprevisto",
                herramienta=name,
                tipo=type(exception).__name__,
                detalle=str(exception),
                traza="".join(traceback.format_exception(exception)),
            )
            error = f"«{name}» {public_message(exception)}."
        else:
            server = invocation.server
            if invocation.result.success:
                data = invocation.result.data
            else:
                # Las herramientas lanzan mensajes ya redactados para publicarse
                # (#89, #185); `_read` sólo trae ésos, y lo demás lo cambia por
                # una frase pública (#301).
                error = invocation.result.error or f"«{name}» falló sin decir por qué."

    duration = time.perf_counter() - start
    log.info(
        "agent.herramienta",
        herramienta=name,
        estado="error" if error else "ok",
        duracion_s=round(duration, 2),
    )
    return {
        "kind": "tool",
        "round": round_number,
        "name": name,
        "arguments": arguments,
        "status": "error" if error else "ok",
        "data": data,
        "error": error,
        "server": server,
        "duration_s": duration,
    }


def _for_the_model(step: ToolStep, max_chars: int | None, decimals: int | None) -> str:
    """Lo que el modelo lee de un resultado: el JSON, entero o recortado, con
    las cifras redondeadas.

    Un recorte lo DICE, con el tamaño total: un JSON cortado sin aviso invita a
    completar de memoria lo que falta, que es justo lo que no puede hacer (R13.4).
    """
    if step["status"] == "error":
        return json.dumps({"error": step["error"]}, ensure_ascii=False)

    data = step["data"] if decimals is None else _round_floats(step["data"], decimals)
    text = json.dumps(data, ensure_ascii=False, default=str)
    if max_chars is None or len(text) <= max_chars:
        return text
    return f"{text[:max_chars]}… [recortado: el resultado tiene {len(text)} caracteres]"


def _round_floats(value: Any, decimals: int) -> Any:
    """Los decimales de un resultado, a `decimals` cifras, a cualquier
    profundidad. Lo que no es un decimal —enteros, texto, booleanos— no se toca.

    Lo que no es 0 ni ±1 no se redondea a 0 ni a ±1: se queda en el valor más
    cercano que se puede escribir con esos decimales (0,999 o 0,001 con tres).
    Una probabilidad de 0,9999973 leída como 1 sería una certeza que ninguna
    herramienta dio.
    """
    if isinstance(value, dict):
        return {key: _round_floats(inner, decimals) for key, inner in value.items()}
    if isinstance(value, list | tuple):
        return [_round_floats(inner, decimals) for inner in value]
    if not isinstance(value, float):
        return value

    rounded = round(value, decimals)
    minimum = 10**-decimals
    if rounded == 0 and value != 0:
        return math.copysign(minimum, value)
    if abs(rounded) == 1 and abs(value) < 1:
        return math.copysign(round(1 - minimum, decimals), value)
    return rounded
