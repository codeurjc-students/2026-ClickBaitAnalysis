"""El modo de invocación de `detect_clickbait`, configurable (#159).

Desde #119 se podía cambiar QUÉ modelo ejecuta la señal, pero siempre se le
llamaba como clasificador y con las etiquetas de `Stremie`. Ahora la
configuración dice también CÓMO se le llama —clasificador o zero-shot— y qué
palabra del modelo corresponde a cada etiqueta del contrato.

Los casos de los mensajes de error se provocaron antes con los modelos reales
(`spikes/invocacion_casos.py`): un clasificador pedido como zero-shot no falla,
responde casi a cara o cruz; un modelo de inferencia (NLI) pedido como
clasificador responde «neutral».
"""

from typing import get_args

import pytest
from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError

from backend.config.settings import (
    ClickbaitLabel,
    ModelWithInvocation,
    Settings,
    settings,
)
from backend.core.language import ENGLISH
from backend.core.models import ToolResult
from backend.integrations.nlp import dedicated, model_cards
from backend.integrations.nlp import tool as nlp_tool
from backend.integrations.nlp.factory import (
    effective_card,
    get_invocation,
    get_model_id,
)
from backend.integrations.nlp.local import LocalNLPClient

_KEYS = {"guardian_api_key": "x", "nyt_api_key": "x", "hf_token": "x"}

BART = "facebook/bart-large-mnli"
ZERO_SHOT_WITH_QUESTION = {
    "id": BART,
    "task": "zero-shot-classification",
    "labels": {"sensationalist headline": "clickbait", "news report": "factual news"},
}
ELOZANO = {
    "id": "elozano/bert-base-cased-clickbait-news",
    "labels": {"Clickbait": "clickbait", "Normal": "factual news"},
}


class _Spy:
    """Un backend que anota cada llamada y responde lo que se le diga."""

    def __init__(self, label: str = "clickbait") -> None:
        self.label = label
        self.calls: list[tuple] = []

    async def classify(self, text, model):
        self.calls.append(("classify", model))
        return ToolResult.ok({"label": self.label, "score": 0.8})

    async def zero_shot(self, text, model, labels):
        self.calls.append(("zero_shot", model, labels))
        return ToolResult.ok({"label": self.label, "score": 0.7})


# --La señal


@pytest.mark.asyncio
async def test_as_zero_shot_it_asks_its_labels_and_translates_the_winner():
    spy = _Spy("sensationalist headline")

    result = await dedicated.detect(
        spy,
        "10 Amazing Things",
        BART,
        dedicated.ZERO_SHOT,
        ZERO_SHOT_WITH_QUESTION["labels"],
    )

    assert spy.calls == [
        ("zero_shot", BART, ["sensationalist headline", "news report"])
    ]
    assert result.unwrap() == {"label": "clickbait", "score": 0.7}


@pytest.mark.asyncio
async def test_without_labels_zero_shot_asks_the_contract_ones():
    """Las mismas con que E3-02 y #109 midieron a BART."""
    spy = _Spy("factual news")

    result = await dedicated.detect(spy, "Un titular", BART, dedicated.ZERO_SHOT)

    assert spy.calls == [("zero_shot", BART, ["clickbait", "factual news"])]
    assert result.unwrap()["label"] == "factual news"


@pytest.mark.asyncio
async def test_a_classifier_with_another_vocabulary_is_translated():
    """El caso de #119: `elozano` dice «Normal» donde el dedicado dice «Not
    Clickbait», y con un titular clickbait no se notaba."""
    spy = _Spy("Normal")

    with_its_labels = await dedicated.detect(
        spy, "Un titular", ELOZANO["id"], labels=ELOZANO["labels"]
    )
    without_them = await dedicated.detect(spy, "Un titular", ELOZANO["id"])

    assert with_its_labels.unwrap()["label"] == "factual news"
    assert not without_them.success
    assert "Normal" in (without_them.error or "")


@pytest.mark.asyncio
async def test_an_nli_requested_as_classifier_says_it_is_a_zero_shot():
    """Medido: BART como clasificador responde «neutral» a los dos titulares."""
    result = await dedicated.detect(_Spy("neutral"), "Un titular", BART)

    assert not result.success
    assert "zero-shot" in (result.error or "")


@pytest.mark.asyncio
async def test_a_classifier_requested_as_zero_shot_fails_instead_of_making_things_up(
    monkeypatch,
):
    """Medido: `transformers` sólo lo avisa en su log, y el dedicado así da
    0,506 a «factual news» con un titular clickbait. Se corta antes de llamar."""

    class _PipelineWithoutEntailment:
        entailment_id = -1
        called = False

        def __call__(self, *arguments, **options):
            self.called = True
            return {"labels": ["clickbait"], "scores": [0.5]}

    pipeline = _PipelineWithoutEntailment()
    client = LocalNLPClient()
    monkeypatch.setattr(client, "_get_pipeline", lambda task, model: pipeline)

    result = await client.zero_shot(
        "Un titular", "Stremie/roberta-base-clickbait", ["clickbait", "factual news"]
    )

    assert not result.success
    assert "NLI" in (result.error or "")
    assert not pipeline.called


# --La configuración


def test_the_allowed_labels_are_the_contract_ones():
    """`settings` no puede importar la señal, así que la lista va en los dos
    sitios; este test es el que las ata."""
    assert (
        set(get_args(ClickbaitLabel))
        == set(dedicated.LABELS.values())
        == set(dedicated.ZERO_SHOT_LABELS.values())
    )


def test_the_mode_is_read_from_the_environment_as_json(monkeypatch):
    monkeypatch.setenv(
        "NLP_MODELS",
        '{"detect_clickbait": {"id": "facebook/bart-large-mnli",'
        ' "task": "zero-shot-classification"},'
        ' "analyze_sentiment": "otro/tono"}',
    )

    models = Settings(**_KEYS).nlp_models

    assert models["detect_clickbait"] == ModelWithInvocation(
        id=BART, task="zero-shot-classification"
    )
    # La cadena de siempre sigue valiendo.
    assert models["analyze_sentiment"] == "otro/tono"


def test_the_mode_only_applies_to_detect_clickbait():
    with pytest.raises(ValidationError):
        Settings(nlp_models={"analyze_sentiment": {"id": "otro/tono"}}, **_KEYS)


@pytest.mark.parametrize(
    "labels",
    [
        {"sensationalist headline": "clickbait"},  # falta «factual news»
        {"a": "clickbait", "b": "noticia"},  # «noticia» no es del contrato
    ],
)
def test_the_labels_lead_to_both_contract_ones(labels):
    """Si falta una, el modelo nunca podría darla."""
    with pytest.raises(ValidationError):
        Settings(
            nlp_models={"detect_clickbait": {"id": BART, "labels": labels}},
            **_KEYS,
        )


def test_when_not_configured_it_is_the_card_one_as_classifier():
    invocation = get_invocation("detect_clickbait", ENGLISH)

    assert invocation.id == model_cards.model_id_of("detect_clickbait", ENGLISH)
    assert invocation.task == "text-classification"
    assert invocation.labels is None


def test_with_the_mode_configured_the_id_stays_the_same(monkeypatch):
    monkeypatch.setattr(
        settings,
        "nlp_models",
        {"detect_clickbait": ModelWithInvocation(**ZERO_SHOT_WITH_QUESTION)},
    )

    assert get_model_id("detect_clickbait", ENGLISH) == BART
    assert (
        get_invocation("detect_clickbait", ENGLISH).task == "zero-shot-classification"
    )


# --Las dos fachadas


@pytest.mark.asyncio
async def test_both_facades_call_as_the_config_says(monkeypatch):
    """Configurado DESPUÉS de importar y de registrar las herramientas: el modo
    se resuelve en cada llamada, como el id (#87)."""
    from backend.analysis import orchestrator

    monkeypatch.setattr(
        settings,
        "nlp_models",
        {"detect_clickbait": ModelWithInvocation(**ZERO_SHOT_WITH_QUESTION)},
    )
    expected = ("zero_shot", BART, ["sensationalist headline", "news report"])

    rest_spy = _Spy("sensationalist headline")
    monkeypatch.setattr(orchestrator, "get_nlp_backend", lambda: rest_spy)
    signals = {signal.name: signal for signal in orchestrator._SIGNALS}
    result = await orchestrator._run_one(
        signals["detect_clickbait"], "Un titular", None, ENGLISH
    )
    assert rest_spy.calls == [expected]
    assert result.is_clickbait is True

    mcp_spy = _Spy("news report")
    monkeypatch.setattr(nlp_tool, "get_nlp_backend", lambda: mcp_spy)
    mcp = FastMCP("test")
    nlp_tool.register(mcp)
    await mcp.call_tool("detect_clickbait", {"headline": "Un titular"})
    assert mcp_spy.calls == [expected]


# --La ficha


def test_a_zero_shot_card_publishes_what_it_is_asked(monkeypatch):
    """Las etiquetas de un zero-shot son la pregunta: con otras, el mismo modelo
    da otro resultado. Si no se publican, la ficha esconde la mitad del
    modelo."""
    monkeypatch.setattr(
        settings,
        "nlp_models",
        {"detect_clickbait": ModelWithInvocation(**ZERO_SHOT_WITH_QUESTION)},
    )

    card = effective_card("detect_clickbait", ENGLISH)

    assert card["model_id"] == BART
    assert "zero-shot" in card["name"]
    assert "zero-shot" in card["task"]
    text = " ".join(card["limitations"])
    assert "SIN EVALUAR" in text
    assert "«sensationalist headline»" in text
    assert "«news report»" in text


def test_a_classifier_card_with_other_labels_says_the_translation(
    monkeypatch,
):
    monkeypatch.setattr(
        settings, "nlp_models", {"detect_clickbait": ModelWithInvocation(**ELOZANO)}
    )

    text = " ".join(effective_card("detect_clickbait", ENGLISH)["limitations"])

    assert "«Normal» → factual news" in text


def test_the_declared_one_set_as_an_object_does_not_change_the_card(monkeypatch):
    """Poner el modelo que ya estaba, como clasificador y sin etiquetas, no es
    sustituirlo (como con la cadena, #119)."""
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait"]
    monkeypatch.setattr(
        settings,
        "nlp_models",
        {"detect_clickbait": ModelWithInvocation(id=declared["model_id"])},
    )

    card = effective_card("detect_clickbait", ENGLISH)

    assert card["model_id"] == declared["model_id"]
    assert card["limitations"] == declared["limitations"]
