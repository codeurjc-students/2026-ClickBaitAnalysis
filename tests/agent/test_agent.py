"""Tests del agente (#188), con un modelo guionizado y un MCP de verdad.

El modelo es falso —responde lo que dice el guion, vuelta a vuelta, y apunta lo
que recibe—, porque lo que se prueba es el bucle y no el modelo: contra la A40
se prueba aparte, con un guion de `spikes/`.

El MCP, en cambio, es real: un FastMCP diminuto con cuatro herramientas, servido
por `ASGITransport` como en `tests/api/test_catalog.py`. El protocolo se habla
entero —saludo, catálogo y llamada— sin abrir puertos, así que se prueba
también que el agente usa bien `core/mcp/`.

**El servidor se abre dentro de cada test**, con un gestor de contexto y no con
una fixture asíncrona: el *lifespan* abre un ámbito de cancelación de anyio que
tiene que cerrarse en la misma tarea que lo abrió (ver `test_catalog.py`).

Al final, el mismo bucle con `RecordingPlayer` (#265), que no es un doble:
es el backend que se sirve en la demostración cuando no hay modelo. Allí se
prueba que lo que pide una vuelta grabada se ejecuta de verdad.
"""

import copy
import dataclasses
import json
from contextlib import asynccontextmanager
from typing import TypedDict

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from structlog.testing import capture_logs

from backend.agent.agent import (
    ASK_FOR_ANSWER,
    HISTORY_NOTICE,
    MAX_ROUNDS,
    NO_TOOLS,
    RESULT_FROM_ANOTHER_TURN,
    AgentConfig,
    respond,
)
from backend.agent.trace import AgentResult, ToolStep, Turn
from backend.core.mcp import session as mcp_session
from backend.core.mcp import tools as mcp_tools
from backend.core.models import ToolResult
from backend.integrations.llm.base import (
    Availability,
    LLMBackend,
    Message,
    OnChunk,
    ToolSpec,
)
from backend.integrations.llm.recorded import HAS_CHANGED, RecordingPlayer

# El Host lleva puerto: la protección anti DNS-rebinding de FastMCP acepta
# `127.0.0.1:*` y rechazaría con 421 un Host sin él.
_BASE = "http://127.0.0.1:8765"
_URL = f"{_BASE}/mcp"
# Una ruta en la que no hay ningún servidor MCP: el saludo falla al instante.
_DOWN = f"{_BASE}/aqui-no-hay-nada"

METRICS = {"prompt_tokens": 2900, "output_tokens": 15, "load_s": 0.0, "total_s": 1.5}


class Echo(TypedDict):
    text: str
    length: int


class Figures(TypedDict):
    """Números con todos sus decimales, como los devuelven las señales de verdad."""

    probability: float
    similarity: float
    low: float
    tiny: float
    exact: float
    zero: float
    top_cues: list[tuple[str, float]]
    score: int
    headline: str


FIGURES: Figures = {
    "probability": 0.999997361581358,
    "similarity": 0.22802437841892242,
    "low": 0.0028548036503576396,
    "tiny": 0.00004,
    "exact": 1.0,
    "zero": 0.0,
    "top_cues": [("you", 5.619727385247914), ("question", -4.22095859934778)],
    "score": 4,
    "headline": "0.123456789 Ways To Read A Number",
}


def _server() -> FastMCP:
    """Un servidor MCP con una herramienta que responde, otra que falla, otra
    que devuelve cifras con todos sus decimales y otra con un texto opcional."""
    mcp = FastMCP("servidor-de-prueba")

    @mcp.tool()
    def echo(text: str) -> Echo:
        """Devuelve el texto recibido y su longitud.

        Sirve para probar el bucle sin depender de ninguna señal.
        """
        return {"text": text, "length": len(text)}

    @mcp.tool()
    def broken(text: str) -> Echo:
        """Falla siempre, con un mensaje ya redactado para publicarse."""
        raise ToolError("La herramienta de prueba ha fallado a propósito.")

    @mcp.tool()
    def figures() -> Figures:
        """Devuelve cifras con todos sus decimales."""
        return FIGURES

    @mcp.tool()
    def search(topic: str | None = None) -> Echo:
        """Busca un tema; sin él, lo más reciente.

        Su parámetro es un texto opcional, como el `topic` de las noticias: el
        tipo cuya cadena JSON convierte FastMCP en lista u objeto (#301).
        """
        text = topic or "lo más reciente"
        return {"text": text, "length": len(text)}

    return mcp


@asynccontextmanager
async def in_process_mcp(monkeypatch):
    """Hace que `core/mcp/` hable con el servidor de prueba sin salir del proceso."""
    app = _server().streamable_http_app()

    # El gestor de sesiones de FastMCP arranca en el lifespan de la app, y
    # ASGITransport no lo ejecuta: hay que entrarlo a mano.
    async with app.router.lifespan_context(app):
        monkeypatch.setattr(
            mcp_session,
            "_http_client",
            lambda _timeout: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=_BASE
            ),
        )
        yield


class ScriptedModel(LLMBackend):
    """Un modelo que responde lo que dice el guion y apunta lo que recibe."""

    def __init__(self, *responses: ToolResult) -> None:
        self.responses = list(responses)
        self.conversations: list[list[Message]] = []
        self.catalogs: list[list[ToolSpec]] = []
        self.think: list[bool] = []

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        *,
        think: bool = False,
        on_chunk: OnChunk | None = None,
    ) -> ToolResult:
        # Una copia: el agente sigue añadiendo mensajes a la misma lista.
        self.conversations.append(copy.deepcopy(messages))
        self.catalogs.append(tools)
        self.think.append(think)
        response = self.responses.pop(0)
        # En vivo, como Ollama: primero razona y después escribe, de un trozo.
        if on_chunk is not None and response.success:
            on_chunk("", "razona")
            if response.data["content"]:
                on_chunk(response.data["content"], "")
        return response

    async def availability(self) -> Availability:
        return Availability("available", "El asistente está disponible.")


def _asks(*calls: tuple[str, dict], text: str = "") -> ToolResult:
    """Una vuelta en la que el modelo pide herramientas."""
    return ToolResult.ok(
        {
            "content": text,
            "tool_calls": [
                {"name": name, "arguments": arguments} for name, arguments in calls
            ],
            "metrics": METRICS,
            "truncated": False,
        }
    )


def _responds(text: str, *, truncated: bool = False) -> ToolResult:
    """Una vuelta en la que el modelo contesta sin pedir nada. `truncated` es que
    el servidor la paró por un límite, no que el modelo terminara (#208)."""
    return ToolResult.ok(
        {"content": text, "tool_calls": [], "metrics": METRICS, "truncated": truncated}
    )


def _config(model: LLMBackend, **changes) -> AgentConfig:
    base = AgentConfig(
        backend=model,
        servers=[_URL],
        prompt="Eres un asistente de prueba.",
        discovery_timeout=5.0,
        execute_timeout=5.0,
    )
    return dataclasses.replace(base, **changes)


def _tools(result: AgentResult) -> list[ToolStep]:
    """Sólo los pasos de herramienta de la traza, en orden."""
    return [step for step in result["steps"] if step["kind"] == "tool"]


# ----- El bucle -----


@pytest.mark.asyncio
async def test_asks_for_a_tool_and_answers_with_its_result(monkeypatch):
    model = ScriptedModel(
        _asks(("echo", {"text": "hola"})), _responds("El eco dice hola.")
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Repite hola", [], _config(model))

    assert result["status"] == "answered"
    assert result["answer"] == "El eco dice hola."
    assert result["rounds"] == 2
    assert [step["kind"] for step in result["steps"]] == ["model", "tool", "model"]

    (step,) = _tools(result)
    assert step["name"] == "echo"
    assert step["arguments"] == {"text": "hola"}
    assert step["status"] == "ok"
    assert step["data"] == {"text": "hola", "length": 4}
    assert step["error"] is None
    # El nombre que declara el propio servidor, no la URL de la configuración.
    assert step["server"] == "servidor-de-prueba"


@pytest.mark.asyncio
async def test_the_result_goes_back_to_the_model_as_a_tool_message(monkeypatch):
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        await respond("Repite hola", [], _config(model))

    *_, request, returned = model.conversations[1]
    # Su propia petición va antes, para que sepa en la vuelta siguiente qué pidió.
    assert request == {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"name": "echo", "arguments": {"text": "hola"}}],
    }
    assert returned["role"] == "tool"
    assert returned.get("tool_name") == "echo"
    assert json.loads(returned["content"]) == {"text": "hola", "length": 4}


@pytest.mark.asyncio
async def test_the_catalog_reaches_the_model_with_its_schema(monkeypatch):
    model = ScriptedModel(_responds("No hace falta ninguna herramienta."))

    async with in_process_mcp(monkeypatch):
        await respond("Hola", [], _config(model))

    catalog = {tool["name"]: tool for tool in model.catalogs[0]}
    assert set(catalog) == {"echo", "broken", "figures", "search"}
    # Sin la sangría del docstring, que FastMCP manda tal cual y el modelo
    # pagaría en cada petición.
    assert catalog["echo"]["description"] == (
        "Devuelve el texto recibido y su longitud.\n\n"
        "Sirve para probar el bucle sin depender de ninguna señal."
    )
    assert "text" in catalog["echo"]["parameters"]["properties"]


@pytest.mark.asyncio
async def test_the_model_thinks_by_default(monkeypatch):
    """Sin razonar, el 27B se inventó el resultado de las herramientas sin
    llamarlas (A40, 2026-09-26): el agente lo pide siempre, sin depender del
    defecto de Ollama."""
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        await respond("Repite hola", [], _config(model))

    assert model.think == [True, True]


@pytest.mark.asyncio
async def test_the_history_goes_between_the_prompt_and_the_query(monkeypatch):
    model = ScriptedModel(_responds("El lineal no se ha consultado todavía."))
    history: list[Turn] = [
        {"role": "user", "content": "¿Es clickbait este titular?"},
        {"role": "assistant", "content": "El detector léxico no encontró pistas."},
    ]

    async with in_process_mcp(monkeypatch):
        await respond("¿Y el lineal?", history, _config(model))

    assert model.conversations[0] == [
        {"role": "system", "content": "Eres un asistente de prueba."},
        *history,
        {"role": "system", "content": HISTORY_NOTICE},
        {"role": "user", "content": "¿Y el lineal?"},
    ]


@pytest.mark.asyncio
async def test_without_history_there_is_no_notice(monkeypatch):
    """El aviso sólo tiene sentido si hay turnos que imitar: sin ellos, la
    conversación es la misma que se midió en la comparación de #192."""
    model = ScriptedModel(_responds("Hola."))

    async with in_process_mcp(monkeypatch):
        await respond("Hola", [], _config(model))

    assert model.conversations[0] == [
        {"role": "system", "content": "Eres un asistente de prueba."},
        {"role": "user", "content": "Hola"},
    ]


@pytest.mark.asyncio
async def test_the_history_notice_can_be_removed(monkeypatch):
    """`None` lo desactiva, para medir con y sin (#192)."""
    model = ScriptedModel(_responds("Hola."))
    history: list[Turn] = [
        {"role": "user", "content": "¿Es clickbait este titular?"},
        {"role": "assistant", "content": "No."},
    ]

    async with in_process_mcp(monkeypatch):
        await respond("¿Y este otro?", history, _config(model, history_notice=None))

    assert [message["role"] for message in model.conversations[0]] == [
        "system",
        "user",
        "assistant",
        "user",
    ]


@pytest.mark.asyncio
async def test_the_tools_of_a_previous_turn_go_before_its_answer(
    monkeypatch,
):
    """#192: con sólo el texto, el modelo veía respuestas con veredictos y
    ninguna llamada delante, y las imitaba sin llamar a nada. Van los nombres,
    con un resultado que dice que ya no está: la forma que tuvo el turno."""
    model = ScriptedModel(_responds("Hola."))
    history: list[Turn] = [
        {"role": "user", "content": "¿Es clickbait este titular?"},
        {"role": "assistant", "content": "No lo es.", "tools": ["echo", "figures"]},
    ]

    async with in_process_mcp(monkeypatch):
        await respond("¿Y este otro?", history, _config(model, history_notice=None))

    assert model.conversations[0] == [
        {"role": "system", "content": "Eres un asistente de prueba."},
        {"role": "user", "content": "¿Es clickbait este titular?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"name": "echo", "arguments": {}},
                {"name": "figures", "arguments": {}},
            ],
        },
        {"role": "tool", "tool_name": "echo", "content": RESULT_FROM_ANOTHER_TURN},
        {"role": "tool", "tool_name": "figures", "content": RESULT_FROM_ANOTHER_TURN},
        {"role": "assistant", "content": "No lo es."},
        {"role": "user", "content": "¿Y este otro?"},
    ]


@pytest.mark.asyncio
async def test_each_step_is_reported_as_it_happens(monkeypatch):
    """El aviso de una herramienta llega ANTES de la vuelta siguiente del modelo.

    Es lo que dejará a la API enseñar la traza mientras crece, en vez de al
    final (§12 de `docs/arquitectura.md`).
    """
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Hecho."))
    notices = []

    def on_step(step):
        notices.append((step["kind"], len(model.conversations)))

    async with in_process_mcp(monkeypatch):
        result = await respond("Repite hola", [], _config(model), on_step)

    assert notices == [("model", 1), ("tool", 1), ("model", 2)]
    assert len(notices) == len(result["steps"])


@pytest.mark.asyncio
async def test_each_chunk_is_reported_with_its_round_number(monkeypatch):
    """El asistente en vivo: el agente pasa cada trozo con su vuelta y no sabe
    quién escucha, como con `on_step`."""
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Hecho."))
    chunks = []

    async with in_process_mcp(monkeypatch):
        await respond(
            "Repite hola",
            [],
            _config(model),
            on_text=lambda *chunk: chunks.append(chunk),
        )

    assert chunks == [(1, "", "razona"), (2, "", "razona"), (2, "Hecho.", "")]


@pytest.mark.asyncio
async def test_the_trace_keeps_the_whole_result_even_if_the_model_reads_it_trimmed(
    monkeypatch,
):
    long_text = "x" * 500
    model = ScriptedModel(_asks(("echo", {"text": long_text})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        result = await respond("Repite", [], _config(model, max_result_chars=100))

    (step,) = _tools(result)
    assert step["data"] == {"text": long_text, "length": 500}

    loaded = model.conversations[1][-1]["content"]
    assert len(loaded) < 200
    # El recorte se dice: un JSON cortado sin aviso invita a completarlo de memoria.
    assert "recortado" in loaded


@pytest.mark.asyncio
async def test_the_model_reads_figures_with_three_decimals_and_the_trace_in_full(
    monkeypatch,
):
    """El modelo copiaba los decimales enteros («0,9996088089831324») aunque el
    prompt no se lo pidiera, y eso hacía la respuesta ilegible (#191, #192).
    Pedirle que redondee no lo garantiza; si no los lee, no los puede copiar.
    Las tarjetas salen de la traza, que los conserva (R13.4)."""
    model = ScriptedModel(_asks(("figures", {})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        result = await respond("Dame las cifras", [], _config(model))

    (step,) = _tools(result)
    assert step["data"] == json.loads(json.dumps(FIGURES))

    loaded = json.loads(model.conversations[1][-1]["content"])
    assert loaded["similarity"] == 0.228
    assert loaded["low"] == 0.003
    assert loaded["top_cues"] == [["you", 5.62], ["question", -4.221]]
    # Lo que no es un decimal no se toca: ni los enteros ni el texto.
    assert loaded["score"] == 4
    assert loaded["headline"] == "0.123456789 Ways To Read A Number"


@pytest.mark.asyncio
async def test_what_is_not_zero_or_one_is_not_rounded_to_zero_or_one(monkeypatch):
    """0,9999973 con tres decimales es 1, y el modelo diría «probabilidad de 1»:
    una certeza que la herramienta no dio. Se queda en 0,999, y lo casi nulo en
    0,001. Lo que sí es exactamente 0 o 1 se deja."""
    model = ScriptedModel(_asks(("figures", {})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        await respond("Dame las cifras", [], _config(model))

    loaded = json.loads(model.conversations[1][-1]["content"])
    assert loaded["probability"] == 0.999
    assert loaded["tiny"] == 0.001
    assert loaded["exact"] == 1.0
    assert loaded["zero"] == 0.0


@pytest.mark.asyncio
async def test_without_rounding_the_model_reads_the_figures_in_full(monkeypatch):
    """`None` lo desactiva, para poder medir con y sin (#192)."""
    model = ScriptedModel(_asks(("figures", {})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        await respond(
            "Dame las cifras", [], _config(model, decimals_for_the_model=None)
        )

    loaded = json.loads(model.conversations[1][-1]["content"])
    assert loaded == json.loads(json.dumps(FIGURES))


# ----- Cómo termina -----


@pytest.mark.asyncio
async def test_stops_when_the_rounds_run_out(monkeypatch):
    model = ScriptedModel(*[_asks(("echo", {"text": "otra vez"}))] * MAX_ROUNDS)

    async with in_process_mcp(monkeypatch):
        result = await respond("Prueba", [], _config(model))

    assert MAX_ROUNDS == 6  # el tope del spike #82
    assert result["status"] == "max_rounds"
    assert result["rounds"] == MAX_ROUNDS
    assert len(model.conversations) == MAX_ROUNDS
    assert result["answer"] == ""
    # La traza se conserva entera: las tarjetas salen igual (R6.13).
    assert len(_tools(result)) == MAX_ROUNDS


@pytest.mark.asyncio
async def test_an_empty_narration_is_not_an_answer(monkeypatch):
    """El modo de fallo del spike #82: pide bien las herramientas y no escribe nada."""
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("  \n"))

    async with in_process_mcp(monkeypatch):
        result = await respond(
            "Repite hola", [], _config(model, ask_for_answer_if_empty=None)
        )

    assert result["status"] == "empty_answer"
    assert result["answer"] == ""
    (step,) = _tools(result)
    assert step["data"] == {"text": "hola", "length": 4}
    # Con el arreglo de #208 apagado, no se le pide nada más.
    assert len(model.conversations) == 2


# ----- Una vuelta más, y las respuestas cortadas (#208) -----


@pytest.mark.asyncio
async def test_a_truncated_answer_is_not_accepted(monkeypatch):
    """Si el servidor para por un límite —el tope de salida o la ventana— con
    media respuesta escrita, publicarla como completa sería un fallo
    silencioso. Acaba como vacía: la pantalla ya enseña las tarjetas así. Con
    el arreglo de #208 apagado, para ver lo que pasa sin la vuelta más."""
    model = ScriptedModel(
        _asks(("echo", {"text": "hola"})),
        _responds("El eco dice ho", truncated=True),
    )

    async with in_process_mcp(monkeypatch):
        result = await respond(
            "Repite hola", [], _config(model, ask_for_answer_if_empty=None)
        )

    assert result["status"] == "empty_answer"
    assert result["answer"] == ""
    # Lo cortado sigue en la traza, en la vuelta del modelo.
    assert result["steps"][-1]["content"] == "El eco dice ho"


@pytest.mark.asyncio
async def test_by_default_the_answer_is_requested(monkeypatch):
    """Encendido por defecto desde la medida de #208: lo usa la API sin decirlo."""
    model = ScriptedModel(
        _asks(("echo", {"text": "hola"})),
        _responds(""),
        _responds("El eco dice hola."),
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Repite hola", [], _config(model))

    assert result["status"] == "answered"
    assert result["answer"] == "El eco dice hola."
    *_, request = model.conversations[2]
    assert request == {"role": "system", "content": ASK_FOR_ANSWER}


@pytest.mark.asyncio
async def test_with_the_fix_an_empty_one_leads_to_requesting_the_answer(monkeypatch):
    model = ScriptedModel(
        _asks(("echo", {"text": "hola"})),
        _responds(""),
        _responds("El eco dice hola."),
    )

    async with in_process_mcp(monkeypatch):
        with capture_logs() as logged:
            result = await respond(
                "Repite hola",
                [],
                _config(model, ask_for_answer_if_empty=ASK_FOR_ANSWER),
            )

    assert result["status"] == "answered"
    assert result["answer"] == "El eco dice hola."
    assert result["rounds"] == 3
    # Se le devuelve su vuelta vacía y se le pide la respuesta como mensaje de
    # sistema: no la escribió la persona, igual que el aviso del historial.
    *_, own, request = model.conversations[2]
    assert own == {"role": "assistant", "content": ""}
    assert request == {"role": "system", "content": ASK_FOR_ANSWER}
    (requested,) = [
        line for line in logged if line["event"] == "agent.respuesta_pedida"
    ]
    assert requested["motivo"] == "vacia"


@pytest.mark.asyncio
async def test_with_the_fix_a_truncated_one_is_also_requested(monkeypatch):
    model = ScriptedModel(
        _asks(("echo", {"text": "hola"})),
        _responds("El eco dice ho", truncated=True),
        _responds("El eco dice hola."),
    )

    async with in_process_mcp(monkeypatch):
        with capture_logs() as logged:
            result = await respond(
                "Repite hola",
                [],
                _config(model, ask_for_answer_if_empty=ASK_FOR_ANSWER),
            )

    assert result["status"] == "answered"
    assert result["answer"] == "El eco dice hola."
    *_, own, _request = model.conversations[2]
    assert own == {"role": "assistant", "content": "El eco dice ho"}
    (requested,) = [
        line for line in logged if line["event"] == "agent.respuesta_pedida"
    ]
    assert requested["motivo"] == "cortada"


@pytest.mark.asyncio
async def test_the_answer_is_requested_only_once(monkeypatch):
    model = ScriptedModel(
        _asks(("echo", {"text": "hola"})), _responds(""), _responds("")
    )

    async with in_process_mcp(monkeypatch):
        result = await respond(
            "Repite hola", [], _config(model, ask_for_answer_if_empty=ASK_FOR_ANSWER)
        )

    assert result["status"] == "empty_answer"
    assert result["rounds"] == 3
    assert len(model.conversations) == 3


@pytest.mark.asyncio
async def test_it_is_not_requested_if_it_was_the_last_round(monkeypatch):
    """La vuelta pedida cuenta dentro del tope de vueltas: no lo alarga."""
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds(""))

    async with in_process_mcp(monkeypatch):
        result = await respond(
            "Repite hola",
            [],
            _config(model, ask_for_answer_if_empty=ASK_FOR_ANSWER, max_rounds=2),
        )

    assert result["status"] == "empty_answer"
    assert len(model.conversations) == 2


@pytest.mark.asyncio
async def test_a_model_failure_ends_with_its_message(monkeypatch):
    failure = "El modelo `qwen3.5:27b` tardó demasiado en responder."
    model = ScriptedModel(ToolResult.fail(failure))

    async with in_process_mcp(monkeypatch):
        result = await respond("Hola", [], _config(model))

    assert result["status"] == "failed"
    assert result["detail"] == failure
    assert result["steps"] == []


# ----- Los errores de una herramienta vuelven al modelo -----


@pytest.mark.asyncio
async def test_a_tool_error_goes_back_to_the_model(monkeypatch):
    model = ScriptedModel(
        _asks(("broken", {"text": "hola"})), _responds("La herramienta falló.")
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Prueba", [], _config(model))

    (step,) = _tools(result)
    assert step["status"] == "error"
    # El motivo, entero y sin el «Error executing tool rota: » que antepone
    # FastMCP: se quita donde se lee el error (#191).
    assert step["error"] == "La herramienta de prueba ha fallado a propósito."
    assert step["data"] is None
    assert json.loads(model.conversations[1][-1]["content"]) == {"error": step["error"]}
    # El bucle sigue: el modelo puede contarlo o corregirse.
    assert result["status"] == "answered"


@pytest.mark.asyncio
async def test_the_pydantic_error_reaches_neither_the_model_nor_the_trace(monkeypatch):
    """Un texto opcional que es JSON: FastMCP lo convierte en lista antes de
    llamar a la herramienta, y su modelo de argumentos lo rechaza. Hasta #301,
    el error de Pydantic llegaba entero al paso de la traza, que pinta la
    pantalla, y al modelo."""
    model = ScriptedModel(
        _asks(("search", {"topic": "[1]"})), _responds("La búsqueda falló.")
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Prueba", [], _config(model))

    (step,) = _tools(result)
    assert step["status"] == "error"
    to_the_model = model.conversations[1][-1]["content"]
    for published in (step["error"] or "", to_the_model):
        assert "validation error" not in published
        assert "pydantic" not in published.lower()
        assert "Arguments" not in published
    assert "no previsto" in (step["error"] or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "fragment"),
    [
        (("inventada", {}), "No hay ninguna herramienta llamada «inventada»"),
        (("echo", {"text": 3}), "Los argumentos no encajan en el esquema de «echo»"),
        (("echo", {}), "Los argumentos no encajan en el esquema de «echo»"),
    ],
    ids=["does-not-exist", "wrong-type", "missing-argument"],
)
async def test_a_malformed_call_goes_back_to_the_model_to_be_fixed(
    monkeypatch, call, fragment
):
    model = ScriptedModel(
        _asks(call), _asks(("echo", {"text": "hola"})), _responds("Hecho.")
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Prueba", [], _config(model))

    failed, corrected = _tools(result)
    assert failed["status"] == "error"
    assert fragment in (failed["error"] or "")
    assert corrected["status"] == "ok"
    assert result["status"] == "answered"


@pytest.mark.asyncio
async def test_a_tool_that_takes_too_long_goes_back_to_the_model(monkeypatch):
    async def times_out(name, arguments, *, servers, timeout):
        raise mcp_tools.ToolTimeout(name)

    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Tardó."))

    async with in_process_mcp(monkeypatch):
        monkeypatch.setattr(mcp_tools, "execute_tool", times_out)
        result = await respond("Prueba", [], _config(model))

    (step,) = _tools(result)
    assert step["error"] == "«echo» tardó demasiado en responder."


@pytest.mark.asyncio
async def test_a_server_that_stops_responding_says_so(monkeypatch):
    """Si el servidor que publicó la herramienta cae entre el catálogo y la
    llamada, `execute_tool` lanza `ServerUnavailable` desde #292 (R1.8). El
    modelo y la traza tienen que leer eso, y no «un motivo no previsto»."""

    async def does_not_respond(name, arguments, *, servers, timeout):
        raise mcp_tools.ServerUnavailable(name)

    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Caído."))

    async with in_process_mcp(monkeypatch):
        monkeypatch.setattr(mcp_tools, "execute_tool", does_not_respond)
        result = await respond("Prueba", [], _config(model))

    (step,) = _tools(result)
    assert step["error"] == "«echo»: el servidor que la publicó no responde."


@pytest.mark.asyncio
async def test_an_unexpected_failure_is_logged_in_full_and_not_published(monkeypatch):
    """La traza y lo que lee el modelo son salidas públicas (#163, #89).

    Un test de una salida pública afirma lo que NO está en ella (#185), y que el
    log sí lo conserva: sanear sin registrar ciega la depuración.
    """

    async def blows_up(name, arguments, *, servers, timeout):
        raise RuntimeError("detalle interno en /app/backend/algo.py")

    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Falló."))

    async with in_process_mcp(monkeypatch):
        monkeypatch.setattr(mcp_tools, "execute_tool", blows_up)
        with capture_logs() as logged:
            result = await respond("Prueba", [], _config(model))

    published = json.dumps(result, ensure_ascii=False) + json.dumps(
        model.conversations, ensure_ascii=False
    )
    assert "detalle interno" not in published
    assert "RuntimeError" not in published
    (step,) = _tools(result)
    assert "motivo no previsto" in (step["error"] or "")

    (event,) = [
        line for line in logged if line["event"] == "agent.herramienta.imprevisto"
    ]
    assert "detalle interno" in event["detalle"]
    assert "RuntimeError" in event["traza"]


# ----- El catálogo -----


@pytest.mark.asyncio
async def test_a_down_server_does_not_bring_down_the_catalog(monkeypatch):
    model = ScriptedModel(_asks(("echo", {"text": "hola"})), _responds("Hecho."))

    async with in_process_mcp(monkeypatch):
        with capture_logs() as logged:
            result = await respond("Prueba", [], _config(model, servers=[_DOWN, _URL]))

    assert result["status"] == "answered"
    (step,) = _tools(result)
    assert step["status"] == "ok"
    assert any(line["event"] == "agent.servidor_inalcanzable" for line in logged)


@pytest.mark.asyncio
async def test_execute_tool_already_skips_the_down_server(monkeypatch):
    """Hasta #292, `execute_tool` recorría los servidores en orden y uno caído
    delante lo hacía fallar —con el `McpError` del saludo dentro de dos grupos
    de anyio— antes de llegar al que tiene la herramienta. Era el motivo por el
    que el agente le pasa sólo la URL del servidor que la publicó.

    Desde #292 lo salta (R1.8). El agente sigue pasándole una sola URL: ya sabe
    dónde está cada herramienta, y preguntar a los demás costaría una conexión
    por servidor en cada llamada."""
    async with in_process_mcp(monkeypatch):
        invocation = await mcp_tools.execute_tool(
            "echo", {"text": "hola"}, servers=[_DOWN, _URL], timeout=5.0
        )

    assert invocation.result.success


@pytest.mark.asyncio
async def test_without_any_tool_the_model_is_not_called(monkeypatch):
    model = ScriptedModel()

    async with in_process_mcp(monkeypatch):
        result = await respond("Prueba", [], _config(model, servers=[_DOWN]))

    assert result["status"] == "failed"
    assert result["detail"] == NO_TOOLS
    assert model.conversations == []


# ----- Con respuestas grabadas (#265) -----

# El prompt de `_config`: la grabación lo compara letra a letra.
TEST_PROMPT = _config(ScriptedModel()).prompt


def _recorded_player(tmp_path, query: str, *rounds: dict) -> RecordingPlayer:
    """Un `RecordingPlayer` de verdad, con una grabación de un turno."""
    recording = {
        "model": "qwen3.5:27b",
        "model_digest": "7653528ba5cb",
        "recorded_at": "2026-11-13",
        "commit": "abc1234",
        "prompt": {"name": "prueba", "text": TEST_PROMPT},
        "takes": {"recorded": 1, "chosen": 1},
        "conditions": {},
        "turns": [{"query": query, "rounds": list(rounds)}],
    }
    path = tmp_path / "grabacion.json"
    path.write_text(json.dumps(recording, ensure_ascii=False), encoding="utf-8")
    return RecordingPlayer(path)


def _recorded_round(round_number: ToolResult, *results: tuple[str, dict]) -> dict:
    """Una vuelta grabada: los resultados que leyó el modelo antes de darla,
    escritos como los escribe el agente, y lo que respondió."""
    return {
        "tool_results": [
            {"tool_name": name, "content": json.dumps(data, ensure_ascii=False)}
            for name, data in results
        ],
        "response": round_number.unwrap(),
    }


@pytest.mark.asyncio
async def test_with_a_recording_the_tools_really_run(monkeypatch, tmp_path):
    """Lo grabado es lo que escribió el modelo; las herramientas, no: se
    ejecutan ahora, por MCP, y la traza lleva su resultado de ahora."""
    recorded = _recorded_player(
        tmp_path,
        "Repite hola",
        _recorded_round(_asks(("echo", {"text": "hola"}))),
        _recorded_round(
            _responds("El eco dice hola."), ("echo", {"text": "hola", "length": 4})
        ),
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Repite hola", [], _config(recorded))

    assert result["status"] == "answered"
    assert result["answer"] == "El eco dice hola."
    (step,) = _tools(result)
    assert step["arguments"] == {"text": "hola"}
    assert step["data"] == {"text": "hola", "length": 4}
    assert step["server"] == "servidor-de-prueba"


@pytest.mark.asyncio
async def test_if_the_tool_returns_something_else_the_recording_is_not_narrated(
    monkeypatch, tmp_path
):
    """R13.4: la narración grabada contaba una longitud de 5, y la herramienta
    de ahora da 4, que es lo que pintan las tarjetas. La traza lleva el 4."""
    recorded = _recorded_player(
        tmp_path,
        "Repite hola",
        _recorded_round(_asks(("echo", {"text": "hola"}))),
        _recorded_round(
            _responds("El eco dice hola, con 5 letras."),
            ("echo", {"text": "hola", "length": 5}),
        ),
    )

    async with in_process_mcp(monkeypatch):
        result = await respond("Repite hola", [], _config(recorded))

    assert result["status"] == "answered"
    assert result["answer"] == HAS_CHANGED.format(date="13 de noviembre de 2026")
    assert "5 letras" not in result["answer"]
    (step,) = _tools(result)
    assert step["data"] == {"text": "hola", "length": 4}
