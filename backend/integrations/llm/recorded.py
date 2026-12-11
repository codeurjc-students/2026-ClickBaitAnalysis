"""Backend del modelo de lenguaje que reproduce respuestas grabadas (#265).

Para la defensa, cuando no se puede servir el modelo: la máquina 2 es
compartida, y el día de la demostración puede estar ocupada o caída. Este
backend reproduce lo que escribió el 27B al grabar la conversación del paso 6
de `docs/demostracion.md`, y las herramientas se ejecutan de verdad: el agente
no sabe que habla con una grabación. La graba `spikes/grabar_demostracion.py`,
y el fichero vive en `recordings/`, dentro de la imagen.

Lo que no se deduce leyéndolo:

- **Sólo narra lo que se ve en las tarjetas** (R13.4). Antes de cada vuelta
  comprueba que lo que recibe el modelo —el prompt de sistema y el resultado de
  cada herramienta de este turno— es lo que recibió al grabar. Si algo difiere,
  no reproduce lo grabado: devuelve una frase fija que lo dice. Las cifras, con
  un margen de una unidad en la tercera cifra decimal (`MARGIN`): el agente las
  redondea a tres decimales antes de dárselas al modelo, y grabar en un equipo
  y reproducir en otro puede mover ese redondeo. Lo demás, exacto: un veredicto
  o una etiqueta que cambian no pasan.
- **La consulta se busca por el ÚLTIMO turno del usuario**, no por la
  conversación entera: la pantalla recorta el historial quitando los turnos más
  antiguos (`historialQueCabe`), y empezar una conversación nueva a mitad
  dejaría sin reproducir los turnos 2 y 3. Lo que se narra se comprueba igual.
- **La vuelta se cuenta por las respuestas del modelo desde ese turno**: las
  que piden herramientas y la vacía o cortada a la que sigue `ASK_FOR_ANSWER`
  (#208). Así se reproduce también una vuelta cortada, si se grabó.
- **No lee `settings`** (#119): la factoría le pasa la ruta. Lee el fichero en
  el primer uso, y si no está o no se puede leer, lo dice como un estado y no
  lanza: la pantalla tiene que poder explicar por qué no hay asistente (R6.14).
- **Las medidas son las de la grabación**: lo que costó de verdad el día que se
  grabó. Las frases fijas no tienen medidas: no las escribió ningún modelo.
- **No avisa de trozos** (`on_chunk`): la respuesta llega entera, de golpe.
  Simular que se escribe sería una animación de algo grabado (decidido con el
  asistente en vivo).
"""

import copy
import json
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, TypedDict, TypeGuard

import structlog
from pydantic import TypeAdapter, ValidationError

from backend.core.models import ToolResult
from backend.integrations.llm.base import (
    Availability,
    LLMBackend,
    LLMResponse,
    Message,
    OnChunk,
    ToolSpec,
)
from backend.integrations.llm.model_card import LLMCard

log = structlog.get_logger()

# Donde viven las grabaciones, dentro del paquete para que `COPY backend/` las
# lleve a la imagen. La factoría elige el fichero por su nombre, como los
# prompts (`llm_recording`).
FOLDER = Path(__file__).resolve().parent / "recordings"

# Una unidad en la tercera cifra decimal, que es con lo que lee el modelo las
# cifras (`decimals_for_the_model`). La holgura es por la representación en
# coma flotante: 0,951 − 0,950 da 0,0010000000000000009, y se quedaría fuera.
MARGIN = 0.001
_SLACK = 1e-9

NOT_RECORDED = (
    "Esta consulta no está entre las grabadas, así que no hay respuesta que "
    "reproducir: el modelo no está en marcha ahora. Las grabadas son: {queries}."
)
HAS_CHANGED = (
    "Lo que recibe el modelo ha cambiado desde la grabación del {date}: las "
    "instrucciones o el resultado de alguna herramienta no son los de entonces. "
    "No se reproduce lo grabado, porque contaría algo distinto de lo que se ve "
    "en las tarjetas. Las tarjetas son de ahora: las calcularon las herramientas."
)
NO_RECORDING = (
    "No se encuentra la grabación de respuestas del asistente, o no se puede leer."
)


class RecordedResult(TypedDict):
    """El resultado de una herramienta, tal como lo leyó el modelo al grabar:
    el texto JSON del mensaje de rol `tool`, con las cifras ya redondeadas."""

    tool_name: str
    content: str


class RecordedRound(TypedDict):
    """Una vuelta del modelo y lo que recibió antes de darla.

    `tool_results` son los resultados que llegaron DESDE LA VUELTA ANTERIOR: en
    la primera, ninguno. Los de una vuelta son, entonces, los de todas las
    anteriores del turno seguidos.
    """

    tool_results: list[RecordedResult]
    response: LLMResponse


class RecordedTurn(TypedDict):
    """Una consulta del usuario y las vueltas con que la contestó el modelo."""

    query: str
    rounds: list[RecordedRound]


class RecordedPrompt(TypedDict):
    """El prompt de sistema con el que se grabó, entero: se compara letra a letra."""

    name: str
    text: str


class Takes(TypedDict):
    """Cuántas tomas de la conversación se grabaron y cuál se reproduce (#265)."""

    recorded: int
    chosen: int


class Recording(TypedDict):
    """El fichero de una grabación.

    `conditions` es libre: la versión de Ollama, la ventana, el muestreo, dónde
    corrían las señales… Lo escribe el guion que graba, y aquí no se lee.
    """

    model: str
    model_digest: str
    recorded_at: date
    commit: str
    prompt: RecordedPrompt
    takes: Takes
    conditions: dict[str, Any]
    turns: list[RecordedTurn]


class RecordingInfo(TypedDict):
    """Lo que la pantalla necesita para decir que las respuestas son grabadas.

    Va al contrato de `GET /agent`, así que las claves van en inglés.
    """

    model: str
    recorded_at: date
    commit: str


_READER = TypeAdapter(Recording)

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def normalize(query: str) -> str:
    """La consulta como se busca: sin distinguir mayúsculas, espacios ni
    comillas tipográficas, que aparecen al pegar desde un procesador de textos.
    En forma NFC, para que una tilde escrita como dos caracteres sea la misma."""
    composed = unicodedata.normalize("NFC", query).translate(_QUOTES)
    return " ".join(composed.split()).casefold()


class RecordingPlayer(LLMBackend):
    """Un `LLMBackend` que contesta con lo que contestó el modelo al grabar."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._loaded = False
        self._recording: Recording | None = None
        self._turns: dict[str, RecordedTurn] = {}

    def _load(self) -> Recording | None:
        """La grabación, leída la primera vez. `None` si no se pudo leer."""
        if not self._loaded:
            self._loaded = True
            try:
                self._recording = _READER.validate_json(self.path.read_bytes())
            except (OSError, ValidationError) as error:
                log.warning(
                    "grabado.ilegible",
                    ruta=str(self.path),
                    tipo=type(error).__name__,
                    detalle=str(error)[:1000],
                )
            else:
                self._turns = {
                    normalize(turn["query"]): turn for turn in self._recording["turns"]
                }
        return self._recording

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        think: bool = False,
        on_chunk: OnChunk | None = None,
    ) -> ToolResult:
        recording = self._load()
        if recording is None:
            return ToolResult.fail(NO_RECORDING)

        position = _last_query(messages)
        turn = (
            None
            if position is None
            else self._turns.get(normalize(messages[position]["content"]))
        )
        if position is None or turn is None:
            log.info("grabado.no_grabada")
            queries = "; ".join(
                f"«{recorded['query']}»" for recorded in recording["turns"]
            )
            return ToolResult.ok(_sentence(NOT_RECORDED.format(queries=queries)))

        later = messages[position + 1 :]
        round_number = sum(message["role"] == "assistant" for message in later)
        has_changed = HAS_CHANGED.format(date=_format_date(recording["recorded_at"]))
        if round_number >= len(turn["rounds"]):
            log.warning("grabado.vuelta_de_mas", vuelta=round_number + 1)
            return ToolResult.ok(_sentence(has_changed))

        if messages[0]["content"] != recording["prompt"]["text"]:
            log.warning("grabado.ha_cambiado", vuelta=round_number + 1, motivo="prompt")
            return ToolResult.ok(_sentence(has_changed))

        received = [
            (message.get("tool_name"), message["content"])
            for message in later
            if message["role"] == "tool"
        ]
        recorded_ones = [
            (result["tool_name"], result["content"])
            for previous in turn["rounds"][: round_number + 1]
            for result in previous["tool_results"]
        ]
        if not _match(received, recorded_ones):
            log.warning(
                "grabado.ha_cambiado", vuelta=round_number + 1, motivo="resultados"
            )
            return ToolResult.ok(_sentence(has_changed))

        # Una copia: el agente guarda las llamadas en la conversación, y la
        # grabación tiene que quedar intacta para la siguiente vez.
        return ToolResult.ok(copy.deepcopy(turn["rounds"][round_number]["response"]))

    async def availability(self) -> Availability:
        recording = self._load()
        if recording is None:
            return Availability("model_missing", NO_RECORDING)
        return Availability(
            "available",
            f"Responde con lo que escribió `{recording['model']}` el "
            f"{_format_date(recording['recorded_at'])}: el modelo no está en marcha "
            "ahora, y sólo hay respuesta para las consultas grabadas.",
            recording["model"],
        )

    def info(self) -> RecordingInfo | None:
        """Lo que se publica en `GET /agent` para que la pantalla lo diga."""
        recording = self._load()
        if recording is None:
            return None
        return {
            "model": recording["model"],
            "recorded_at": recording["recorded_at"],
            "commit": recording["commit"],
        }

    def card(self) -> LLMCard:
        """La ficha de la grabación (R13.7): opaca, porque el texto lo escribió
        el 27B, y con las limitaciones de reproducir en vez de generar."""
        recording = self._load()
        task = (
            "Reproduce lo que escribió el modelo al grabar la conversación de la "
            "demostración. Las herramientas se ejecutan ahora, y si su resultado "
            "no es el grabado, no reproduce lo grabado. No emite el veredicto: "
            "sale de las herramientas, y las tarjetas se pintan con su resultado, "
            "no con el texto (R13.4)."
        )
        if recording is None:
            return {
                "model_id": self.path.stem,
                "name": "Respuestas grabadas (no se encuentra la grabación)",
                "task": task,
                "type": "opaque",
                "limitations": [NO_RECORDING],
            }

        model = recording["model"]
        # La ficha se lee en castellano: el margen, con coma decimal.
        margin = f"{MARGIN:.3f}".replace(".", ",")
        queries = "; ".join(f"«{recorded['query']}»" for recorded in recording["turns"])
        takes = recording["takes"]
        return {
            "model_id": model,
            "name": f"Respuestas grabadas de {model}",
            "task": task,
            "type": "opaque",
            "limitations": [
                f"No es el modelo respondiendo ahora: es lo que escribió `{model}` el {_format_date(recording['recorded_at'])}, sobre el commit `{recording['commit']}` y con el prompt `{recording['prompt']['name']}`.",
                f"Sólo responde a las consultas grabadas: {queries}. A cualquier otra contesta que no está grabada.",
                f"Se grabaron {takes['recorded']} tomas de la conversación y se reproduce la {takes['chosen']}.ª, elegida con una regla publicada antes de grabar (#265): cada turno llama a la herramienta esperada, ninguno acaba vacío ni cortado, y el autor dio cada narración por fiel a su traza.",
                f"Antes de cada vuelta comprueba que el prompt y los resultados de las herramientas son los grabados, con un margen de ±{margin} en las cifras. Si no lo son, no reproduce lo grabado y lo dice.",
                f"Lo escribió `{model}`, de tipo opaco: no explica por qué eligió cada herramienta ni por qué redactó lo que redactó. Sus limitaciones medidas son las de su ficha, que se publica cuando el asistente usa el modelo de verdad.",
            ],
        }


def _last_query(messages: list[Message]) -> int | None:
    """La posición del último mensaje del usuario, o `None` si no hay ninguno."""
    for position in range(len(messages) - 1, -1, -1):
        if messages[position]["role"] == "user":
            return position
    return None


def _match(
    received: list[tuple[str | None, str]], recorded_ones: list[tuple[str, str]]
) -> bool:
    """Si los resultados que llegan son los grabados, en el mismo orden."""
    return len(received) == len(recorded_ones) and all(
        received_name == recorded_name and _same_result(received_text, recorded_text)
        for (received_name, received_text), (recorded_name, recorded_text) in zip(
            received, recorded_ones, strict=True
        )
    )


def _same_result(received: str, recorded: str) -> bool:
    """Dos resultados como los lee el modelo: JSON comparado con el margen en
    las cifras, o, si alguno no es JSON, el texto exacto."""
    try:
        return _similar(json.loads(received), json.loads(recorded))
    except ValueError:
        return received == recorded


def _similar(received: Any, recorded: Any) -> bool:
    """Iguales a cualquier profundidad, salvo las cifras decimales, que pueden
    diferir en `MARGIN`. Un booleano no es una cifra: `True` no es `1`."""
    if isinstance(received, dict) and isinstance(recorded, dict):
        return received.keys() == recorded.keys() and all(
            _similar(received[key], recorded[key]) for key in recorded
        )
    if isinstance(received, list) and isinstance(recorded, list):
        return len(received) == len(recorded) and all(
            _similar(inner_received, inner_recorded)
            for inner_received, inner_recorded in zip(received, recorded, strict=True)
        )
    if (
        _is_number(received)
        and _is_number(recorded)
        and (isinstance(received, float) or isinstance(recorded, float))
    ):
        return abs(received - recorded) <= MARGIN + _SLACK
    return type(received) is type(recorded) and received == recorded


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _sentence(text: str) -> LLMResponse:
    """Una respuesta fija, sin herramientas ni medidas: no la escribió ningún
    modelo, así que no costó nada que medir."""
    return {
        "content": text,
        "tool_calls": [],
        "metrics": {
            "prompt_tokens": None,
            "output_tokens": None,
            "load_s": 0.0,
            "total_s": 0.0,
        },
        "truncated": False,
    }


_MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


def _format_date(day: date) -> str:
    """Una fecha como se lee: «2 de diciembre de 2026»."""
    return f"{day.day} de {_MONTHS[day.month - 1]} de {day.year}"
