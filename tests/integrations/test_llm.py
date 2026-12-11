"""Tests del cliente del modelo de lenguaje (#187), con Ollama simulado.

Ninguno necesita un Ollama de verdad: `respx` sustituye el transporte. Lo que se
comprueba es lo que este código decide —qué envía, cómo lee y qué publica—, no
el modelo. Contra la A40 se comprueba aparte, con `spikes/llm_disponibilidad.sh`.
"""

import json
import socket
from datetime import date

import httpx
import pytest
import respx
from httpx import Response
from structlog.testing import capture_logs

from backend.config.settings import settings
from backend.integrations.llm import factory
from backend.integrations.llm.model_card import CARD
from backend.integrations.llm.ollama import OllamaClient
from backend.integrations.llm.recorded import RecordingPlayer

URL = "http://ollama.prueba:11434"


def _client(model: str = "qwen3.5:27b") -> OllamaClient:
    return OllamaClient(URL, model, num_ctx=8192, keep_alive="10m", timeout=30.0)


TOOL = {
    "name": "detect_clickbait_lexical",
    "description": "Pistas léxicas del titular.",
    "parameters": {"type": "object", "properties": {"headline": {"type": "string"}}},
}


def _ollama_response(done_reason: str = "stop", **message) -> dict:
    return {
        "message": {"role": "assistant", "content": "", **message},
        "done_reason": done_reason,
        "prompt_eval_count": 2641,
        "eval_count": 12,
        "load_duration": 8_600_000_000,
        "total_duration": 9_000_000_000,
    }


# ----- Lo que se envía -----


@pytest.mark.asyncio
async def test_chat_sends_explicit_num_ctx_and_the_translated_conversation():
    messages = [
        {"role": "system", "content": "Eres un asistente."},
        {"role": "user", "content": "¿Es clickbait 'You Won't Believe This'?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"name": "detect_clickbait_lexical", "arguments": {"headline": "x"}}
            ],
        },
        {"role": "tool", "tool_name": "detect_clickbait_lexical", "content": "{}"},
    ]
    with respx.mock:
        path = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_ollama_response(content="Sí."))
        )
        await _client().chat(messages, [TOOL])

    sent = json.loads(path.calls.last.request.content)
    # `num_ctx` SIEMPRE explícito: el defecto de Ollama depende de la VRAM (#181).
    assert sent["options"] == {"num_ctx": 8192}
    assert sent["model"] == "qwen3.5:27b"
    assert sent["stream"] is False
    assert sent["think"] is False
    assert sent["keep_alive"] == "10m"
    assert sent["tools"] == [
        {
            "type": "function",
            "function": {
                "name": TOOL["name"],
                "description": TOOL["description"],
                "parameters": TOOL["parameters"],
            },
        }
    ]
    assistant, tool = sent["messages"][2], sent["messages"][3]
    assert assistant["tool_calls"] == [
        {
            "function": {
                "name": "detect_clickbait_lexical",
                "arguments": {"headline": "x"},
            }
        }
    ]
    assert tool == {
        "role": "tool",
        "content": "{}",
        "tool_name": "detect_clickbait_lexical",
    }


@pytest.mark.asyncio
async def test_sampling_is_sent_when_given():
    """#192. Sin darlo no se manda nada y decide el Modelfile (el test de
    arriba), que es como se midieron los guiones de antes. El cero también se
    manda: es un valor, no una ausencia."""
    client = OllamaClient(
        URL,
        "qwen3.5:27b",
        num_ctx=8192,
        keep_alive="10m",
        timeout=30.0,
        temperature=0.6,
        presence_penalty=0.0,
    )
    with respx.mock:
        path = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_ollama_response(content="Hola."))
        )
        await client.chat([{"role": "user", "content": "hola"}], [])

    assert json.loads(path.calls.last.request.content)["options"] == {
        "num_ctx": 8192,
        "temperature": 0.6,
        "presence_penalty": 0.0,
    }


@pytest.mark.asyncio
async def test_the_output_cap_is_sent_when_given():
    """#208. Sin darlo no se manda (el primer test), y el modelo escribe hasta
    terminar o hasta llenar la ventana."""
    client = OllamaClient(
        URL,
        "qwen3.5:27b",
        num_ctx=8192,
        keep_alive="10m",
        timeout=30.0,
        num_predict=1500,
    )
    with respx.mock:
        path = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_ollama_response(content="Hola."))
        )
        await client.chat([{"role": "user", "content": "hola"}], [])

    assert json.loads(path.calls.last.request.content)["options"] == {
        "num_ctx": 8192,
        "num_predict": 1500,
    }


@pytest.mark.asyncio
async def test_without_tools_the_tools_key_is_not_sent():
    with respx.mock:
        path = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_ollama_response(content="Hola."))
        )
        await _client().chat([{"role": "user", "content": "hola"}], [])

    assert "tools" not in json.loads(path.calls.last.request.content)


# ----- Lo que se lee -----


@pytest.mark.asyncio
async def test_chat_reads_the_calls_and_the_metrics():
    call = {
        "function": {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
    }
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_ollama_response(tool_calls=[call]))
        )
        result = await _client().chat([{"role": "user", "content": "?"}], [])

    assert result.success
    assert result.data == {
        "content": "",
        "tool_calls": [
            {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
        ],
        "metrics": {
            "prompt_tokens": 2641,
            "output_tokens": 12,
            "load_s": 8.6,
            "total_s": 9.0,
        },
        "truncated": False,
    }


@pytest.mark.asyncio
async def test_a_response_stopped_by_a_limit_is_marked_truncated():
    """#208. `length` es que el servidor la paró —el tope de salida o la ventana
    llena—, y no que el modelo terminara. Lo decide el agente, no el cliente."""
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            side_effect=[
                Response(200, json=_ollama_response("length", content="Es clickb")),
                Response(200, json=_ollama_response("stop", content="Es clickbait.")),
            ]
        )
        truncated = await _client().chat([{"role": "user", "content": "?"}], [])
        whole = await _client().chat([{"role": "user", "content": "?"}], [])

    assert truncated.unwrap()["truncated"] is True
    assert truncated.unwrap()["content"] == "Es clickb"
    assert whole.unwrap()["truncated"] is False


@pytest.mark.asyncio
async def test_arguments_as_json_text_are_also_read():
    call = {"function": {"name": "f", "arguments": '{"headline": "x"}'}}
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_ollama_response(tool_calls=[call]))
        )
        result = await _client().chat([{"role": "user", "content": "?"}], [])

    assert result.unwrap()["tool_calls"] == [
        {"name": "f", "arguments": {"headline": "x"}}
    ]


@pytest.mark.asyncio
async def test_without_a_token_count_no_zero_is_made_up():
    data = _ollama_response(content="ok")
    del data["prompt_eval_count"]
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(return_value=Response(200, json=data))
        result = await _client().chat([{"role": "user", "content": "?"}], [])

    assert result.unwrap()["metrics"]["prompt_tokens"] is None


# ----- Lo que se publica cuando falla -----


@pytest.mark.asyncio
async def test_an_http_error_does_not_publish_the_server_body():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(404, json={"error": "model 'qwen3.5:27b' not found"})
        )
        result = await _client().chat([{"role": "user", "content": "?"}], [])

    assert not result.success
    assert "404" in result.error
    assert "model 'qwen3.5:27b'" not in result.error


@pytest.mark.asyncio
async def test_a_timeout_is_described_without_the_library_text():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            side_effect=httpx.ReadTimeout("lectura agotada")
        )
        result = await _client().chat([{"role": "user", "content": "?"}], [])

    assert not result.success
    assert "tardó demasiado" in result.error
    assert "lectura agotada" not in result.error


SERVER_MARKER = "detalle-interno-del-servidor"


@pytest.mark.asyncio
async def test_an_unexpected_response_is_logged_and_not_published():
    """La regla de #185: un fallo que viaja como valor lo sanea quien lo crea."""
    with respx.mock, capture_logs() as logged:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json={"inesperado": SERVER_MARKER})
        )
        result = await _client().chat([{"role": "user", "content": "?"}], [])

    assert not result.success
    assert SERVER_MARKER not in result.error
    assert "qwen3.5:27b" in result.error
    failure = next(
        line for line in logged if line["event"] == "llm.respuesta_inesperada"
    )
    assert SERVER_MARKER in failure["respuesta"]


# ----- En vivo: con `on_chunk`, `stream: True` -----


def _ndjson(*lines: dict) -> bytes:
    return "".join(json.dumps(line) + "\n" for line in lines).encode()


def _chunk(content: str = "", thinking: str = "", **extra) -> dict:
    message = {"role": "assistant", "content": content, **extra}
    if thinking:
        message["thinking"] = thinking
    return {"message": message, "done": False}


def _final(done_reason: str = "stop") -> dict:
    """La última línea: sin texto, con las medidas de `_ollama_response`."""
    return {**_ollama_response(done_reason), "done": True}


@pytest.mark.asyncio
async def test_live_reports_each_chunk_and_returns_the_same_as_whole():
    received: list[tuple[str, str]] = []
    with respx.mock:
        path = respx.post(f"{URL}/api/chat").mock(
            side_effect=[
                Response(
                    200,
                    content=_ndjson(
                        _chunk(thinking="Hay que"),
                        _chunk(thinking=" mirarlo."),
                        _chunk("Es "),
                        _chunk("clickbait."),
                        _final(),
                    ),
                ),
                Response(200, json=_ollama_response(content="Es clickbait.")),
            ]
        )
        live = await _client().chat(
            [{"role": "user", "content": "?"}],
            [],
            on_chunk=lambda text, reasoning: received.append((text, reasoning)),
        )
        whole = await _client().chat([{"role": "user", "content": "?"}], [])

    assert json.loads(path.calls[0].request.content)["stream"] is True
    assert received == [
        ("", "Hay que"),
        ("", " mirarlo."),
        ("Es ", ""),
        ("clickbait.", ""),
    ]
    assert live.unwrap() == whole.unwrap()


@pytest.mark.asyncio
async def test_live_reads_the_calls_and_whether_it_was_truncated():
    call = {
        "function": {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
    }
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(
                200,
                content=_ndjson(_chunk(tool_calls=[call]), _final("length")),
            )
        )
        result = await _client().chat(
            [{"role": "user", "content": "?"}], [], on_chunk=lambda *_: None
        )

    response = result.unwrap()
    assert response["tool_calls"] == [
        {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
    ]
    assert response["truncated"] is True
    assert response["metrics"]["output_tokens"] == 12


@pytest.mark.asyncio
async def test_live_an_error_line_is_logged_and_not_published():
    with respx.mock, capture_logs() as logged:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(
                200, content=_ndjson(_chunk("Es"), {"error": SERVER_MARKER})
            )
        )
        result = await _client().chat(
            [{"role": "user", "content": "?"}], [], on_chunk=lambda *_: None
        )

    assert not result.success
    assert SERVER_MARKER not in result.error
    failure = next(line for line in logged if line["event"] == "api.error")
    assert SERVER_MARKER in failure["detalle"]


@pytest.mark.asyncio
async def test_live_an_http_error_does_not_publish_the_server_body():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(404, json={"error": "model 'qwen3.5:27b' not found"})
        )
        result = await _client().chat(
            [{"role": "user", "content": "?"}], [], on_chunk=lambda *_: None
        )

    assert not result.success
    assert "404" in result.error
    assert "model 'qwen3.5:27b'" not in result.error


@pytest.mark.asyncio
async def test_live_a_timeout_is_described_without_the_library_text():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            side_effect=httpx.ReadTimeout("lectura agotada")
        )
        result = await _client().chat(
            [{"role": "user", "content": "?"}], [], on_chunk=lambda *_: None
        )

    assert not result.success
    assert "tardó demasiado" in result.error
    assert "lectura agotada" not in result.error


# ----- Disponibilidad: los cuatro estados de R6.14 -----


def _port_with_no_listener() -> int:
    """Un puerto local libre: quien se conecte recibirá un rechazo de verdad."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.asyncio
async def test_a_refused_connection_is_the_closed_session():
    """Con un puerto REAL sin nadie, no con `respx`: al lanzar un efecto
    simulado, `respx` sustituye su causa por la suya, y lo que se prueba aquí es
    justo la causa. La cadena que da httpx de verdad es `ConnectError →
    ConnectError → OSError → ConnectionRefusedError`."""
    client = OllamaClient(
        f"http://127.0.0.1:{_port_with_no_listener()}",
        "qwen3.5:27b",
        num_ctx=8192,
        keep_alive="10m",
        timeout=30.0,
    )

    state = await client.availability()

    assert state.status == "unreachable"
    assert "bajo demanda" in state.detail


@pytest.mark.asyncio
async def test_another_connection_failure_does_not_pass_as_closed_session():
    """Un nombre que no resuelve también es `ConnectError`, pero es un fallo de
    configuración: decir «está apagado» sería mentir."""
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            side_effect=httpx.ConnectError("Name or service not known")
        )
        state = await _client().availability()

    assert state.status == "unreachable"
    assert "bajo demanda" not in state.detail
    assert "Name or service" not in state.detail


@pytest.mark.asyncio
async def test_without_the_model_downloaded():
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            return_value=Response(200, json={"version": "0.34.2"})
        )
        respx.get(f"{URL}/api/tags").mock(
            return_value=Response(200, json={"models": [{"name": "qwen3.5:2b"}]})
        )
        state = await _client().availability()

    assert state.status == "model_missing"
    assert "qwen3.5:27b" in state.detail


@pytest.mark.asyncio
async def test_available_with_the_model_downloaded():
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            return_value=Response(200, json={"version": "0.34.2"})
        )
        respx.get(f"{URL}/api/tags").mock(
            return_value=Response(200, json={"models": [{"name": "qwen3.5:27b"}]})
        )
        state = await _client().availability()

    assert state.status == "available"
    assert state.model == "qwen3.5:27b"


@pytest.mark.asyncio
async def test_a_model_without_tag_is_the_latest():
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            return_value=Response(200, json={"version": "0.34.2"})
        )
        respx.get(f"{URL}/api/tags").mock(
            return_value=Response(200, json={"models": [{"name": "qwen3.5:latest"}]})
        )
        state = await _client("qwen3.5").availability()

    assert state.status == "available"


# ----- La factoría -----


@pytest.mark.asyncio
async def test_when_not_configured_there_is_no_backend(monkeypatch):
    monkeypatch.setattr(settings, "llm_backend", None)

    assert factory.get_llm_backend() is None
    state = await factory.availability()
    assert state.status == "not_configured"


def test_the_backend_is_cached_by_the_config_value(monkeypatch):
    """#119: cambiar un ajuste da otro cliente; repetirlo, el mismo."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_url", URL)
    monkeypatch.setattr(settings, "llm_model", "qwen3.5:27b")
    first = factory.get_llm_backend()

    assert isinstance(first, OllamaClient)
    assert first.model == "qwen3.5:27b"
    assert factory.get_llm_backend() is first

    monkeypatch.setattr(settings, "llm_model", "qwen3.5:2b")
    other = factory.get_llm_backend()
    assert isinstance(other, OllamaClient)
    assert other is not first
    assert other.model == "qwen3.5:2b"


def test_the_factory_always_gives_the_config_sampling(monkeypatch):
    """#192: el agente lo manda siempre, y cambiarlo da otro cliente (#119)."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_url", URL)
    monkeypatch.setattr(settings, "llm_temperature", 0.6)
    monkeypatch.setattr(settings, "llm_presence_penalty", 0.0)
    first = factory.get_llm_backend()

    assert isinstance(first, OllamaClient)
    assert (first.temperature, first.presence_penalty) == (0.6, 0.0)

    monkeypatch.setattr(settings, "llm_temperature", 1.0)
    other = factory.get_llm_backend()
    assert isinstance(other, OllamaClient)
    assert other is not first
    assert other.temperature == 1.0


def test_the_factory_gives_the_config_cap(monkeypatch):
    """#208: el tope de salida llega al cliente, y cambiarlo da otro (#119)."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_url", URL)
    monkeypatch.setattr(settings, "llm_num_predict", 1500)
    first = factory.get_llm_backend()

    assert isinstance(first, OllamaClient)
    assert first.num_predict == 1500

    monkeypatch.setattr(settings, "llm_num_predict", None)
    other = factory.get_llm_backend()
    assert isinstance(other, OllamaClient)
    assert other is not first
    assert other.num_predict is None


def test_the_declared_card_is_published_with_its_model(monkeypatch):
    # El backend, fijado: con `grabado` la ficha es otra (#265), y sin fijarlo
    # dependería del `.env` de quien ejecute la prueba.
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_model", CARD["model_id"])

    assert factory.effective_card() == CARD


def test_with_another_model_the_measurements_stop_being_published(monkeypatch):
    """#119: las limitaciones medidas eran de otro modelo."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_model", "otro:7b")

    card = factory.effective_card()

    assert card["model_id"] == "otro:7b"
    assert card["type"] == "opaque"
    assert card["task"] == CARD["task"]
    assert len(card["limitations"]) == 1
    assert card["limitations"][0].startswith("SIN EVALUAR")


# ----- La factoría, con respuestas grabadas (#265) -----


def test_with_recorded_backend_it_is_the_player_of_its_recording(
    sample_recording,
):
    backend = factory.get_llm_backend()

    assert isinstance(backend, RecordingPlayer)
    assert backend.path.name == "prueba.json"
    assert factory.get_llm_backend() is backend


def test_with_recorded_backend_only_another_recording_gives_another_player(
    sample_recording, monkeypatch
):
    """De la configuración sólo le importa el nombre: cambiar la URL de Ollama
    no vuelve a leer la grabación."""
    first = factory.get_llm_backend()

    monkeypatch.setattr(settings, "llm_url", "http://otra.prueba:11434")
    assert factory.get_llm_backend() is first

    monkeypatch.setattr(settings, "llm_recording", "otra")
    assert factory.get_llm_backend() is not first


@pytest.mark.asyncio
async def test_with_recorded_backend_it_is_available_and_says_from_when(
    sample_recording,
):
    state = await factory.availability()

    assert state.status == "available"
    assert state.model == "qwen3.5:27b"
    assert "13 de noviembre de 2026" in state.detail


def test_with_recorded_backend_the_card_is_the_recording_one(
    sample_recording, monkeypatch
):
    """`llm_model` no se usa: el texto lo escribió el modelo grabado. Con otro
    configurado, la ficha no dice «SIN EVALUAR», que sería de ése."""
    monkeypatch.setattr(settings, "llm_model", "otro:7b")

    card = factory.effective_card()

    assert card["model_id"] == "qwen3.5:27b"
    assert card["name"] == "Respuestas grabadas de qwen3.5:27b"
    assert card["type"] == "opaque"
    assert not any(
        limitation.startswith("SIN EVALUAR") for limitation in card["limitations"]
    )


def test_with_recorded_backend_it_publishes_that_it_is_a_recording(sample_recording):
    assert factory.recording() == {
        "model": "qwen3.5:27b",
        "recorded_at": date(2026, 11, 13),
        "commit": "abc1234",
    }


@pytest.mark.parametrize("backend", [None, "ollama"])
def test_without_recorded_backend_no_recording_is_published(monkeypatch, backend):
    monkeypatch.setattr(settings, "llm_backend", backend)

    assert factory.recording() is None


@pytest.mark.asyncio
async def test_with_recorded_backend_and_without_its_file_it_is_not_available(
    sample_recording, monkeypatch
):
    monkeypatch.setattr(settings, "llm_recording", "no-existe")

    state = await factory.availability()

    assert state.status == "model_missing"
    assert factory.recording() is None
