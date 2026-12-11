"""Tests del backend que reproduce respuestas grabadas (#265).

Se llama a `chat()` con las conversaciones que le mandaría el agente, sin el
bucle ni MCP: lo que se prueba es qué reproduce y cuándo se niega. Que el bucle
ejecute de verdad lo que pide una vuelta grabada lo prueba
`tests/agent/test_agent.py`.

La grabación es pequeña y está escrita aquí: dos turnos, uno con una vuelta
cortada (#208), y resultados con una cifra, un texto y un booleano, que son las
tres cosas que la comparación trata distinto.
"""

import copy
import json
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from backend.agent.agent import ASK_FOR_ANSWER
from backend.integrations.llm.base import Message
from backend.integrations.llm.recorded import (
    HAS_CHANGED,
    NO_RECORDING,
    RecordingPlayer,
    normalize,
)

PROMPT = "Eres el asistente de prueba."

QUERY_1 = "Analiza el titular 'You Won't Believe This'"
QUERY_2 = "¿Con qué peso contribuye cada palabra de 'You Won't Believe This'?"

ANALYSIS = {"verdict": "stylistic_clickbait", "probability": 0.951, "decided": True}
WEIGHTS = {"probability": 0.994, "top_cues": [["you", 1.75], ["believe", 0.42]]}

NARRATION_1 = "Es clickbait de forma: la dedicada da 0,951."
NARRATION_2 = "Lo que más pesa es «you», con 1,75."

METRICS = {"prompt_tokens": 3100, "output_tokens": 240, "load_s": 0.1, "total_s": 9.5}


def _round_number(results: list[tuple[str, dict]], **response) -> dict:
    """Una vuelta grabada: los resultados que recibió y lo que respondió."""
    return {
        "tool_results": [
            {"tool_name": name, "content": json.dumps(data, ensure_ascii=False)}
            for name, data in results
        ],
        "response": {
            "content": "",
            "tool_calls": [],
            "metrics": METRICS,
            "truncated": False,
            **response,
        },
    }


RECORDING = {
    "model": "qwen3.5:27b",
    "model_digest": "7653528ba5cb",
    "recorded_at": "2026-11-13",
    "commit": "abc1234",
    "prompt": {"name": "06-dato", "text": PROMPT},
    "takes": {"recorded": 3, "chosen": 2},
    "conditions": {"num_ctx": 16384},
    "turns": [
        {
            "query": QUERY_1,
            "rounds": [
                _round_number(
                    [],
                    tool_calls=[
                        {
                            "name": "analyze_headline",
                            "arguments": {"headline": "You Won't Believe This"},
                        }
                    ],
                ),
                _round_number([("analyze_headline", ANALYSIS)], content=NARRATION_1),
            ],
        },
        {
            "query": QUERY_2,
            "rounds": [
                _round_number(
                    [],
                    tool_calls=[
                        {
                            "name": "detect_clickbait_linear",
                            "arguments": {"headline": "You Won't Believe This"},
                        }
                    ],
                ),
                # El tope de salida la cortó a media frase, y el agente le
                # pidió la respuesta: es la vuelta siguiente (#208).
                _round_number(
                    [("detect_clickbait_linear", WEIGHTS)],
                    content="Lo que más pe",
                    truncated=True,
                ),
                _round_number([], content=NARRATION_2),
            ],
        },
    ],
}


@pytest.fixture
def player(tmp_path: Path) -> RecordingPlayer:
    path = tmp_path / "demostracion.json"
    path.write_text(json.dumps(RECORDING, ensure_ascii=False), encoding="utf-8")
    return RecordingPlayer(path)


def _messages(
    query: str,
    *after: Message,
    history: tuple[Message, ...] = (),
    prompt: str = PROMPT,
) -> list[Message]:
    """La conversación como la monta el agente: prompt, historial, consulta y
    lo que haya pasado ya en este turno."""
    return [
        {"role": "system", "content": prompt},
        *history,
        {"role": "user", "content": query},
        *after,
    ]


def _asked(name: str, arguments: dict) -> Message:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"name": name, "arguments": arguments}],
    }


def _returns(name: str, data: dict) -> Message:
    return {
        "role": "tool",
        "tool_name": name,
        "content": json.dumps(data, ensure_ascii=False),
    }


ASKS_FOR_ANALYSIS = _asked("analyze_headline", {"headline": "You Won't Believe This"})


async def _responds(player: RecordingPlayer, messages: list[Message]) -> dict:
    result = await player.chat(messages, [], think=True)
    assert result.success
    return result.unwrap()


# ----- Lo que reproduce -----


@pytest.mark.asyncio
async def test_replays_the_requested_tools_with_their_arguments(player):
    response = await _responds(player, _messages(QUERY_1))

    assert response["tool_calls"] == [
        {
            "name": "analyze_headline",
            "arguments": {"headline": "You Won't Believe This"},
        }
    ]
    # Las medidas son las del día que se grabó: lo que costó de verdad.
    assert response["metrics"] == METRICS
    assert response["truncated"] is False


@pytest.mark.asyncio
async def test_with_the_recorded_result_it_replays_the_narration(player):
    response = await _responds(
        player,
        _messages(QUERY_1, ASKS_FOR_ANALYSIS, _returns("analyze_headline", ANALYSIS)),
    )

    assert response["content"] == NARRATION_1
    assert response["tool_calls"] == []


@pytest.mark.asyncio
async def test_a_truncated_round_is_replayed_and_then_the_requested_one(player):
    """La vuelta se cuenta por las respuestas del modelo desde la consulta,
    también la cortada a la que sigue `ASK_FOR_ANSWER` (#208)."""
    asks_for_weights = _asked(
        "detect_clickbait_linear", {"headline": "You Won't Believe This"}
    )
    weights = _returns("detect_clickbait_linear", WEIGHTS)

    truncated = await _responds(player, _messages(QUERY_2, asks_for_weights, weights))
    assert truncated["truncated"] is True

    requested = await _responds(
        player,
        _messages(
            QUERY_2,
            asks_for_weights,
            weights,
            {"role": "assistant", "content": truncated["content"]},
            {"role": "system", "content": ASK_FOR_ANSWER},
        ),
    )
    assert requested["content"] == NARRATION_2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "history",
    [
        (),
        (
            {"role": "user", "content": QUERY_1},
            {"role": "assistant", "content": NARRATION_1},
            {"role": "system", "content": "Aviso del historial."},
        ),
    ],
    ids=["without-history", "with-history"],
)
async def test_looks_up_by_the_last_turn_with_or_without_history(player, history):
    """La pantalla recorta el historial quitando los turnos más antiguos, y
    empezar una conversación nueva lo vacía: el turno 2 tiene que reproducirse
    igual. Lo que narra se sigue comprobando, con los resultados de este turno."""
    response = await _responds(player, _messages(QUERY_2, history=history))

    assert response["tool_calls"][0]["name"] == "detect_clickbait_linear"


@pytest.mark.asyncio
async def test_the_query_is_looked_up_ignoring_case_spaces_and_curly_quotes(
    player,
):
    pasted = "  analiza el   TITULAR ‘You Won’t Believe This’ "

    response = await _responds(player, _messages(pasted))

    assert response["tool_calls"][0]["name"] == "analyze_headline"
    assert normalize(pasted) == normalize(QUERY_1)


@pytest.mark.asyncio
async def test_the_recording_stays_intact_even_if_the_returned_value_is_modified(
    player,
):
    first = await _responds(player, _messages(QUERY_1))
    original = copy.deepcopy(first)
    first["tool_calls"].append({"name": "otra", "arguments": {}})
    first["tool_calls"][0]["arguments"]["headline"] = "cambiado"

    second = await _responds(player, _messages(QUERY_1))

    assert second == original


@pytest.mark.asyncio
@pytest.mark.parametrize("probability", [0.950, 0.952], ids=["-0,001", "+0,001"])
async def test_a_figure_that_moves_by_a_thousandth_is_replayed(player, probability):
    """El agente redondea a tres decimales lo que lee el modelo, y otro equipo
    puede redondear distinto en la tercera cifra."""
    moved = {**ANALYSIS, "probability": probability}

    response = await _responds(
        player,
        _messages(QUERY_1, ASKS_FOR_ANALYSIS, _returns("analyze_headline", moved)),
    )

    assert response["content"] == NARRATION_1


# ----- Lo que no reproduce -----


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"probability": 0.953},
        {"probability": 0.949},
        {"verdict": "factual"},
        {"decided": 1},
        {"decided": False},
    ],
    ids=["+0,002", "-0,002", "other-verdict", "boolean-as-number", "other-boolean"],
)
async def test_with_a_result_different_from_the_recorded_one_it_does_not_narrate(
    player, change
):
    """R13.4: contaría un resultado que no es el que se ve en las tarjetas.

    Un test de una salida pública afirma lo que NO está en ella (#185): la
    narración grabada no aparece, ni entera ni en parte."""
    different = {**ANALYSIS, **change}

    response = await _responds(
        player,
        _messages(QUERY_1, ASKS_FOR_ANALYSIS, _returns("analyze_headline", different)),
    )

    assert response["content"] == HAS_CHANGED.format(date="13 de noviembre de 2026")
    assert "0,951" not in response["content"]
    assert response["tool_calls"] == []
    assert response["metrics"]["output_tokens"] is None


@pytest.mark.asyncio
async def test_with_the_result_of_another_tool_it_does_not_narrate(player):
    response = await _responds(
        player,
        _messages(
            QUERY_1, ASKS_FOR_ANALYSIS, _returns("detect_clickbait_lexical", ANALYSIS)
        ),
    )

    assert NARRATION_1 not in response["content"]


@pytest.mark.asyncio
async def test_with_an_extra_result_it_does_not_narrate(player):
    response = await _responds(
        player,
        _messages(
            QUERY_1,
            ASKS_FOR_ANALYSIS,
            _returns("analyze_headline", ANALYSIS),
            _returns("analyze_headline", ANALYSIS),
        ),
    )

    assert NARRATION_1 not in response["content"]


@pytest.mark.asyncio
async def test_with_another_prompt_it_replays_nothing(player):
    """La grabación es lo que escribió el modelo con UNAS instrucciones: con
    otras, no se puede decir que hubiera escrito lo mismo."""
    with capture_logs() as logged:
        response = await _responds(player, _messages(QUERY_1, prompt="Otro prompt."))

    assert response["tool_calls"] == []
    assert response["content"].startswith("Lo que recibe el modelo ha cambiado")
    (event,) = [line for line in logged if line["event"] == "grabado.ha_cambiado"]
    assert event["motivo"] == "prompt"


@pytest.mark.asyncio
async def test_if_more_rounds_than_recorded_are_requested_it_makes_none_up(player):
    response = await _responds(
        player,
        _messages(
            QUERY_1,
            ASKS_FOR_ANALYSIS,
            _returns("analyze_headline", ANALYSIS),
            {"role": "assistant", "content": NARRATION_1},
            {"role": "system", "content": ASK_FOR_ANSWER},
        ),
    )

    assert response["content"].startswith("Lo que recibe el modelo ha cambiado")


@pytest.mark.asyncio
async def test_an_unrecorded_query_says_which_ones_are(player):
    response = await _responds(player, _messages("¿Qué tiempo hace en Madrid?"))

    assert response["tool_calls"] == []
    assert "no está entre las grabadas" in response["content"]
    assert f"«{QUERY_1}»" in response["content"]
    assert f"«{QUERY_2}»" in response["content"]
    assert response["metrics"] == {
        "prompt_tokens": None,
        "output_tokens": None,
        "load_s": 0.0,
        "total_s": 0.0,
    }


# ----- Disponibilidad, ficha y lo que se publica -----


@pytest.mark.asyncio
async def test_is_available_and_says_the_answers_are_recorded(player):
    availability = await player.availability()

    assert availability.status == "available"
    assert availability.model == "qwen3.5:27b"
    assert "13 de noviembre de 2026" in availability.detail
    assert "consultas grabadas" in availability.detail


def test_publishes_the_model_the_date_and_the_commit(player):
    information = player.info()

    assert information is not None
    assert information["model"] == "qwen3.5:27b"
    assert information["recorded_at"].isoformat() == "2026-11-13"
    assert information["commit"] == "abc1234"


def test_the_card_is_opaque_and_says_where_it_comes_from(player):
    card = player.card()

    assert card["type"] == "opaque"
    assert card["model_id"] == "qwen3.5:27b"
    assert card["name"] == "Respuestas grabadas de qwen3.5:27b"
    limitations = " ".join(card["limitations"])
    for datum in ("`abc1234`", "`06-dato`", "13 de noviembre de 2026", "la 2.ª"):
        assert datum in limitations
    # Se lee en castellano: el margen, con coma decimal.
    assert "±0,001" in limitations
    assert "0.001" not in limitations
    assert f"«{QUERY_2}»" in limitations


@pytest.mark.asyncio
async def test_without_the_file_it_says_so_and_does_not_raise(tmp_path):
    player = RecordingPlayer(tmp_path / "no-existe.json")

    with capture_logs() as logged:
        result = await player.chat(_messages(QUERY_1), [])
        availability = await player.availability()

    assert not result.success
    assert result.error == NO_RECORDING
    assert availability.status == "model_missing"
    assert player.info() is None
    assert player.card()["limitations"] == [NO_RECORDING]
    # Se lee una sola vez, y el motivo va al registro.
    assert [line["event"] for line in logged].count("grabado.ilegible") == 1


@pytest.mark.asyncio
async def test_a_malformed_file_does_not_publish_the_validator_error(tmp_path):
    """El texto de una excepción de librería no va a una salida pública (#163):
    el `detail` lo enseña la pantalla."""
    path = tmp_path / "rota.json"
    path.write_text(json.dumps({"model": "qwen3.5:27b"}), encoding="utf-8")
    player = RecordingPlayer(path)

    with capture_logs() as logged:
        availability = await player.availability()

    assert availability.status == "model_missing"
    assert availability.detail == NO_RECORDING
    assert "Field required" not in availability.detail
    (event,) = [line for line in logged if line["event"] == "grabado.ilegible"]
    assert event["tipo"] == "ValidationError"
    assert "Field required" in event["detalle"]
