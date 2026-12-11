import asyncio
import builtins
import importlib
import json
import sys
import threading
import time
import types
from functools import partial

import pytest
import respx  # Usamos en vez de htttp, ya que no hacemos llamadas de verdad, mockeamos
from httpx import Response, TimeoutException
from huggingface_hub.errors import LocalEntryNotFoundError
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import ValidationError
from structlog.testing import capture_logs

from backend.config.settings import ModelWithInvocation, Settings, settings
from backend.core.language import ENGLISH, SPANISH, UNDETERMINED
from backend.core.models import ToolResult
from backend.integrations.nlp import dependencies, lexical, linear, model_cards
from backend.integrations.nlp import tool as nlp_tool
from backend.integrations.nlp.factory import (
    effective_card,
    get_incoherence_detector,
    get_model_id,
    get_nlp_backend,
    get_threshold,
    get_top_cues,
    languages_of,
    reason_if_body_not_compared,
    reason_if_not_analyzed,
)
from backend.integrations.nlp.incoherence import IncoherenceDetector
from backend.integrations.nlp.local import LocalNLPClient
from backend.integrations.nlp.remote import HFClient

MODELS_URL = "https://router.huggingface.co/hf-inference/models/"


@pytest.fixture(autouse=True)
def _test_token_if_missing(monkeypatch):
    """Desde #259 `HF_TOKEN` es opcional y el CI no lo trae: sin él, la vía
    remota no pide nada, así que las pruebas que hacen de Hugging Face con
    `respx` reciben uno de prueba. Uno de verdad no se toca."""
    if not HFClient.API_KEY:
        monkeypatch.setattr(HFClient, "API_KEY", "token-hf-de-prueba-259")


# -----HF CLIENT-----
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        partial(HFClient.classify, text="titular", model="org/modelo"),
        partial(
            HFClient.zero_shot, text="titular", model="org/modelo", labels=["a", "b"]
        ),
    ],
    ids=["classify", "zero_shot"],
)
async def test_the_remote_path_without_token_requests_nothing_and_says_it_is_missing(
    monkeypatch, call
):
    """#259: sin `HF_TOKEN` el sistema arranca, y la vía remota —de pago desde
    #236— dice qué falta, en vez de mandar `Bearer None` y recibir un 401."""
    monkeypatch.setattr(HFClient, "API_KEY", None)
    # La ruta, en el enrutador de ESTE `with`: con argumentos, `respx.mock`
    # crea uno nuevo, y `respx.post` la dejaría en el global, donde capturaría
    # las peticiones de las pruebas siguientes.
    with respx.mock(assert_all_called=False) as router:
        path = router.post(url__startswith=MODELS_URL)
        result = await call(HFClient())

    assert not path.called
    assert not result.success
    assert "HF_TOKEN" in result.error


# classify
@pytest.mark.asyncio
async def test_classify_returns_top_label():
    model = "distilbert/distilbert-base-uncased-finetuned-sst-2-english"
    payload = [
        [
            {"label": "POSITIVE", "score": 0.99},
            {"label": "NEGATIVE", "score": 0.01},
        ]
    ]  # respuesta doble-anidada [[{label, score}]]
    with respx.mock:
        respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(200, json=payload)
        )
        result = await HFClient().classify("great movie", model)

    assert result.success
    assert result.data == {"label": "POSITIVE", "score": 0.99}


@pytest.mark.asyncio
async def test_classify_unexpected_shape_returns_fail():
    model = "some/model"
    with respx.mock:
        respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(200, json={"unexpected": "shape"})
        )
        result = await HFClient().classify("text", model)

    assert not result.success
    assert result.error


# Una respuesta con forma inesperada NO se publica: sale por `/analyze`, por
# `/tools/.../execute` y por MCP, que leerá el LLM del agente. Era la quinta
# puerta de #89, y el test de arriba no la veía: sólo pedía que hubiera error.
PROVIDER_MARKER = "detalle-interno-del-proveedor"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        lambda client, model: client.classify("text", model),
        lambda client, model: client.zero_shot(
            "text", model, ["clickbait", "factual news"]
        ),
    ],
    ids=["classify", "zero_shot"],
)
async def test_an_unexpected_hf_response_is_not_published(call):
    model = "some/model"
    with respx.mock, capture_logs() as logged:
        respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(200, json={"inesperado": PROVIDER_MARKER})
        )
        result = await call(HFClient(), model)

    assert not result.success
    assert PROVIDER_MARKER not in result.error
    assert model in result.error
    assert "no previsto" in result.error
    # Y lo que no se publica se registra: sanear sin registrar ciega la
    # depuración (#89).
    failure = next(line for line in logged if line["event"] == "nlp.remoto.fallo")
    assert failure["modelo"] == model
    assert PROVIDER_MARKER in failure["respuesta"]
    # Con su traza (R10.2, #292): el tipo y el mensaje no dicen dónde falló.
    assert "Traceback (most recent call last)" in failure.get("traza", "")


@pytest.mark.asyncio
async def test_classify_http_error_propagates():
    model = "some/model"
    with respx.mock:
        route = respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(
                500, text="Internal Server Error"
            )  # 500 para no propagar
        )
        result = await HFClient().classify("text", model)

    assert not result.success
    assert "500" in result.error
    assert route.call_count == 1  # Solo se llama una vez (usar count en reintentos)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        lambda client, model: client.classify("text", model),
        lambda client, model: client.zero_shot(
            "text", model, ["clickbait", "factual news"]
        ),
    ],
    ids=["classify", "zero_shot"],
)
async def test_a_402_says_credit_is_missing_without_publishing_the_body(call):
    """Hugging Face retiró el crédito gratuito el 7 oct 2026, y la vía remota
    responde 402 en el tono (`classify`) y en BART (`zero_shot`). La tarjeta
    decía «HTTP 402 Payment Required» a secas y la causa sólo quedaba en el log
    (#236). El cuerpo del proveedor sigue sin publicarse (#89, #185)."""
    model = "some/model"
    body = {"error": f"You have no remaining credits. {PROVIDER_MARKER}"}
    with respx.mock, capture_logs() as logged:
        respx.post(f"{MODELS_URL}{model}").mock(return_value=Response(402, json=body))
        result = await call(HFClient(), model)

    assert not result.success
    assert "HTTP 402" in result.error
    assert "falta de crédito" in result.error
    assert PROVIDER_MARKER not in result.error
    assert "remaining credits" not in result.error
    error_http = next(line for line in logged if line["event"] == "api.error_http")
    assert PROVIDER_MARKER in error_http["cuerpo"]


# zero_shot


@pytest.mark.asyncio
async def test_zero_shot_returns_top_label():
    model = "facebook/bart-large-mnli"
    payload = [
        {"label": "clickbait", "score": 0.79},
        {"label": "factual news", "score": 0.21},
    ]
    with respx.mock:
        respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(200, json=payload)
        )
        result = await HFClient().zero_shot(
            "headline", model, ["clickbait", "factual news"]
        )

    assert result.success
    assert result.data == {"label": "clickbait", "score": 0.79}


@pytest.mark.asyncio
async def test_zero_shot_sends_candidate_labels():
    model = "facebook/bart-large-mnli"
    labels = ["clickbait", "factual news"]
    with respx.mock:
        route = respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(200, json=[{"label": "clickbait", "score": 0.9}])
        )
        await HFClient().zero_shot("headline", model, labels)

    # El cuerpo de la petición debe incluir inputs + candidate_labels.
    sent = json.loads(route.calls.last.request.content)
    assert sent["inputs"] == "headline"
    assert sent["parameters"]["candidate_labels"] == labels


# auth


@pytest.mark.asyncio
async def test_request_sends_bearer_header():
    model = "some/model"
    with respx.mock:
        route = respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(200, json=[[{"label": "X", "score": 1.0}]])
        )
        await HFClient().classify("t", model)

    assert route.calls.last.request.headers["Authorization"].startswith("Bearer ")


# ------ LocalNLPClient


def fake_pipe_classify(text, **options):
    return [{"label": "POSITIVE", "score": 0.99}]


# evitar error fake_pipe_classify() takes 0 positional arguments but 1 was given'


@pytest.mark.asyncio
async def test_classify_local(monkeypatch):

    model = "cardiffnlp/twitter-roberta-base-sentiment-latest"
    client = LocalNLPClient()
    monkeypatch.setattr(client, "_get_pipeline", lambda task, model: fake_pipe_classify)
    # client = Objeto que modificamos
    # atributo como string
    # lambda se usa porque get pipeline tambien devuelve un callable (pipe)

    # Basicamente modifica _get_pipeline para que devuelva un callable (fake_pipe)

    # Proxy

    result = await client.classify("great movie", model)
    assert result.success
    assert result.data == {"label": "POSITIVE", "score": 0.99}


@pytest.mark.asyncio
async def test_classify_trims_what_does_not_fit_in_the_model(monkeypatch):
    """La pipeline de text-classification no recorta por defecto, y un texto
    de más de 512 piezas tumbaba la dedicada y el tono con «motivo no
    previsto». `truncation=True` solo no basta: el tokenizador del tono inglés
    declara un tope de 1e+30, y con él sigue fallando. Medido con los cuatro
    modelos servidos en `spikes/recorte_512.py`."""
    received = {}

    def tracking_pipe(text, **options):
        received.update(options)
        return [{"label": "OK", "score": 1.0}]

    client = LocalNLPClient()
    monkeypatch.setattr(client, "_get_pipeline", lambda task, model: tracking_pipe)

    result = await client.classify("un texto largo", "modelo")

    assert result.success
    assert received == {"truncation": True, "max_length": 512}


def fake_pipe_zero_shot(text, candidate_labels):
    return {"labels": ["clickbait", "factual news"], "scores": [0.79, 0.21]}


@pytest.mark.asyncio
async def test_zero_shot_local(monkeypatch):

    model = "facebook/bart-large-mnli"
    client = LocalNLPClient()
    monkeypatch.setattr(
        client, "_get_pipeline", lambda task, model: fake_pipe_zero_shot
    )
    result = await client.zero_shot(
        "random_headline", model, ["clickbait", "factual news"]
    )

    assert result.success
    assert result.data == {"label": "clickbait", "score": 0.79}


# ------ Manejo de errores


@pytest.mark.asyncio
async def test_classify_error_returns_fail(monkeypatch):
    # Si _get_pipeline falla classify devuelve fail, no revienta.
    # lambda no puede raise (es una sola expresion) asi queusamos un def.
    def boom(task, model):
        raise RuntimeError("modelo no encontrado")

    client = LocalNLPClient()
    monkeypatch.setattr(client, "_get_pipeline", boom)
    result = await client.classify("texto", "modelo-malo")

    assert not result.success
    assert "modelo-malo" in result.error


@pytest.mark.asyncio
async def test_a_local_model_failure_leaves_its_traceback(monkeypatch):
    """R10.2 (#292): el fallo se devuelve como valor, saneado (#89), así que no
    escapa de la herramienta y su traza no la registra nadie más. Hasta #292
    quedaban el tipo y el mensaje, que no dicen dónde falló."""

    def boom(task, model):
        raise RuntimeError("modelo no encontrado")

    client = LocalNLPClient()
    monkeypatch.setattr(client, "_get_pipeline", boom)
    with capture_logs() as logged:
        await client.classify("texto", "modelo-malo")

    failure = next(line for line in logged if line["event"] == "nlp.local.fallo")
    assert "Traceback (most recent call last)" in failure.get("traza", "")
    assert "RuntimeError: modelo no encontrado" in failure.get("traza", "")


def test_get_pipeline_caches(monkeypatch):
    # _get_pipeline crea el pipeline UNA vez por (task, model) y lo reutiliza.
    import sys
    import types

    fake_transformers = types.ModuleType("transformers")
    calls = []

    def fake_pipeline(task, model):
        calls.append((task, model))
        return object()  # un pipe falso cualquiera

    fake_transformers.pipeline = fake_pipeline
    monkeypatch.setitem(sys.modules, "transformers", fake_transformers)

    # Este test ya finge el módulo `transformers` entero, así que tiene que
    # fingir también que su dependencia está: desde 2026-09-08 `_get_pipeline`
    # comprueba torch antes de cargar, y en una instalación sin él —el CI— este
    # test no va de eso y no debe fallar por ello.
    monkeypatch.setattr(dependencies, "find_spec", lambda name, *args, **kw: object())

    client = LocalNLPClient()
    first = client._get_pipeline("text-classification", "modelo")
    second = client._get_pipeline("text-classification", "modelo")

    assert first is second  # mismo objeto
    assert len(calls) == 1  # solo se creo una vez


# ------ Factoria get_nlp_backend


def test_factory_returns_local(monkeypatch):
    monkeypatch.setattr(settings, "nlp_backend", "local")
    assert isinstance(get_nlp_backend(), LocalNLPClient)


def test_factory_returns_remote(monkeypatch):
    monkeypatch.setattr(settings, "nlp_backend", "remote")
    assert isinstance(get_nlp_backend(), HFClient)


# retry: timeout y 503 se reintentan
# RETRY_BACKOFF = 0 en la instancia solo `para tests`


@pytest.mark.asyncio
async def test_make_request_retries_on_503_then_succeeds():
    # 503 luego 200
    model = "facebook/bart-large-mnli"
    with respx.mock:
        route = respx.post(f"{MODELS_URL}{model}").mock(
            side_effect=[  # Si pasa lista son side_effects, recorre en orden
                Response(503, text="Model is currently loading"),
                Response(200, json=[{"label": "clickbait", "score": 0.9}]),
            ]
        )
        client = HFClient()
        client.RETRY_BACKOFF = 0
        result = await client.zero_shot("h", model, ["clickbait", "factual news"])

    assert result.success
    assert result.data == {"label": "clickbait", "score": 0.9}
    assert route.call_count == 2


@pytest.mark.asyncio
async def test_make_request_retries_on_timeout_then_succeeds():
    # Reintentos tambien para Timeouts
    model = "some/model"
    with respx.mock:
        route = respx.post(f"{MODELS_URL}{model}").mock(
            side_effect=[
                TimeoutException("boom"),
                Response(200, json=[[{"label": "OK", "score": 1.0}]]),
            ]
        )
        client = HFClient()
        client.RETRY_BACKOFF = 0
        result = await client.classify("t", model)

    assert result.success
    assert result.data == {"label": "OK", "score": 1.0}
    assert route.call_count == 2


@pytest.mark.asyncio
async def test_make_request_gives_up_after_max_retries():
    # 503 pero agota intentos.
    model = "some/model"
    with respx.mock:
        route = respx.post(f"{MODELS_URL}{model}").mock(
            return_value=Response(503, text="Model is currently loading")
        )
        client = HFClient()
        client.RETRY_BACKOFF = 0
        result = await client.classify("t", model)

    assert not result.success
    assert "503" in result.error
    assert route.call_count == client.MAX_RETRIES + 1


# Integration


# No poner valores concretos ahora, ya haremos tests de valores, solo revisar que el fomrado del resultado es correcto

# Los dos llaman a la Inference API de verdad, y desde el 7 oct 2026 necesitan
# crédito: Hugging Face lo retiró de las cuentas gratuitas, y la del proyecto
# recibe 402 (#236). Se saltan en vez de borrarse porque la vía remota se
# conserva: con crédito vuelven a medir lo mismo. El estado de hoy lo da
# `spikes/hf_credito.py`, que no cuenta como fallo de la suite.
NO_HF_CREDIT = pytest.mark.skip(
    reason=(
        "Hugging Face retiró el crédito gratuito el 7 oct 2026 "
        "(huggingface/hub-docs#2865): la cuenta del proyecto recibe 402 (#236)"
    )
)


@pytest.mark.integration
@NO_HF_CREDIT
@pytest.mark.asyncio
async def test_classify_real_contract():
    result = await HFClient().classify(
        "I love this", "cardiffnlp/twitter-roberta-base-sentiment-latest"
    )
    assert result.success
    assert "label" in result.data
    assert "score" in result.data


@pytest.mark.integration
@NO_HF_CREDIT
@pytest.mark.asyncio
async def test_zero_shot_real_contract():
    result = await HFClient().zero_shot(
        "You will not believe what happened next",
        "facebook/bart-large-mnli",
        ["clickbait", "factual news"],
    )
    assert result.success
    assert result.data["label"] in {"clickbait", "factual news"}


class FakeSim:
    def __init__(self, v):
        self.v = v

    def item(self):
        return self.v


class FakeModel:
    def __init__(self, sim):
        self._sim = sim

    def encode(self, texts):
        return [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]  # 2 x 1-D x 3 nums

    def similarity(self, a, b):
        return FakeSim(self._sim)


# Necesitamos falsificar el modelo transformer para no llamarlo de verdad en .encode y .similarity


# Como similarity devuelve tensors, tenemos que falsearlos (falseando .item)
@pytest.mark.asyncio
async def test_incoherence_detected_true(monkeypatch):
    detector = IncoherenceDetector()
    sim = 0.2

    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel(sim))
    result = await detector.detect("great movie", "bad movie")
    assert result.success
    assert result.data["incoherent"] is True
    assert result.data["similarity"] == 0.2
    assert result.data["headline"] == "great movie"
    assert result.data["content"] == "bad movie"


@pytest.mark.asyncio
async def test_incoherence_detected_false(monkeypatch):
    detector = IncoherenceDetector()
    sim = 0.7

    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel(sim))
    result = await detector.detect("great movie", "good movie")
    assert result.success
    assert result.data["incoherent"] is False
    assert result.data["similarity"] == 0.7
    assert result.data["headline"] == "great movie"
    assert result.data["content"] == "good movie"


@pytest.mark.asyncio
async def test_detector_error_returns_fail(monkeypatch):
    def boom():
        raise RuntimeError("modelo no encontrado")

    detector = IncoherenceDetector()
    monkeypatch.setattr(detector, "_get_model", boom)
    result = await detector.detect("error", "no movie")

    assert not result.success
    # Desde #89 el mensaje dice qué pasó y no arrastra el texto de la librería,
    # que puede traer rutas del contenedor: eso se queda en el log.
    assert (
        result.error
        == "La incoherencia falló por un motivo no previsto; el detalle técnico queda en el log del servidor."
    )
    assert "modelo no encontrado" not in result.error


@pytest.mark.asyncio
async def test_an_incoherence_failure_leaves_its_traceback(monkeypatch):
    """R10.2 (#292), como el del modelo local: fuera sale la frase pública, y al
    registro, la traza entera."""

    def boom():
        raise RuntimeError("modelo no encontrado")

    detector = IncoherenceDetector()
    monkeypatch.setattr(detector, "_get_model", boom)
    with capture_logs() as logged:
        await detector.detect("error", "no movie")

    failure = next(line for line in logged if line["event"] == "nlp.incoherencia.fallo")
    assert "Traceback (most recent call last)" in failure.get("traza", "")
    assert "RuntimeError: modelo no encontrado" in failure.get("traza", "")


# --Léxico


def test_lexical_detector_true():

    headline = "7 reasons to avoid ketchup"

    result = lexical.detect(headline)
    assert result.success
    assert result.data["is_clickbait"] is True
    assert result.data["score"] >= lexical.THRESHOLD

    cats = {m["category"] for m in result.data["matches"]}
    assert "leading_number" in cats
    assert "forward_reference" in cats


def test_lexical_detector_false():

    headline = "Spain wins the 2026 World Cup"

    result = lexical.detect(headline)
    assert result.success
    assert result.data["is_clickbait"] is False
    assert not (result.data["score"] >= lexical.THRESHOLD)


def test_lexical_detector_no_headline():

    headline1 = " "
    headline2 = ""

    result1 = lexical.detect(headline1)
    result2 = lexical.detect(headline2)
    assert not (result1.success) and (not result2.success)


def test_lexical_acronym_no_false_positive():

    # Test de Bug de acrónimos con puntos
    result = lexical.detect(
        "Chinese A.I. Models Close the Gap With Anthropic and OpenAI"
    )
    assert result.success
    cues = {m["cue"] for m in result.data["matches"]}
    assert "i" not in cues
    assert result.data["is_clickbait"] is False


@pytest.mark.parametrize(
    "headline",
    ["ÚLTIMA hora: el Gobierno aprueba el decreto", "ESPAÑA gana el Mundial"],
)
def test_accented_capitals_count_as_capitals(headline):
    # #231: con `[A-Z]` a secas, «ÚLTIMA» y «ESPAÑA» no contaban, porque la
    # letra con tilde corta la secuencia y no deja frontera de palabra. Lo
    # usan el léxico y los rasgos del lineal, que en español lo necesita.
    assert lexical.PATTERNS["all_caps"].search(headline)


# --Lineal Determinista!!! (Si cambia seed, cambia test)


def test_linear_detector_true():
    headline = "10 amazing things you won't believe"

    result = linear.predict(headline)
    assert result.success
    assert result.data["is_clickbait"] is True
    assert result.data["probability"] > 0.5

    # top_cues
    cues = {name for name, _ in result.data["top_cues"]}
    assert cues  # no vacío
    assert "you" in cues  # el cue de mayor peso actual


def test_linear_detector_false():
    headline = "Spain wins the 2026 World Cup"

    result = linear.predict(headline)
    assert result.success
    assert result.data["is_clickbait"] is False
    assert result.data["probability"] < 0.5


def test_linear_detector_no_headline():
    result1 = linear.predict(" ")
    result2 = linear.predict("")
    assert not result1.success and not result2.success


def test_importing_the_linear_signal_does_not_read_the_weights(monkeypatch):
    """Importar `linear` no abre ningún fichero: los pesos se leen en el primer
    uso (#108). Antes se leían a nivel de módulo, y cualquier import —aunque
    fuera para inspeccionar la señal— dependía de que el JSON estuviera."""

    def forbidden_open(*arguments, **options):
        raise AssertionError("importar la señal lineal ha abierto un fichero")

    monkeypatch.setattr(builtins, "open", forbidden_open)
    importlib.reload(linear)
    monkeypatch.undo()

    # Y la carga perezosa funciona: el primer uso lee los pesos.
    assert linear.predict("10 amazing things you won't believe").success


# --Model cards (R3.9, divulgación de modelos)


def test_model_cards_wellformed():
    required = {
        "signal",
        "language",
        "model_id",
        "revision",
        "name",
        "task",
        "type",
        "dimension",
        "limitations",
        "backend",
    }
    valid_types = {"interpretable", "hybrid", "opaque"}
    valid_dimensions = {"form", "deception", "tone"}
    assert isinstance(model_cards.MODEL_CARDS, list) and model_cards.MODEL_CARDS
    for card in model_cards.MODEL_CARDS:
        assert required <= card.keys()
        # Una ficha es de un idioma que se analiza, nunca de «otro» (#230).
        assert card["language"] in {ENGLISH, SPANISH}
        assert card["type"] in valid_types
        assert card["dimension"] in valid_dimensions
        assert isinstance(card["limitations"], list) and card["limitations"]


def test_operation_notes_are_kept_apart_from_the_limits():
    """#211: lo que una señal no sabe hacer es público (R3.9); cómo se instala o
    se sirve es de quien la opera. Las tres notas se movieron, no se borraron:
    siguen junto al modelo al que se refieren, para que si cambia se vea en el
    mismo sitio."""
    cards = model_cards.cards_in(ENGLISH)
    for card in model_cards.MODEL_CARDS:
        assert isinstance(card["operation"], list), card["signal"]
        assert set(card["operation"]).isdisjoint(card["limitations"]), card["signal"]

    dedicated = cards["detect_clickbait"]["operation"]
    assert any("hf-inference" in note for note in dedicated)
    assert any("torch" in note for note in dedicated)
    incoherence = cards["detect_clickbait_incoherence"]["operation"]
    assert any("sentence-transformers" in note for note in incoherence)
    # Ningún límite habla ya de cómo se instala.
    for card in model_cards.MODEL_CARDS:
        for limit in card["limitations"]:
            assert "requirements.txt" not in limit, card["signal"]


def test_the_effective_card_does_not_publish_operation_notes(monkeypatch):
    """`effective_card` es la única puerta entre lo declarado y lo publicado: por
    ella salen `describe_models`, el catálogo y el orquestador. Con el modelo de
    la ficha y con otro puesto por configuración."""
    assert "operation" not in effective_card("detect_clickbait", ENGLISH)
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})
    assert "operation" not in effective_card("detect_clickbait", ENGLISH)


def _without_operation_notes(card):
    """La ficha declarada, tal como se publica (#211)."""
    return {key: value for key, value in card.items() if key != "operation"}


def test_model_id_is_a_machine_id_or_None():
    # `model_id` es lo que se le pasa al backend, así que o es un identificador
    # de la Hub («org/modelo») o es None. Una etiqueta legible colada aquí
    # rompería la carga del modelo, no la divulgación.
    for card in model_cards.MODEL_CARDS:
        model_id = card["model_id"]
        if model_id is None:
            continue  # léxico y lineal: no hay nada que descargar
        assert isinstance(model_id, str) and model_id.strip()
        assert "/" in model_id, f"{card['signal']}: «{model_id}» no parece un id"
        assert model_id == model_id.strip()


def test_each_downloadable_model_pins_its_revision():
    """#234: la imagen hornea el commit de la ficha, no lo que haya en `main` el
    día del build, y `bake_models.py` se niega a hornear un modelo sin él.
    Entero: la caché nombra cada instantánea por el hash completo, y `refs/main`
    tiene que decir ése. Sin modelo descargable, `None`, como `model_id`."""
    for card in model_cards.MODEL_CARDS:
        revision = card["revision"]
        if card["model_id"] is None:
            assert revision is None, card["signal"]
            continue
        assert isinstance(revision, str), card["signal"]
        assert len(revision) == 40, card["signal"]
        assert set(revision) <= set("0123456789abcdef"), card["signal"]


def test_another_model_by_config_does_not_publish_the_revision(monkeypatch):
    """Un modelo puesto por configuración no se fija ni se hornea: publicar la
    revisión de la ficha sería atarle unos pesos que no son los suyos."""
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})

    assert effective_card("detect_clickbait", ENGLISH)["revision"] is None


def test_the_same_model_called_another_way_keeps_the_revision(monkeypatch):
    """Como zero-shot (#159) el modelo es otro experimento, pero los pesos son
    los mismos: las medidas no se publican, y la revisión sí."""
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait"]
    monkeypatch.setattr(
        settings,
        "nlp_models",
        {
            "detect_clickbait": ModelWithInvocation(
                id=declared["model_id"], task="zero-shot-classification"
            )
        },
    )

    card = effective_card("detect_clickbait", ENGLISH)

    assert "SIN EVALUAR" in card["limitations"][0]
    assert card["revision"] == declared["revision"]


@pytest.mark.asyncio
async def test_both_facades_use_the_card_id(monkeypatch):
    """El test que justifica #116: unificar los ids no impide que vuelvan a separarse.

    El id vivía cableado en la tool MCP, en el orquestador REST y en el detector
    de incoherencia, además de en la ficha. Cambiarlo en un sitio dejaba las dos
    fachadas respondiendo con modelos distintos al mismo titular **sin que nada
    fallara**: los dos caminos seguían devolviendo una etiqueta válida.

    Por eso no basta con comprobar que las constantes existen: hay que capturar
    con qué modelo se llama DE VERDAD por cada camino.

    Desde #119 se compara contra el id **resuelto** —`get_model_id`, que mira la
    configuración y cae en la ficha— y no contra la ficha a secas. Si se dejara
    comparando contra la ficha, este test se pondría rojo en cuanto alguien
    configurara otro modelo, que es precisamente el caso que ahora se soporta; y
    peor, dejaría de vigilar lo suyo: que las dos fachadas usen EL MISMO.
    """
    from backend.analysis import orchestrator
    from backend.core.models import ToolResult

    cards = model_cards.cards_in(ENGLISH)

    class _Spy:
        """Registra CADA llamada, no la última por método.

        La primera versión guardaba en un dict con clave `zero_shot`/`classify`.
        Cuando #115 pasó la señal de clickbait de `zero_shot` a `classify`, las
        dos señales que usan `classify` empezaron a pisarse: el test seguía en
        verde comprobando la mitad de lo que decía comprobar.
        """

        def __init__(self):
            self.calls = []

        async def zero_shot(self, text, model, labels):
            self.calls.append(model)
            return ToolResult.ok({"label": "clickbait", "score": 0.9})

        async def classify(self, text, model):
            self.calls.append(model)
            # `Clickbait` es lo que devuelve el modelo dedicado; `dedicated`
            # lo traduce. El doble tiene que hablar como el modelo real, no
            # como el contrato, o no se estaría probando la traducción.
            return ToolResult.ok({"label": "Clickbait", "score": 0.8})

    # --- fachada MCP ---
    mcp_spy = _Spy()
    monkeypatch.setattr(nlp_tool, "get_nlp_backend", lambda: mcp_spy)
    mcp = FastMCP("test")
    nlp_tool.register(mcp)
    await mcp.call_tool("detect_clickbait", {"headline": "Un titular"})
    await mcp.call_tool("analyze_sentiment", {"text": "Un texto"})

    # --- fachada REST ---
    rest_spy = _Spy()
    monkeypatch.setattr(orchestrator, "get_nlp_backend", lambda: rest_spy)
    await orchestrator._run_signals("Un titular", None, ENGLISH, None)

    expected = {
        get_model_id("detect_clickbait", ENGLISH),
        get_model_id("analyze_sentiment", ENGLISH),
    }
    assert set(mcp_spy.calls) == expected, "la tool MCP no usa el id de la ficha"
    assert len(mcp_spy.calls) == 2, "alguna señal no llamó al backend"
    assert set(rest_spy.calls) == expected, "el orquestador no usa el id de la ficha"

    # El tercero no pasa por el backend NLP: carga su modelo él mismo. Antes
    # decía "all-MiniLM-L6-v2" mientras la ficha decía la ruta completa — dos
    # cadenas distintas que resolvían al mismo sitio, así que la divergencia no
    # rompía nada y podía durar para siempre.
    #
    # Se comprueba sobre la INSTANCIA que reparte la factoría, no sobre la
    # constante de clase: desde #119 el id puede venir de la configuración, y la
    # constante sólo es el defecto.
    assert (
        get_incoherence_detector(ENGLISH).model_id
        == get_model_id("detect_clickbait_incoherence", ENGLISH)
        == cards["detect_clickbait_incoherence"]["model_id"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("absent", ["None", "null", "   "])
async def test_incoherence_without_body_refuses_instead_of_measuring(
    monkeypatch, absent
):
    """#197, por otra puerta: esta herramienta EXIGE el cuerpo, y con «None»
    medía la similitud del titular contra esa palabra, que da un «incoherente»
    inventado. Ahora se niega, y el error vuelve al modelo del agente para que
    lo corrija, sin llegar al detector."""
    calls = []

    class _Detector:
        async def detect(self, headline, content):
            calls.append(content)
            return ToolResult.ok(
                {
                    "similarity": 0.1,
                    "incoherent": True,
                    "threshold": 0.3,
                    "headline": headline,
                    "content": content,
                }
            )

    monkeypatch.setattr(
        nlp_tool, "get_incoherence_detector", lambda language: _Detector()
    )
    mcp = FastMCP("test")
    nlp_tool.register(mcp)

    # `capture_logs`: el decorador de la herramienta registra el fallo con su
    # traza, y con la configuración de structlog por defecto eso avisa.
    with capture_logs() as logged, pytest.raises(ToolError, match="cuerpo"):
        await mcp.call_tool(
            "detect_clickbait_incoherence",
            {"headline": "Miracle Cure Discovered", "content": absent},
        )
    assert calls == []
    # El rechazo queda registrado como cualquier fallo de una herramienta.
    assert any(line["event"] == "tool.invoke.failed" for line in logged)


def test_model_cards_serializable_and_cover_signals():
    # La tool describe_models hace json.dumps → debe serializar sin error.
    dumped = json.dumps(model_cards.MODEL_CARDS)
    for name in ["facebook/bart-large-mnli", "all-MiniLM-L6-v2"]:
        assert name in dumped


@pytest.mark.asyncio
async def test_model_cards_signals_match_registered_tools():
    # El campo ``signal`` es la clave con la que /analyze busca la ficha de cada resultado, así que tiene que ser el nombre EXACTO de la tool MCP.
    mcp = FastMCP("test")
    nlp_tool.register(mcp)
    registered = {tool.name for tool in await mcp.list_tools()}

    carded = {card["signal"] for card in model_cards.MODEL_CARDS}
    assert carded <= registered, f"fichas sin tool: {carded - registered}"


def test_each_signal_has_an_english_card_and_the_slot_does_not_change_with_language():
    """#230: una ficha por señal e idioma. Toda señal tiene la inglesa; una
    segunda en el mismo idioma pisaría a la primera en el índice sin fallar; y
    la dimensión y el tipo describen el hueco, no al modelo: el veredicto agrega
    por dimensión, y una señal no puede medir otra cosa según el idioma."""
    keys = [(card["signal"], card["language"]) for card in model_cards.MODEL_CARDS]
    assert len(keys) == len(set(keys)), "una señal con dos fichas en un idioma"

    english_cards = model_cards.cards_in(ENGLISH)
    for card in model_cards.MODEL_CARDS:
        english_card = english_cards.get(card["signal"])
        assert english_card is not None, f"{card['signal']} no tiene ficha en inglés"
        assert card["dimension"] == english_card["dimension"], card["signal"]
        assert card["type"] == english_card["type"], card["signal"]


def test_the_card_and_the_model_are_requested_by_language(monkeypatch):
    """Hoy tienen ficha en español el lineal (#231), la dedicada (#242) y el
    tono (#233); la incoherencia, no. Con una de prueba, cada idioma da la suya
    y el modelo inglés no se cuela en español."""
    signal = "detect_clickbait_incoherence"
    assert model_cards.declared_card(signal, SPANISH) is None
    with pytest.raises(ValueError, match="no tiene ficha en español"):
        model_cards.model_id_of(signal, SPANISH)

    english_card = model_cards.declared_card(signal, ENGLISH)
    assert english_card is not None
    spanish = {**english_card, "language": SPANISH, "model_id": "prueba/multilingue"}
    monkeypatch.setattr(model_cards, "MODEL_CARDS", [*model_cards.MODEL_CARDS, spanish])

    assert model_cards.model_id_of(signal, SPANISH) == "prueba/multilingue"
    assert model_cards.model_id_of(signal, ENGLISH) == english_card["model_id"]
    assert set(model_cards.cards_in(SPANISH)) == {
        "detect_clickbait",
        "detect_clickbait_linear",
        "analyze_sentiment",
        signal,
    }


# --Dependencias que la instalación de producción no trae


def _without_package(monkeypatch, absent: str):
    """Hace que `absent` parezca no instalado, sin desinstalar nada.

    Se sustituye `find_spec` y no el import, porque es exactamente lo que
    consulta `dependencies.reason_if_missing`: lo que se prueba es la rama que
    corre en una instalación de producción, donde el paquete no existe.
    """
    real = dependencies.find_spec

    def fake(name: str, *args, **kwargs):
        return None if name == absent else real(name, *args, **kwargs)

    monkeypatch.setattr(dependencies, "find_spec", fake)


def test_reason_is_none_if_the_package_is_present():
    assert dependencies.reason_if_missing("json") is None


def test_the_reason_says_it_is_not_a_fault_and_how_to_fix_it(monkeypatch):
    """Las dos mitades importan. Medido el 2026-09-08, el mensaje anterior era
    «Error inesperado … name 'torch' is not defined»: ni era inesperado —es el
    estado normal de `requirements.txt` a secas— ni decía qué hacer."""
    _without_package(monkeypatch, "torch")

    reason = dependencies.reason_if_missing("torch")

    assert reason is not None
    assert "No es una avería" in reason
    assert "download.pytorch.org/whl/cpu" in reason


def test_the_name_is_as_installed_not_as_imported(monkeypatch):
    """`sentence-transformers` con guion es lo que se teclea en el `pip install`
    y lo que aparece en los requirements; `sentence_transformers` sólo existe
    dentro de Python, y ponerlo ahí manda a copiar algo que no funciona."""
    _without_package(monkeypatch, "sentence_transformers")

    reason = dependencies.reason_if_missing("sentence_transformers")

    assert reason is not None
    assert "sentence-transformers" in reason
    assert "sentence_transformers" not in reason


@pytest.mark.asyncio
async def test_the_dedicated_signal_warns_about_torch_instead_of_blowing_up(
    monkeypatch,
):
    """Sin torch el fallo ocurría DENTRO de transformers y salía como
    `name 'torch' is not defined`, que parece un bug de este código."""
    _without_package(monkeypatch, "torch")

    result = await LocalNLPClient().classify("hola", "Stremie/roberta-base-clickbait")

    assert not result.success
    assert result.error is not None
    assert "torch" in result.error
    assert "is not defined" not in result.error
    assert "Error inesperado" not in result.error


@pytest.mark.asyncio
async def test_incoherence_warns_about_its_package(monkeypatch):
    """No tiene vía remota: sin el paquete no funciona con ningún backend, así
    que el aviso tiene que salir de la propia señal y no de la factoría."""
    _without_package(monkeypatch, "sentence_transformers")

    result = await IncoherenceDetector().detect("titular", "cuerpo")

    assert not result.success
    assert result.error is not None
    assert "sentence-transformers" in result.error
    assert "Error inesperado" not in result.error


@pytest.mark.asyncio
async def test_the_warning_does_not_hijack_whoever_replaces_the_loader(monkeypatch):
    """El guardián va DENTRO del cargador perezoso, no en la puerta de `classify`.

    Lo destapó el CI el 2026-09-08: allí torch no está instalado de verdad, así
    que con la comprobación en la puerta saltaba **antes** de que el test
    pudiera sustituir `_get_pipeline`, y tumbaba cinco pruebas que no van de
    esto. En local no se veía, porque el entorno de desarrollo sí tiene torch.

    Este test lo fija en los dos entornos: simula la ausencia **y** sustituye el
    cargador, y exige que gane la sustitución.
    """
    _without_package(monkeypatch, "torch")

    def fake_pipeline_fn(text, **options):
        return [{"label": "OK", "score": 1.0}]

    client = LocalNLPClient()
    monkeypatch.setattr(client, "_get_pipeline", lambda task, model: fake_pipeline_fn)

    result = await client.classify("hola", "modelo")

    assert result.success
    assert result.data == {"label": "OK", "score": 1.0}


# --Modelos que no se pueden descargar (#162)


def _not_downloadable() -> OSError:
    """El error tal como lo lanzan las dos librerías sin red y sin el modelo en
    caché, medido el 2026-09-17: un `OSError` con la causa encadenada."""
    error = OSError("We couldn't connect to 'https://huggingface.co' to load the files")
    error.__cause__ = LocalEntryNotFoundError("no está en la caché")
    return error


def _download_disabled(monkeypatch, disabled: bool = True):
    """Se sustituye la función y no `HF_HUB_OFFLINE`: `huggingface_hub` lee la
    variable UNA vez, al importarse, así que cambiarla aquí no haría nada."""
    monkeypatch.setattr(dependencies, "is_offline_mode", lambda: disabled)


def _fake_package(monkeypatch, name: str, **content):
    """Sustituye un paquete pesado entero y hace que `find_spec` lo dé por
    instalado, como `test_get_pipeline_caches`: así corre igual en el CI, que
    no tiene torch."""
    module = types.ModuleType(name)
    for attribute, value in content.items():
        setattr(module, attribute, value)
    monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(
        dependencies, "find_spec", lambda package, *args, **kw: object()
    )


def _cannot_download(*args, **kwargs):
    raise _not_downloadable()


def test_the_model_reason_says_it_is_not_a_fault_and_how_to_allow_it(monkeypatch):
    """Medido el 2026-09-17, lo que decía antes era «Error inesperado usando el
    modelo …: We couldn't connect to 'https://huggingface.co'», de algo que es
    el estado normal de la imagen con un modelo puesto por `NLP_MODELS`."""
    _download_disabled(monkeypatch)

    reason = dependencies.reason_if_model_missing("otra/cosa", _not_downloadable())

    assert reason is not None
    assert "otra/cosa" in reason
    assert "No es una avería" in reason
    assert "HF_HUB_OFFLINE=0" in reason


def test_with_download_enabled_the_flag_is_not_blamed(monkeypatch):
    """La misma causa aparece si se cae la red sin la bandera puesta, y entonces
    decir que la descarga está desactivada sería falso."""
    _download_disabled(monkeypatch, disabled=False)

    assert (
        dependencies.reason_if_model_missing("otra/cosa", _not_downloadable()) is None
    )


def test_if_a_declared_model_is_missing_it_is_still_a_fault(monkeypatch):
    """Los declarados se hornean en la imagen: si uno falta, está mal construida,
    y eso sí debe seguir diciéndose como fallo."""
    _download_disabled(monkeypatch)
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait"]["model_id"]
    assert declared is not None

    assert dependencies.reason_if_model_missing(declared, _not_downloadable()) is None


def test_another_oserror_is_not_confused_with_this_one(monkeypatch):
    """Medido: un horneado a medias da en la incoherencia un `OSError` SIN esa
    causa. Capturar cualquier `OSError` le habría dado este mensaje."""
    _download_disabled(monkeypatch)
    partial = OSError("does not appear to have a file named pytorch_model.bin")

    assert dependencies.reason_if_model_missing("otra/cosa", partial) is None


@pytest.mark.asyncio
async def test_the_dedicated_signal_explains_the_undownloaded_model(monkeypatch):
    _download_disabled(monkeypatch)
    _fake_package(monkeypatch, "transformers", pipeline=_cannot_download)

    result = await LocalNLPClient().classify("hola", "otra/cosa")

    assert not result.success
    assert result.error is not None
    assert "HF_HUB_OFFLINE=0" in result.error
    assert "Error inesperado" not in result.error


@pytest.mark.asyncio
async def test_incoherence_explains_the_undownloaded_model(monkeypatch):
    _download_disabled(monkeypatch)
    _fake_package(
        monkeypatch, "sentence_transformers", SentenceTransformer=_cannot_download
    )

    result = await IncoherenceDetector(model="otra/cosa").detect("titular", "cuerpo")

    assert not result.success
    assert result.error is not None
    assert "HF_HUB_OFFLINE=0" in result.error
    assert "Error inesperado" not in result.error


# --La carga, una sola vez aunque se pida a la vez (#267)


def _at_once(function, times: int = 2) -> list:
    """Llama a `function` desde `times` hilos que salen juntos, y devuelve lo que
    devolvió cada uno."""
    output = threading.Barrier(times)
    results = [None] * times

    def call(position: int) -> None:
        output.wait()
        results[position] = function()

    threads = [
        threading.Thread(target=call, args=(position,)) for position in range(times)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    return results


def _slow_load(built: list):
    """Un constructor de modelo falso que tarda: es el hueco en el que, sin
    candado, el segundo hilo no encuentra el modelo y lo carga otra vez."""

    def build(*args, **kwargs):
        built.append(args)
        time.sleep(0.2)
        return object()

    return build


def test_two_simultaneous_calls_load_the_pipeline_only_once(monkeypatch):
    """Desde #267 el servidor MCP precalienta en un hilo mientras ya atiende:
    una llamada que llegue a mitad tiene que esperar a esa carga, no repetirla.
    Y sin precalentar, dos primeras peticiones a la vez a la API cargaban
    también el mismo modelo dos veces."""
    built = []
    _fake_package(monkeypatch, "transformers", pipeline=_slow_load(built))
    client = LocalNLPClient()

    first, second = _at_once(
        lambda: client._get_pipeline("text-classification", "modelo")
    )

    assert len(built) == 1
    assert first is second


def test_two_simultaneous_calls_load_the_incoherence_model_only_once(
    monkeypatch,
):
    built = []
    _fake_package(
        monkeypatch,
        "sentence_transformers",
        SentenceTransformer=_slow_load(built),
    )
    detector = IncoherenceDetector(model="modelo")

    first, second = _at_once(detector._get_model)

    assert len(built) == 1
    assert first is second


# --Modelos configurables (R3.9)


def test_without_config_the_model_is_the_card_one():
    expected = model_cards.cards_in(ENGLISH)["detect_clickbait"]["model_id"]
    assert get_model_id("detect_clickbait", ENGLISH) == expected


def test_config_overrides_the_card(monkeypatch):
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})

    assert get_model_id("detect_clickbait", ENGLISH) == "otra/cosa"
    # Sólo la señal configurada: las demás siguen con su ficha.
    expected = model_cards.cards_in(ENGLISH)["analyze_sentiment"]["model_id"]
    assert get_model_id("analyze_sentiment", ENGLISH) == expected


def test_the_id_is_resolved_on_each_call_not_at_import(monkeypatch):
    """La regresión de #87, en su versión de modelo.

    Antes esto vivía en constantes de módulo —`MODEL` en `dedicated.py`,
    `_SENTIMENT_MODEL` en el orquestador—, así que el valor quedaba fijado en el
    primer import y ninguna configuración posterior lo movía.
    """
    before = get_model_id("analyze_sentiment", ENGLISH)
    monkeypatch.setattr(settings, "nlp_models", {"analyze_sentiment": "otro/tono"})

    assert get_model_id("analyze_sentiment", ENGLISH) == "otro/tono" != before


def test_the_backend_respects_a_config_change(monkeypatch):
    """La regresión de #87 tal cual: `_api = get_nlp_backend()` a nivel de módulo
    ataba el cliente al backend que dijera `settings` al importar, y cambiarlo
    después no tenía efecto."""
    monkeypatch.setattr(settings, "nlp_backend", "local")
    assert isinstance(get_nlp_backend(), LocalNLPClient)

    monkeypatch.setattr(settings, "nlp_backend", "remote")
    assert isinstance(get_nlp_backend(), HFClient)


def test_the_backend_is_reused_within_the_same_config(monkeypatch):
    """Reutilizar la instancia es correcto y hay que conservarlo: `LocalNLPClient`
    cachea los pipelines por instancia, así que una nueva por petición recargaría
    el modelo cada vez. Lo que estaba mal era CUÁNDO se creaba."""
    monkeypatch.setattr(settings, "nlp_backend", "local")

    assert get_nlp_backend() is get_nlp_backend()


def test_the_unconfigured_card_does_not_change():
    # Salvo las notas de operación, que no se publican nunca (#211).
    assert effective_card("detect_clickbait", ENGLISH) == _without_operation_notes(
        model_cards.cards_in(ENGLISH)["detect_clickbait"]
    )


def test_the_effective_card_publishes_the_model_that_runs(monkeypatch):
    """Si no, se reabre el fallo que cerró #116: dos cadenas para el mismo
    modelo, una divulgada y otra ejecutada, divergiendo sin que nada falle."""
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})

    card = effective_card("detect_clickbait", ENGLISH)

    assert card["model_id"] == "otra/cosa" == get_model_id("detect_clickbait", ENGLISH)


def test_when_configuring_another_model_the_measurements_stop_being_published(
    monkeypatch,
):
    """Las limitaciones de la ficha se midieron sobre el modelo declarado, issue
    a issue (#109, #115, #121). Heredarlas sería divulgar como propias unas
    medidas ajenas — y su ausencia es información: dice que esto es un
    experimento, no una señal caracterizada."""
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait"]
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})

    card = effective_card("detect_clickbait", ENGLISH)

    assert len(card["limitations"]) == 1
    assert "SIN EVALUAR" in card["limitations"][0]
    # Ninguna medida del modelo anterior sobrevive.
    for measurement in declared["limitations"]:
        assert measurement not in card["limitations"]
    # Y lo que describe a la SEÑAL y no al modelo sí: el hueco no cambia.
    assert card["dimension"] == declared["dimension"]
    assert card["type"] == declared["type"]


def test_configuring_the_same_id_as_the_card_does_not_erase_the_measurements(
    monkeypatch,
):
    """Poner explícitamente el modelo que ya estaba no es sustituirlo, así que
    las medidas siguen siendo suyas."""
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait"]
    monkeypatch.setattr(
        settings, "nlp_models", {"detect_clickbait": declared["model_id"]}
    )

    assert effective_card("detect_clickbait", ENGLISH) == _without_operation_notes(
        declared
    )


# --Umbrales configurables (#93)

# Una sola pista: la interrogación final. Con el umbral por defecto (1) es
# clickbait; con el conservador (2), no.
ONE_CUE = "Spain wins the World Cup?"
SEVERAL_CUES = "10 amazing things you won't believe"

_KEYS = {"guardian_api_key": "x", "nyt_api_key": "x", "hf_token": "x"}


def test_the_lexical_threshold_decides_and_travels_with_the_result():
    """Y viaja como el de la incoherencia (#133): la tarjeta lo lee en vez de
    copiar la regla, que con un umbral configurable dejaría de ser cierta."""
    by_default = lexical.detect(ONE_CUE).unwrap()
    assert by_default["score"] == 1
    assert by_default["is_clickbait"] is True
    assert by_default["threshold"] == lexical.THRESHOLD == 1

    conservative = lexical.detect(ONE_CUE, threshold=2).unwrap()
    assert conservative["is_clickbait"] is False
    assert conservative["threshold"] == 2
    # El umbral decide el veredicto, no lo que se encuentra.
    assert conservative["matches"] == by_default["matches"]


@pytest.mark.asyncio
async def test_the_incoherence_threshold_reaches_the_detector(monkeypatch):
    by_default = IncoherenceDetector()
    strict = IncoherenceDetector(threshold=0.5)
    for detector in (by_default, strict):
        monkeypatch.setattr(detector, "_get_model", lambda: FakeModel(0.4))

    assert (await by_default.detect("a", "b")).unwrap()["incoherent"] is False
    result = (await strict.detect("a", "b")).unwrap()
    assert result["incoherent"] is True
    assert result["threshold"] == 0.5


def test_the_linear_cap_trims_the_explanation_not_the_decision():
    complete = linear.predict(SEVERAL_CUES).unwrap()
    trimmed = linear.predict(SEVERAL_CUES, top_cues=1).unwrap()

    assert len(complete["top_cues"]) > 1
    assert trimmed["top_cues"] == complete["top_cues"][:1]
    # La probabilidad suma TODAS las pistas, se enseñen o no.
    assert trimmed["probability"] == complete["probability"]


def test_without_config_each_threshold_is_its_detector_one():
    """El defecto vive en un solo sitio, el detector, que es donde está escrito
    por qué vale lo que vale (E4-03, #92)."""
    assert get_threshold("detect_clickbait_lexical", ENGLISH) == lexical.THRESHOLD
    assert (
        get_threshold("detect_clickbait_incoherence", ENGLISH)
        == IncoherenceDetector.THRESHOLD
    )
    assert get_top_cues() == linear.TOP_CUES
    assert get_incoherence_detector(ENGLISH).threshold == IncoherenceDetector.THRESHOLD


def test_the_threshold_is_resolved_on_each_call_not_at_import(monkeypatch):
    """La regresión de #87, con los umbrales: una constante de módulo sería un
    ajuste que no hace nada, y no falla."""
    monkeypatch.setattr(
        settings, "nlp_thresholds", {"detect_clickbait_incoherence": 0.5}
    )
    monkeypatch.setattr(settings, "nlp_linear_top_cues", 3)

    assert get_threshold("detect_clickbait_incoherence", ENGLISH) == 0.5
    assert get_top_cues() == 3
    # La otra señal, con el suyo.
    assert get_threshold("detect_clickbait_lexical", ENGLISH) == lexical.THRESHOLD

    detector = get_incoherence_detector(ENGLISH)
    assert detector.threshold == 0.5
    # Sólo cambia el corte: el modelo es el mismo, y el detector se reutiliza
    # mientras la configuración no cambie (#119).
    assert detector.model_id == get_model_id("detect_clickbait_incoherence", ENGLISH)
    assert get_incoherence_detector(ENGLISH) is detector


@pytest.mark.asyncio
async def test_the_analysis_decides_with_the_configured_threshold(monkeypatch):
    """Lo que pedía #93: cambiar la configuración DESPUÉS de importar cambia el
    veredicto. La fachada MCP, en `test_tool_contract.py`."""
    from backend.analysis import orchestrator

    monkeypatch.setattr(settings, "nlp_thresholds", {"detect_clickbait_lexical": 2})
    monkeypatch.setattr(settings, "nlp_linear_top_cues", 1)
    signals = {signal.name: signal for signal in orchestrator._SIGNALS}

    lexical_stub = await orchestrator._run_one(
        signals["detect_clickbait_lexical"], ONE_CUE, None, ENGLISH
    )
    assert lexical_stub.is_clickbait is False
    assert lexical_stub.data is not None and lexical_stub.data["threshold"] == 2

    linear_stub = await orchestrator._run_one(
        signals["detect_clickbait_linear"], SEVERAL_CUES, None, ENGLISH
    )
    assert linear_stub.data is not None and len(linear_stub.data["top_cues"]) == 1


def test_with_another_threshold_the_card_warns_without_removing_the_measurements(
    monkeypatch,
):
    """Al revés que con otro modelo (#119), las medidas se quedan: el modelo es
    el mismo, y límites como «sólo inglés» siguen siendo ciertos. Lo que deja
    de valer son las cifras, medidas con el umbral por defecto, y eso se avisa."""
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait_lexical"]
    monkeypatch.setattr(settings, "nlp_thresholds", {"detect_clickbait_lexical": 2})

    notice, *metrics = effective_card("detect_clickbait_lexical", ENGLISH)[
        "limitations"
    ]

    assert "UMBRAL PUESTO POR CONFIGURACIÓN" in notice
    assert "2 en lugar de 1" in notice
    assert metrics == declared["limitations"]


def test_the_default_threshold_set_by_hand_does_not_warn(monkeypatch):
    """Poner el umbral que ya estaba no es cambiarlo, como con el modelo."""
    declared = model_cards.cards_in(ENGLISH)["detect_clickbait_incoherence"]
    monkeypatch.setattr(
        settings,
        "nlp_thresholds",
        {"detect_clickbait_incoherence": IncoherenceDetector.THRESHOLD},
    )

    assert effective_card(
        "detect_clickbait_incoherence", ENGLISH
    ) == _without_operation_notes(declared)


def test_thresholds_are_read_from_the_environment_as_json(monkeypatch):
    """Es como se dan en despliegue, igual que `NLP_MODELS`."""
    monkeypatch.setenv("NLP_THRESHOLDS", '{"detect_clickbait_lexical": 2}')
    monkeypatch.setenv("NLP_LINEAR_TOP_CUES", "5")

    configuration = Settings(**_KEYS)

    assert configuration.nlp_thresholds == {"detect_clickbait_lexical": 2}
    assert configuration.nlp_linear_top_cues == 5


@pytest.mark.parametrize(
    "signal",
    [
        "detect_clickbait_lexica",  # mal escrita
        "detect_clickbait_linear",  # su 0,5 no se configura: se decide en #78
    ],
)
def test_a_threshold_for_a_signal_that_has_none_does_not_start(signal):
    """Con una clave libre, un umbral mal escrito sería un ajuste que no hace
    nada sin fallar. Así falla al arrancar, como `llm_prompt`."""
    with pytest.raises(ValidationError):
        Settings(nlp_thresholds={signal: 2}, **_KEYS)


@pytest.mark.parametrize("threshold", [0, 1.5])
def test_the_lexical_threshold_counts_whole_cues(threshold):
    """Es un número de pistas: con 0 todo sería clickbait, y con 1,5 la tarjeta
    diría «al menos 1,5 pistas» cuando la regla es «al menos 2»."""
    with pytest.raises(ValidationError):
        Settings(nlp_thresholds={"detect_clickbait_lexical": threshold}, **_KEYS)


def test_the_linear_cap_does_not_go_below_one_cue():
    with pytest.raises(ValidationError):
        Settings(nlp_linear_top_cues=0, **_KEYS)


# --El idioma: una señal suelta no analiza lo que no está en inglés (#229)

SPANISH_HEADLINE = "No vas a creer lo que hizo este perro cuando su dueño volvió a casa"
ENGLISH_HEADLINE = "You Won't Believe What This Dog Did When His Owner Came Home"
STANDALONE_SIGNALS = [
    "detect_clickbait",
    "analyze_sentiment",
    "detect_clickbait_incoherence",
    "detect_clickbait_lexical",
    "detect_clickbait_linear",
]
# Las que analizan el español por su ficha: el lineal, bilingüe desde #231, la
# dedicada, con su modelo en español desde #242, y el tono, desde #233.
ANALYZE_SPANISH = {"detect_clickbait_linear", "detect_clickbait", "analyze_sentiment"}
WITHOUT_SPANISH = [
    signal for signal in STANDALONE_SIGNALS if signal not in ANALYZE_SPANISH
]


def _arguments(signal: str, headline: str) -> dict[str, str]:
    """Lo que recibe cada señal: la de tono llama `text` a su texto, y la de
    incoherencia necesita además un cuerpo."""
    if signal == "analyze_sentiment":
        return {"text": headline}
    if signal == "detect_clickbait_incoherence":
        return {"headline": headline, "content": "The dog was waiting at the door."}
    return {"headline": headline}


@pytest.fixture
def detectors(monkeypatch):
    """Sustituye lo que ejecuta cada señal por un doble que apunta a cuál llegó
    la llamada y devuelve un resultado con la forma del real. La fixture
    devuelve esa lista de llamadas."""
    calls = []

    async def dedicated(backend, headline, model_id, task, labels):
        calls.append("detect_clickbait")
        return ToolResult.ok({"label": "clickbait", "score": 0.9})

    class _Backend:
        async def classify(self, text, model):
            calls.append("analyze_sentiment")
            return ToolResult.ok({"label": "neutral", "score": 0.6})

    class _Incoherence:
        async def detect(self, headline, content):
            calls.append("detect_clickbait_incoherence")
            return ToolResult.ok(
                {
                    "similarity": 0.8,
                    "incoherent": False,
                    "threshold": 0.3,
                    "headline": headline,
                    "content": content,
                }
            )

    def lexical_stub(headline, threshold):
        calls.append("detect_clickbait_lexical")
        return ToolResult.ok(
            {
                "score": 0,
                "is_clickbait": False,
                "threshold": threshold,
                "matches": [],
                "headline": headline,
            }
        )

    def linear_stub(headline, top_cues):
        calls.append("detect_clickbait_linear")
        return ToolResult.ok(
            {
                "is_clickbait": False,
                "probability": 0.2,
                "threshold": 0.35,
                "top_cues": [],
                "headline": headline,
            }
        )

    monkeypatch.setattr(nlp_tool.dedicated, "detect", dedicated)
    monkeypatch.setattr(nlp_tool, "get_nlp_backend", lambda: _Backend())
    monkeypatch.setattr(
        nlp_tool, "get_incoherence_detector", lambda language: _Incoherence()
    )
    monkeypatch.setattr(lexical, "detect", lexical_stub)
    monkeypatch.setattr(linear, "predict", linear_stub)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", WITHOUT_SPANISH)
async def test_a_standalone_signal_does_not_analyze_a_spanish_headline(
    detectors, signal
):
    """La puerta de `_run_signals`, por la otra fachada: el agente y Sistema
    llaman a cada señal suelta, y hasta #229 un titular en español recibía un
    veredicto sin aviso. Ahora se niega con la misma frase que la tarjeta del
    análisis —desde #230, la de esa señal—, y el detector no llega a
    ejecutarse."""
    mcp = FastMCP("test")
    nlp_tool.register(mcp)

    # `capture_logs`: el rechazo se registra como cualquier fallo de una
    # herramienta, con su traza.
    with capture_logs(), pytest.raises(ToolError) as rejection:
        await mcp.call_tool(signal, _arguments(signal, SPANISH_HEADLINE))

    reason = reason_if_not_analyzed(signal, SPANISH)
    assert reason and reason in str(rejection.value)
    assert detectors == []


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", STANDALONE_SIGNALS)
async def test_an_english_headline_still_reaches_the_detector(detectors, signal):
    """La otra mitad: la puerta no corta lo que sí se analiza. Sin este test, una
    puerta que lo rechazara todo pasaría el de arriba."""
    mcp = FastMCP("test")
    nlp_tool.register(mcp)

    await mcp.call_tool(signal, _arguments(signal, ENGLISH_HEADLINE))

    assert detectors == [signal]


@pytest.mark.asyncio
async def test_linear_analyzes_a_spanish_headline(detectors):
    """#231: el lineal es bilingüe, así que su puerta deja pasar el español, y
    lo que devuelve dice en qué idioma leyó el titular."""
    mcp = FastMCP("test")
    nlp_tool.register(mcp)

    _, output = await mcp.call_tool(
        "detect_clickbait_linear",
        _arguments("detect_clickbait_linear", SPANISH_HEADLINE),
    )

    assert detectors == ["detect_clickbait_linear"]
    assert output["language"] == SPANISH


@pytest.mark.asyncio
async def test_in_spanish_and_without_body_the_reason_is_the_language(detectors):
    """El idioma antes que el cuerpo, como en `analyze()`: pedir el cuerpo de un
    titular que tampoco se analizaría con él sería una pista falsa."""
    mcp = FastMCP("test")
    nlp_tool.register(mcp)

    with capture_logs(), pytest.raises(ToolError) as rejection:
        await mcp.call_tool(
            "detect_clickbait_incoherence",
            {"headline": SPANISH_HEADLINE, "content": "None"},
        )

    reason = reason_if_not_analyzed("detect_clickbait_incoherence", SPANISH)
    assert reason and reason in str(rejection.value)
    assert "cuerpo" not in str(rejection.value)
    assert detectors == []


@pytest.mark.asyncio
async def test_incoherence_does_not_compare_a_spanish_body(detectors):
    """El titular pasa la puerta, pero el modelo que compara es inglés: con el
    cuerpo en español la similitud se hunde aunque diga lo mismo."""
    mcp = FastMCP("test")
    nlp_tool.register(mcp)

    with capture_logs(), pytest.raises(ToolError) as rejection:
        await mcp.call_tool(
            "detect_clickbait_incoherence",
            {
                "headline": ENGLISH_HEADLINE,
                "content": "El perro esperaba en la puerta de casa.",
            },
        )

    reason = reason_if_body_not_compared(SPANISH)
    assert reason and reason in str(rejection.value)
    assert detectors == []


# Las frases viven en la factoría: el análisis completo y las herramientas
# sueltas dicen exactamente lo mismo (#116). Desde #230, la del titular es de
# cada señal.

OUTSIDE_ENGLISH = [(SPANISH, "español"), (UNDETERMINED, "otro idioma")]


@pytest.mark.parametrize("signal", STANDALONE_SIGNALS)
def test_in_english_no_signal_has_a_reason(signal):
    assert reason_if_not_analyzed(signal, ENGLISH) is None


def test_in_english_the_body_is_compared():
    assert reason_if_body_not_compared(ENGLISH) is None


@pytest.mark.parametrize(
    ("signal", "language", "name"),
    [
        (signal, language, name)
        for signal in STANDALONE_SIGNALS
        for language, name in OUTSIDE_ENGLISH
        # Las que analizan el español por su ficha: ese par no tiene motivo.
        if not (signal in ANALYZE_SPANISH and language == SPANISH)
    ],
)
def test_outside_english_the_reason_says_which_language(signal, language, name):
    reason = reason_if_not_analyzed(signal, language)

    assert reason is not None
    assert reason.startswith(f"El titular parece estar en {name}:")


@pytest.mark.parametrize(("language", "name"), OUTSIDE_ENGLISH)
def test_the_body_reason_says_which_language(language, name):
    reason = reason_if_body_not_compared(language)

    assert reason is not None
    assert reason.startswith(f"El cuerpo parece estar en {name}:")


# --La factoría, por idioma (#230)


def test_spanish_is_enabled_by_config_only_for_the_models(monkeypatch):
    """Con un modelo en español puesto por configuración, la señal analiza
    español como experimento. Al léxico y al lineal no: no tienen un modelo que
    cambiar. El léxico no analiza español por decisión, con su propio motivo, y
    el lineal lo analiza por su ficha (bilingüe, #231), no por configuración."""
    assert all(languages_of(signal) == [ENGLISH] for signal in WITHOUT_SPANISH)

    monkeypatch.setattr(
        settings,
        "nlp_models_es",
        dict.fromkeys(STANDALONE_SIGNALS, "prueba/multilingue"),
    )

    assert languages_of("detect_clickbait") == [ENGLISH, SPANISH]
    assert languages_of("analyze_sentiment") == [ENGLISH, SPANISH]
    assert languages_of("detect_clickbait_incoherence") == [ENGLISH, SPANISH]
    assert languages_of("detect_clickbait_lexical") == [ENGLISH]
    assert languages_of("detect_clickbait_linear") == [ENGLISH, SPANISH]
    assert "léxico" in (
        reason_if_not_analyzed("detect_clickbait_lexical", SPANISH) or ""
    )
    assert reason_if_not_analyzed("detect_clickbait_linear", SPANISH) is None


def test_a_spanish_model_without_card_is_published_as_an_experiment(monkeypatch):
    """Con el hueco de su ficha inglesa y sin medidas: las de la inglesa son de
    otro modelo y de otro idioma. La inglesa no cambia."""
    signal = "detect_clickbait_incoherence"
    monkeypatch.setattr(settings, "nlp_models_es", {signal: "prueba/multilingue"})
    english_card = model_cards.declared_card(signal, ENGLISH)
    assert english_card is not None

    card = effective_card(signal, SPANISH)

    assert card["language"] == SPANISH
    assert card["model_id"] == "prueba/multilingue"
    assert get_model_id(signal, SPANISH) == "prueba/multilingue"
    assert card["limitations"][0].startswith("SIN EVALUAR EN ESTE PROYECTO")
    assert "español" in card["limitations"][0]
    assert (card["dimension"], card["type"]) == (
        english_card["dimension"],
        english_card["type"],
    )
    assert effective_card(signal, ENGLISH) == _without_operation_notes(english_card)


def test_in_a_language_it_does_not_analyze_there_is_no_card_or_model():
    """Un error de quien llama, no un inglés silencioso: la puerta va antes."""
    with pytest.raises(ValueError, match="no analiza titulares en español"):
        effective_card("detect_clickbait_incoherence", SPANISH)
    with pytest.raises(ValueError, match="no tiene ficha en español"):
        get_model_id("detect_clickbait_incoherence", SPANISH)


def test_dedicated_analyzes_spanish_with_its_model(monkeypatch):
    """#242: BETO afinado con TA1C y publicado a nombre del autor, por su ficha
    y sin configurar nada. La ficha publicada lleva sus medidas, no «sin
    evaluar», y el inglés sigue con el suyo."""
    monkeypatch.setattr(settings, "nlp_models_es", {})

    assert languages_of("detect_clickbait") == [ENGLISH, SPANISH]
    assert reason_if_not_analyzed("detect_clickbait", SPANISH) is None
    assert get_model_id("detect_clickbait", SPANISH) == "ggcastle/beto-clickbait-es"
    assert get_model_id("detect_clickbait", ENGLISH) == model_cards.model_id_of(
        "detect_clickbait", ENGLISH
    )
    card = effective_card("detect_clickbait", SPANISH)
    assert card["model_id"] == "ggcastle/beto-clickbait-es"
    assert not any("SIN EVALUAR" in limit for limit in card["limitations"])


def test_tone_analyzes_spanish_with_its_model(monkeypatch):
    """#233: un modelo multilingüe con licencia Apache-2.0, por su ficha y sin
    configurar nada. No se ha evaluado aquí, y su ficha lo dice, pero no es un
    experimento: es el declarado."""
    monkeypatch.setattr(settings, "nlp_models_es", {})

    assert languages_of("analyze_sentiment") == [ENGLISH, SPANISH]
    assert reason_if_not_analyzed("analyze_sentiment", SPANISH) is None
    assert (
        get_model_id("analyze_sentiment", SPANISH)
        == "lxyuan/distilbert-base-multilingual-cased-sentiments-student"
    )
    card = effective_card("analyze_sentiment", SPANISH)
    assert not any(
        "SIN EVALUAR EN ESTE PROYECTO" in limit for limit in card["limitations"]
    )


def test_incoherence_in_spanish_gives_its_measured_reason_and_can_be_configured(
    monkeypatch,
):
    """#233 midió un modelo multilingüe en TA1C y no separa: el motivo lo dice,
    en vez del «aún no lo analiza» genérico. Pero no es una decisión, como la
    del léxico: con un modelo puesto por configuración, se analiza como
    experimento (#230)."""
    monkeypatch.setattr(settings, "nlp_models_es", {})

    reason = reason_if_not_analyzed("detect_clickbait_incoherence", SPANISH)
    assert reason is not None
    assert "TA1C" in reason
    assert "aún no lo analiza" not in reason
    assert languages_of("detect_clickbait_incoherence") == [ENGLISH]

    monkeypatch.setattr(
        settings,
        "nlp_models_es",
        {"detect_clickbait_incoherence": "prueba/multilingue"},
    )

    assert languages_of("detect_clickbait_incoherence") == [ENGLISH, SPANISH]
    assert reason_if_not_analyzed("detect_clickbait_incoherence", SPANISH) is None


def test_the_spanish_threshold_is_its_own_or_the_detector_one(monkeypatch):
    assert (
        get_threshold("detect_clickbait_incoherence", SPANISH)
        == IncoherenceDetector.THRESHOLD
    )

    monkeypatch.setattr(
        settings, "nlp_thresholds_es", {"detect_clickbait_incoherence": 0.25}
    )

    assert get_threshold("detect_clickbait_incoherence", SPANISH) == 0.25
    assert (
        get_threshold("detect_clickbait_incoherence", ENGLISH)
        == IncoherenceDetector.THRESHOLD
    )


def test_one_detector_per_language_without_evicting_each_other(monkeypatch):
    """La caché de la incoherencia subió a 4 en #230: con dos idiomas, cada uno
    tiene el suyo, y pedirlos otra vez no crea ni carga otro."""
    monkeypatch.setattr(
        settings,
        "nlp_models_es",
        {"detect_clickbait_incoherence": "prueba/multilingue"},
    )

    english = get_incoherence_detector(ENGLISH)
    spanish = get_incoherence_detector(SPANISH)

    assert english is not spanish
    assert spanish.model_id == "prueba/multilingue"
    assert get_incoherence_detector(ENGLISH) is english
    assert get_incoherence_detector(SPANISH) is spanish


def test_the_body_is_compared_in_the_incoherence_languages(monkeypatch):
    monkeypatch.setattr(
        settings,
        "nlp_models_es",
        {"detect_clickbait_incoherence": "prueba/multilingue"},
    )

    assert reason_if_body_not_compared(SPANISH) is None
    reason = reason_if_body_not_compared(UNDETERMINED)
    assert reason is not None and reason.endswith("en inglés y español.")
