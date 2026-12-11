"""Tests de la orquestación de /analyze.

Ninguno toca la red ni carga modelos: se sustituyen las cuatro fuentes reales
(el backend NLP, el detector de incoherencia, `lexical.detect` y
`linear.predict`) por dobles controlables.

**Se parchean las funciones de la FACTORÍA**, no unas globales del orquestador.
Hasta #119 el backend vivía en `orchestrator._api`, y parchear ese atributo
funcionaba pero probaba una forma que ya no existe: ahora las lambdas de
`_SIGNALS` piden el cliente a `get_nlp_backend()` en cada llamada. Sustituir la
función es lo que sigue el camino real, y de paso deja de depender de que el
orquestador guarde el cliente en algún sitio.
"""

import asyncio
import time
from types import SimpleNamespace
from typing import ClassVar

import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from backend.analysis import orchestrator
from backend.analysis.domain import (
    AnalyzeRequest,
    Dimension,
    DimensionVerdict,
    OverallVerdict,
    SignalStatus,
)
from backend.analysis.orchestrator import (
    _SIGNALS,
    _aggregate,
    _build,
    _overall,
    _run_signals,
)
from backend.config.settings import ModelWithInvocation, settings
from backend.core.language import ENGLISH, SPANISH, UNDETERMINED
from backend.core.models import ToolResult
from backend.integrations.nlp import dedicated, lexical, linear
from backend.integrations.nlp.factory import (
    reason_if_body_not_compared,
    reason_if_not_analyzed,
)
from backend.integrations.nlp.model_cards import cards_in

_SPECS = {spec.name: spec for spec in _SIGNALS}


# ----- Dobles -----


class _FakeAPI:
    """Backend NLP sin red. `delay` sirve para medir la concurrencia.

    `classify` DESPACHA POR MODELO desde #115. Antes sólo lo usaba el tono, así
    que devolver siempre su etiqueta bastaba; ahora la señal de clickbait usa el
    mismo método, y un doble que ignorase el modelo le devolvería «neutral» a
    `dedicated`, que lo rechazaría por no estar en su mapeo. El test pasaría o
    fallaría por el motivo equivocado.

    `label` sigue expresándose en el vocabulario del CONTRATO (`clickbait` /
    `factual news`) porque es como lo escriben los tests; se traduce aquí al del
    modelo, que es lo que `dedicated` espera recibir y normalizar.
    """

    _TO_THE_MODEL: ClassVar[dict[str, str]] = {
        "clickbait": "Clickbait",
        "factual news": "Not Clickbait",
    }

    def __init__(self, label="clickbait", sentiment="neutral", delay=0.0):
        self.label, self.sentiment, self.delay = label, sentiment, delay

    async def zero_shot(self, text, model, labels):
        await asyncio.sleep(self.delay)
        return ToolResult.ok({"label": self.label, "score": 0.91})

    async def classify(self, text, model):
        await asyncio.sleep(self.delay)
        # Desde #242 la dedicada tiene un modelo por idioma, con el mismo
        # vocabulario.
        if model in (
            dedicated.MODEL,
            cards_in(SPANISH)["detect_clickbait"]["model_id"],
        ):
            return ToolResult.ok(
                {"label": self._TO_THE_MODEL[self.label], "score": 0.91}
            )
        return ToolResult.ok({"label": self.sentiment, "score": 0.84})


async def _fails(*args, **kwargs):
    return ToolResult.fail("el proveedor no respondió")


class _FakeDetector:
    def __init__(self, similarity=0.61, delay=0.0):
        self.similarity, self.delay = similarity, delay

    async def detect(self, headline, content):
        await asyncio.sleep(self.delay)
        return ToolResult.ok(
            {
                "similarity": self.similarity,
                "incoherent": self.similarity < 0.3,
                "headline": headline,
                "content": content,
            }
        )


@pytest.fixture
def fake_signals(monkeypatch):
    """Instala los dobles. Devuelve una función para configurarlos por test."""

    def install(
        *,
        label="clickbait",
        sentiment="neutral",
        similarity=0.61,
        lexical_says=True,
        linear_says=True,
        delay=0.0,
    ):
        api = _FakeAPI(label, sentiment, delay)
        detector = _FakeDetector(similarity, delay)
        monkeypatch.setattr(orchestrator, "get_nlp_backend", lambda: api)
        monkeypatch.setattr(
            orchestrator, "get_incoherence_detector", lambda language: detector
        )

        # Con la firma de los de verdad: desde #93 reciben el umbral y el tope
        # de pistas de la factoría.
        def fake_lexical(headline, threshold):
            time.sleep(delay)
            return ToolResult.ok(
                {
                    "score": 2 if lexical_says else 0,
                    "is_clickbait": lexical_says,
                    "threshold": threshold,
                    "matches": [],
                    "headline": headline,
                }
            )

        def fake_linear(headline, top_cues):
            time.sleep(delay)
            return ToolResult.ok(
                {
                    "is_clickbait": linear_says,
                    "probability": 0.88 if linear_says else 0.12,
                    "top_cues": [],
                    "headline": headline,
                }
            )

        monkeypatch.setattr(lexical, "detect", fake_lexical)
        monkeypatch.setattr(linear, "predict", fake_linear)

        # Se devuelven para los tests que necesitan romper UN método concreto
        # del doble. Antes se alcanzaban por `orchestrator._api`; ahora el
        # orquestador no los guarda, así que los reparte quien los crea.
        return SimpleNamespace(api=api, detector=detector)

    return install


def _signal(name, is_clickbait, status=SignalStatus.OK):
    return _build(_SPECS[name], status, language=ENGLISH, is_clickbait=is_clickbait)


def _by_dimension(verdicts):
    return {v.dimension: v for v in verdicts}


# ----- Validación de entrada -----


@pytest.mark.parametrize("blank", [" ", "", "\t\n", "   "])
def test_blank_headline_is_rejected(blank):
    # Un titular de solo espacios medía 1 carácter y pasaba `min_length=1`,
    # produciendo un 200 con `no_data` en lugar de un 422.
    with pytest.raises(ValidationError):
        AnalyzeRequest(headline=blank)


def test_headline_is_normalized():
    assert AnalyzeRequest(headline="  Breaking News  ").headline == "Breaking News"


# ----- _aggregate: invariantes 1 y 2 -----


def test_agreeing_signals_give_a_dimension_verdict(fake_signals):
    verdicts = _by_dimension(
        _aggregate(
            [
                _signal("detect_clickbait", True),
                _signal("detect_clickbait_lexical", True),
                _signal("detect_clickbait_linear", True),
            ]
        )
    )
    assert verdicts[Dimension.FORM].is_clickbait is True
    assert len(verdicts[Dimension.FORM].contributing) == 3


def test_disagreeing_signals_are_not_resolved_by_majority():
    # Dos a uno NO gana: la discrepancia se declara, no se promedia.
    # La terna vuelve a darse en producción desde #115, que devolvió el voto a
    # la señal dedicada. Entre #109 y #115 no se daba, y el test siguió siendo
    # correcto igualmente: la invariante es de `_aggregate`, que debe aguantar
    # los votantes que le lleguen, no de quién vote esta semana.
    verdicts = _by_dimension(
        _aggregate(
            [
                _signal("detect_clickbait", False),
                _signal("detect_clickbait_lexical", True),
                _signal("detect_clickbait_linear", True),
            ]
        )
    )
    assert verdicts[Dimension.FORM].is_clickbait is None
    assert len(verdicts[Dimension.FORM].contributing) == 3


def test_negative_verdict_counts_as_a_vote():
    # Regresión: con `if not signal.is_clickbait` en vez de `is None`, los votos
    # False se descartarían y un titular factual saldría no_data.
    verdicts = _by_dimension(_aggregate([_signal("detect_clickbait_lexical", False)]))
    assert verdicts[Dimension.FORM].is_clickbait is False


def test_tone_does_not_vote_and_creates_no_dimension():
    verdicts = _aggregate(
        [
            _signal("analyze_sentiment", None),
            _signal("detect_clickbait_lexical", True),
        ]
    )
    assert Dimension.TONE not in _by_dimension(verdicts)


@pytest.mark.asyncio
async def test_the_dedicated_signal_votes_and_its_label_is_normalized(fake_signals):
    """#115 devuelve el voto que #109 había quitado, y fija la normalización.

    Las dos cosas van juntas a propósito. El voto depende de que el veredicto se
    extraiga con ``d["label"] == "clickbait"``, y el modelo de debajo dice
    ``Clickbait``: si la traducción de ``dedicated`` se cayera, la comparación
    no casaría, TODOS los titulares saldrían factuales y ningún test de voto lo
    notaría — porque seguiría habiendo voto, sólo que siempre el mismo.
    """
    fake_signals(label="clickbait")
    signals = {s.name: s for s in await _run_signals("Un titular", None, ENGLISH, None)}

    dedicated = signals["detect_clickbait"]
    assert dedicated.status == SignalStatus.OK
    assert dedicated.is_clickbait is True
    assert dedicated.data["label"] == "clickbait"  # no «Clickbait»

    form = _by_dimension(_aggregate(list(signals.values())))[Dimension.FORM]
    assert form.contributing == [
        "detect_clickbait",
        "detect_clickbait_lexical",
        "detect_clickbait_linear",
    ]


@pytest.mark.asyncio
async def test_an_unknown_model_label_does_not_pass_as_factual(
    fake_signals, monkeypatch
):
    """El fallo silencioso que más caro sale: el modelo cambia de convención.

    Si `dedicated` dejara pasar la etiqueta cruda, el extractor la compararía
    con «clickbait», no coincidiría, y la señal declararía factual TODO sin que
    nada fallara. Tiene que degradarse a error, que sí se ve.
    """
    doubles = fake_signals()

    async def responds_oddly(text, model):
        return ToolResult.ok({"label": "LABEL_0", "score": 0.9})

    monkeypatch.setattr(doubles.api, "classify", responds_oddly)
    signals = {s.name: s for s in await _run_signals("Un titular", None, ENGLISH, None)}

    dedicated = signals["detect_clickbait"]
    assert dedicated.status == SignalStatus.ERROR
    assert dedicated.is_clickbait is None
    assert "LABEL_0" in dedicated.detail  # dice QUÉ llegó, para poder arreglarlo


def test_failed_signal_creates_no_dimension():
    verdicts = _aggregate(
        [_signal("detect_clickbait_incoherence", None, SignalStatus.ERROR)]
    )
    assert verdicts == []


# ----- _overall: invariante 3 -----


def _dim(dimension, is_clickbait):
    return DimensionVerdict(dimension=dimension, is_clickbait=is_clickbait)


def test_no_dimensions_means_no_data():
    # Debe comprobarse ANTES que la ambigüedad: con la lista vacía el any() da
    # False y caería en FACTUAL, declarando factual lo que nadie pudo analizar.
    assert _overall([]) == OverallVerdict.NO_DATA


def test_against_a_unanimous_form_deception_does_not_rule():
    # Las tres señales de forma dicen "no" y la de engaño dice "sí". Hasta
    # #124 ganaba el engaño, pero ahí acertaba el 13 % (165 pares de Webis-17):
    # la discrepancia es entre dimensiones, y se declara en vez de resolverse.
    # Por mayoría saldría "factual", que tampoco: se declara.
    verdict = _overall([_dim(Dimension.FORM, False), _dim(Dimension.DECEPTION, True)])
    assert verdict == OverallVerdict.AMBIGUOUS


def test_deception_and_form_in_agreement_is_deceptive():
    verdict = _overall([_dim(Dimension.FORM, True), _dim(Dimension.DECEPTION, True)])
    assert verdict == OverallVerdict.DECEPTIVE


def test_without_form_deception_rules():
    # Si no votó ninguna señal de forma, no hay con qué discrepar (#124).
    assert _overall([_dim(Dimension.DECEPTION, True)]) == OverallVerdict.DECEPTIVE


def test_form_without_deception_is_stylistic_clickbait():
    verdict = _overall([_dim(Dimension.FORM, True), _dim(Dimension.DECEPTION, False)])
    assert verdict == OverallVerdict.STYLISTIC_CLICKBAIT


def test_all_negative_is_factual():
    verdict = _overall([_dim(Dimension.FORM, False), _dim(Dimension.DECEPTION, False)])
    assert verdict == OverallVerdict.FACTUAL


def test_unresolved_dimension_is_ambiguous():
    verdict = _overall([_dim(Dimension.FORM, None), _dim(Dimension.DECEPTION, False)])
    assert verdict == OverallVerdict.AMBIGUOUS


def test_a_positive_detection_outweighs_a_disagreement():
    # Con la forma dividida, el engaño desempata: ahí acertaba el 68 % (862
    # pares de Webis-17, #124). La discrepancia de forma sigue visible en
    # dimensions[]; sólo no manda en la etiqueta única.
    verdict = _overall([_dim(Dimension.FORM, None), _dim(Dimension.DECEPTION, True)])
    assert verdict == OverallVerdict.DECEPTIVE


# ----- _run_signals: aplicabilidad, aislamiento, orden -----


@pytest.mark.asyncio
async def test_without_body_incoherence_is_not_applicable(fake_signals):
    fake_signals()
    signals = {s.name: s for s in await _run_signals("Un titular", None, ENGLISH, None)}

    incoherence = signals["detect_clickbait_incoherence"]
    assert incoherence.status == SignalStatus.NOT_APPLICABLE
    assert incoherence.is_clickbait is None
    assert incoherence.detail  # explica por qué, para pintarla en gris
    # Las demás sí corren.
    assert signals["detect_clickbait_lexical"].status == SignalStatus.OK


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, "", "   "])
async def test_blank_body_equals_having_none(fake_signals, body):
    fake_signals()
    signals = {
        s.name: s for s in await _run_signals("Un titular", body, ENGLISH, ENGLISH)
    }
    assert signals["detect_clickbait_incoherence"].status == SignalStatus.NOT_APPLICABLE


@pytest.mark.asyncio
@pytest.mark.parametrize("absent", ["None", "none", " None ", "null"])
async def test_a_body_that_only_says_none_is_not_a_body(fake_signals, absent):
    """#197: el modelo del agente mandó `content="None"`, la incoherencia comparó
    el titular con esa palabra y el veredicto salió `deceptive`. La similitud
    baja del doble es la que habría salido: si la señal llegara a medirse, lo
    marcaría como engaño."""
    fake_signals(similarity=0.12)

    result = await orchestrator.analyze(
        AnalyzeRequest(
            headline="You Won't Believe What This Dog Did Next", content=absent
        )
    )

    signals = {s.name: s for s in result.signals}
    assert signals["detect_clickbait_incoherence"].status == SignalStatus.NOT_APPLICABLE
    assert result.verdict != OverallVerdict.DECEPTIVE
    assert result.content is None


@pytest.mark.asyncio
async def test_a_signal_that_blows_up_does_not_bring_down_the_rest(
    fake_signals, monkeypatch
):
    doubles = fake_signals()

    # Se rompe SÓLO el modelo dedicado, no el método. Desde #115 el tono comparte
    # `classify` con él, así que parchear el método entero tumbaría dos señales y
    # el test dejaría de probar lo que dice: que las demás sobreviven.
    original = doubles.api.classify

    async def only_dedicated_blows_up(text, model):
        if model == dedicated.MODEL:
            raise TimeoutError("el proveedor no respondió")
        return await original(text, model)

    monkeypatch.setattr(doubles.api, "classify", only_dedicated_blows_up)

    signals = {
        s.name: s
        for s in await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
    }

    failed = signals["detect_clickbait"]
    assert failed.status == SignalStatus.ERROR
    assert failed.is_clickbait is None
    # Desde #89 el detalle dice QUÉ pasó, no CÓMO está hecho esto: el tipo de la
    # excepción y su mensaje van al log, que es donde se depura.
    assert failed.detail == "La señal tardó demasiado en responder."
    assert "TimeoutError" not in failed.detail
    # Las otras cuatro sobreviven: ese es el punto de return_exceptions=True.
    others = [s for n, s in signals.items() if n != "detect_clickbait"]
    assert all(s.status == SignalStatus.OK for s in others)


@pytest.mark.asyncio
async def test_tool_result_fail_becomes_an_error_with_its_message(
    fake_signals, monkeypatch
):
    fake_signals()
    monkeypatch.setattr(
        lexical,
        "detect",
        lambda headline, threshold: ToolResult.fail("El titular está vacío"),
    )

    signals = {
        s.name: s
        for s in await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
    }
    assert signals["detect_clickbait_lexical"].status == SignalStatus.ERROR
    assert signals["detect_clickbait_lexical"].detail == "El titular está vacío"


@pytest.mark.asyncio
async def test_an_unexpected_format_is_isolated_as_an_error(fake_signals, monkeypatch):
    # Si una tool cambia de formato, el KeyError del extractor sube al gather y
    # degrada esa señal sola, en vez de devolver un 500.
    fake_signals()
    monkeypatch.setattr(
        lexical, "detect", lambda headline, threshold: ToolResult.ok({"otra_clave": 1})
    )

    signals = {
        s.name: s
        for s in await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
    }
    failed = signals["detect_clickbait_lexical"]
    assert failed.status == SignalStatus.ERROR
    # `KeyError: 'is_clickbait'` le contaba a cualquiera cómo está estructurado
    # el código por dentro (#89). Ahora eso vive en el log.
    assert "KeyError" not in failed.detail
    assert "no previsto" in failed.detail


@pytest.mark.asyncio
async def test_the_whole_failure_is_logged_even_if_not_published(
    fake_signals, monkeypatch
):
    """Lo que sale de la respuesta tiene que aparecer en el log (#89).

    Sanear sin registrar no arregla, destruye: hasta esta issue el `detail` era
    el ÚNICO sitio donde existía el motivo de un fallo imprevisto, porque el
    orquestador no registraba nada.
    """
    fake_signals()
    monkeypatch.setattr(
        lexical, "detect", lambda headline, threshold: ToolResult.ok({"otra_clave": 1})
    )

    with capture_logs() as logged:
        signals = {
            s.name: s
            for s in await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
        }

    failed = signals["detect_clickbait_lexical"]
    failure = next(line for line in logged if line["event"] == "senal.fallo")

    assert failure["signal"] == "detect_clickbait_lexical"
    assert failure["tipo"] == "KeyError"
    assert "is_clickbait" in failure["detalle"]
    assert "Traceback" in failure["traza"]
    # Y nada de eso está en lo que se publica.
    assert "KeyError" not in failed.detail
    assert "is_clickbait" not in failed.detail


@pytest.mark.asyncio
async def test_the_response_publishes_no_internals(fake_signals, monkeypatch):
    """Sobre la respuesta ENTERA, no sobre un campo: un sitio nuevo que vuelque
    el texto de una excepción queda cubierto sin acordarse de él."""
    doubles = fake_signals()

    async def blows_up(text, model):
        raise RuntimeError("/app/backend/integrations/nlp/local.py falló")

    monkeypatch.setattr(doubles.api, "classify", blows_up)
    monkeypatch.setattr(
        lexical, "detect", lambda headline, threshold: ToolResult.ok({"otra_clave": 1})
    )

    response = await orchestrator.analyze(
        AnalyzeRequest(headline="Un titular", content="Un cuerpo")
    )
    whole = response.model_dump_json()

    for trail in ("RuntimeError", "KeyError", "Traceback", "/app/backend", ".py"):
        assert trail not in whole, trail


@pytest.mark.asyncio
async def test_the_order_of_the_signals_is_stable(fake_signals):
    fake_signals()
    with_body = [
        s.name for s in await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
    ]
    without_body = [
        s.name for s in await _run_signals("Un titular", None, ENGLISH, None)
    ]

    # Aunque una se salte, la interfaz recibe siempre las tarjetas en el mismo
    # orden: el de _SIGNALS, no el de finalización.
    assert with_body == without_body == [spec.name for spec in _SIGNALS]


@pytest.mark.asyncio
async def test_the_signals_run_in_parallel(fake_signals):
    # La razón de ser del gather: el coste es el de la más lenta, no la suma.
    fake_signals(delay=0.1)

    start = time.perf_counter()
    await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
    elapsed = time.perf_counter() - start

    assert elapsed < 0.3  # secuencial serían ~0.5 s


@pytest.mark.asyncio
async def test_dimension_and_type_come_from_the_card(fake_signals):
    fake_signals()
    signals = {
        s.name: s
        for s in await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)
    }

    assert signals["detect_clickbait_incoherence"].dimension == Dimension.DECEPTION
    assert signals["analyze_sentiment"].dimension == Dimension.TONE
    assert signals["detect_clickbait_lexical"].dimension == Dimension.FORM


@pytest.mark.asyncio
async def test_the_readable_label_comes_from_the_card(fake_signals):
    """El `label` viaja desde la ficha, y esto es lo que impide que se copie.

    Antes de #133 la interfaz mantenía su propio diccionario de nombres en
    `vocabulario.ts`. Renombrar una señal aquí no rompía nada: sólo hacía que la
    pantalla pintara el id crudo, en silencio. Es la forma exacta de #116, y este
    test es lo que la cierra — se compara contra la ficha, no contra una cadena
    escrita a mano, así que cambiar el nombre en un sitio no puede desalinearlos.
    """
    fake_signals()
    cards = cards_in(ENGLISH)
    signals = await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)

    assert signals, "sin señales no se está comprobando nada"
    for signal in signals:
        assert signal.label == cards[signal.name]["name"]


# ----- analyze: extremo a extremo (con dobles) -----


@pytest.mark.asyncio
async def test_stylistic_clickbait_with_coherent_body(fake_signals):
    fake_signals(
        label="clickbait", lexical_says=True, linear_says=True, similarity=0.61
    )

    response = await orchestrator.analyze(
        AnalyzeRequest(headline="You Won't Believe What Happened Next", content="...")
    )

    assert response.verdict == OverallVerdict.STYLISTIC_CLICKBAIT
    assert response.has_any_result
    assert len(response.signals) == len(_SIGNALS)
    # El tono aparece como tarjeta pero no como dimensión.
    assert "analyze_sentiment" in {s.name for s in response.signals}
    assert Dimension.TONE not in {d.dimension for d in response.dimensions}


@pytest.mark.asyncio
async def test_sober_form_and_incoherent_body_is_ambiguous(fake_signals):
    # Las tres señales de forma dicen "no es clickbait" y sólo la incoherencia
    # dice que sí: desde #124 no la pisa, y se declara la discrepancia.
    fake_signals(
        label="factual news", lexical_says=False, linear_says=False, similarity=0.22
    )

    response = await orchestrator.analyze(
        AnalyzeRequest(headline="Report Details Q3 Financial Results", content="...")
    )

    assert response.verdict == OverallVerdict.AMBIGUOUS
    dimensions = _by_dimension(response.dimensions)
    assert dimensions[Dimension.FORM].is_clickbait is False
    assert dimensions[Dimension.DECEPTION].is_clickbait is True


@pytest.mark.asyncio
async def test_split_form_and_incoherent_body_is_deceptive(fake_signals):
    # La dedicada dice que sí y el léxico y el lineal que no: la forma queda
    # dividida, y la incoherencia desempata (#124).
    fake_signals(
        label="clickbait", lexical_says=False, linear_says=False, similarity=0.22
    )

    response = await orchestrator.analyze(
        AnalyzeRequest(headline="Report Details Q3 Financial Results", content="...")
    )

    assert response.verdict == OverallVerdict.DECEPTIVE
    dimensions = _by_dimension(response.dimensions)
    assert dimensions[Dimension.FORM].is_clickbait is None
    assert dimensions[Dimension.DECEPTION].is_clickbait is True


@pytest.mark.asyncio
async def test_if_all_signals_fail_there_is_no_verdict(fake_signals, monkeypatch):
    doubles = fake_signals()
    for module, attribute in ((lexical, "detect"), (linear, "predict")):
        monkeypatch.setattr(
            module, attribute, lambda headline, setting: ToolResult.fail("caído")
        )
    for method in ("zero_shot", "classify"):
        monkeypatch.setattr(doubles.api, method, _fails)

    response = await orchestrator.analyze(AnalyzeRequest(headline="Un titular"))

    assert response.verdict == OverallVerdict.NO_DATA
    assert not response.has_any_result
    assert response.dimensions == []
    # Aun así la respuesta es informativa: cada tarjeta dice qué le pasó.
    assert all(s.detail for s in response.signals)


# ----- La puerta del idioma (#229) -----
#
# Un titular que no está en inglés no se analiza: hasta #229 recibía un
# veredicto sin aviso (en TA1C, «factual» en el 79,7 % de los teasers).

SPANISH_HEADLINE = "No vas a creer lo que hizo este perro cuando su dueño volvió a casa"


def _spy_on(monkeypatch, doubles):
    """Apunta cada llamada a un detector —el backend NLP, el de incoherencia, el
    léxico y el lineal— sin cambiar lo que devuelven. Devuelve esa lista."""
    calls = []

    def track(name, function):
        def wrapped(*args, **kwargs):
            calls.append(name)
            return function(*args, **kwargs)

        return wrapped

    for method in ("classify", "zero_shot"):
        monkeypatch.setattr(
            doubles.api, method, track(method, getattr(doubles.api, method))
        )
    monkeypatch.setattr(
        doubles.detector, "detect", track("incoherence", doubles.detector.detect)
    )
    monkeypatch.setattr(lexical, "detect", track("lexical", lexical.detect))
    monkeypatch.setattr(linear, "predict", track("linear", linear.predict))
    return calls


@pytest.mark.asyncio
async def test_in_spanish_linear_dedicated_and_tone_analyze(fake_signals, monkeypatch):
    """Desde #231 el lineal es bilingüe, desde #242 la dedicada tiene su modelo
    en español (BETO afinado con TA1C), y desde #233 el tono. La incoherencia
    no: #233 midió que en español no separa, y lo dice con su motivo; y el
    léxico, con el suyo. Con los dos votos de forma de acuerdo, el veredicto es
    el suyo: el tono no vota."""
    calls = _spy_on(monkeypatch, fake_signals())

    response = await orchestrator.analyze(AnalyzeRequest(headline=SPANISH_HEADLINE))

    assert response.language == SPANISH
    # Todas las tarjetas, en su orden de siempre.
    assert [signal.name for signal in response.signals] == [
        spec.name for spec in _SIGNALS
    ]
    by_name = {signal.name: signal for signal in response.signals}
    linear_says = by_name.pop("detect_clickbait_linear")
    dedicated = by_name.pop("detect_clickbait")
    tone = by_name.pop("analyze_sentiment")
    assert linear_says.status == SignalStatus.OK
    assert dedicated.status == SignalStatus.OK
    assert tone.status == SignalStatus.OK
    for signal in by_name.values():
        assert signal.status == SignalStatus.NOT_APPLICABLE
        assert signal.detail == reason_if_not_analyzed(signal.name, SPANISH)
    assert "léxico" in (by_name["detect_clickbait_lexical"].detail or "")
    assert "TA1C" in (by_name["detect_clickbait_incoherence"].detail or "")
    assert sorted(calls) == ["classify", "classify", "linear"]
    # Los dobles de las dos dicen «clickbait».
    assert linear_says.is_clickbait is True
    assert dedicated.is_clickbait is True
    assert response.verdict == OverallVerdict.STYLISTIC_CLICKBAIT


@pytest.mark.asyncio
async def test_in_spanish_only_the_signal_with_a_model_runs(fake_signals, monkeypatch):
    """#230: el español se activa señal a señal. Con un modelo en español puesto
    por configuración —el experimento con el que D (#232) medirá un zero-shot
    multilingüe—, la dedicada se ejecuta con ESE modelo y se rotula con él; el
    lineal, bilingüe desde #231, también analiza el titular, y las demás no."""
    doubles = fake_signals()
    calls = _spy_on(monkeypatch, doubles)
    models = []
    zero_shot = doubles.api.zero_shot

    async def track_model(text, model, labels):
        models.append(model)
        return await zero_shot(text, model, labels)

    monkeypatch.setattr(doubles.api, "zero_shot", track_model)
    monkeypatch.setattr(
        settings,
        "nlp_models_es",
        {
            "detect_clickbait": ModelWithInvocation(
                id="prueba/multilingue", task="zero-shot-classification"
            )
        },
    )

    response = await orchestrator.analyze(AnalyzeRequest(headline=SPANISH_HEADLINE))

    by_name = {signal.name: signal for signal in response.signals}
    dedicated = by_name.pop("detect_clickbait")
    assert dedicated.status == SignalStatus.OK
    assert models == ["prueba/multilingue"]
    assert "prueba/multilingue" in dedicated.label
    assert by_name.pop("detect_clickbait_linear").status == SignalStatus.OK
    # El tono también analiza el español, por su ficha (#233).
    assert by_name.pop("analyze_sentiment").status == SignalStatus.OK
    assert all(
        signal.status == SignalStatus.NOT_APPLICABLE for signal in by_name.values()
    )
    # Sin orden: las tres señales corren a la vez.
    assert sorted(calls) == ["classify", "linear", "zero_shot"]


@pytest.mark.asyncio
async def test_another_language_is_named_as_another_language(fake_signals, monkeypatch):
    calls = _spy_on(monkeypatch, fake_signals())

    response = await orchestrator.analyze(
        AnalyzeRequest(
            headline="Le gouvernement annonce une nouvelle réforme des retraites"
        )
    )

    assert response.language == UNDETERMINED
    assert response.verdict == OverallVerdict.NO_DATA
    assert all("otro idioma" in (signal.detail or "") for signal in response.signals)
    assert calls == []


@pytest.mark.asyncio
async def test_an_english_headline_is_analyzed_and_carries_its_language(
    fake_signals, monkeypatch
):
    """La otra mitad: sin ella, una puerta que lo cerrara todo pasaría las dos
    de arriba."""
    calls = _spy_on(monkeypatch, fake_signals())

    response = await orchestrator.analyze(
        AnalyzeRequest(headline="You Won't Believe What Happened Next", content="...")
    )

    assert response.language == ENGLISH
    assert response.verdict == OverallVerdict.STYLISTIC_CLICKBAIT
    assert all(signal.status == SignalStatus.OK for signal in response.signals)
    assert set(calls) == {"classify", "incoherence", "lexical", "linear"}


FED_HEADLINE = "Federal Reserve Holds Interest Rates Steady"


def _incoherence(response):
    return next(
        signal
        for signal in response.signals
        if signal.name == "detect_clickbait_incoherence"
    )


@pytest.mark.asyncio
async def test_a_spanish_body_is_not_compared_and_the_rest_is_analyzed(
    fake_signals, monkeypatch
):
    """La incoherencia compara titular y cuerpo con un modelo inglés, y con el
    cuerpo en español la similitud se hunde aunque diga lo mismo. Las demás
    señales no leen el cuerpo: se analizan."""
    calls = _spy_on(monkeypatch, fake_signals())

    response = await orchestrator.analyze(
        AnalyzeRequest(
            headline=FED_HEADLINE,
            content="La Reserva Federal mantuvo sin cambios su tipo de interés.",
        )
    )

    incoherence = _incoherence(response)
    assert response.language == ENGLISH
    assert incoherence.status == SignalStatus.NOT_APPLICABLE
    assert incoherence.detail == reason_if_body_not_compared(SPANISH)
    assert all(
        signal.status == SignalStatus.OK
        for signal in response.signals
        if signal is not incoherence
    )
    assert "incoherence" not in calls


@pytest.mark.asyncio
async def test_an_english_body_is_compared(fake_signals, monkeypatch):
    calls = _spy_on(monkeypatch, fake_signals())

    response = await orchestrator.analyze(
        AnalyzeRequest(
            headline=FED_HEADLINE,
            content="The Federal Reserve kept its benchmark interest rate unchanged.",
        )
    )

    assert _incoherence(response).status == SignalStatus.OK
    assert "incoherence" in calls


@pytest.mark.asyncio
async def test_with_english_run_signals_analyzes_spanish_as_english(
    fake_signals, monkeypatch
):
    """Desde #230 la puerta vive en `_run_signals`, y los idiomas los recibe:
    con `ENGLISH` en los dos, analiza un titular y un cuerpo en español como si
    fueran ingleses. Es lo que hace `eval_ta1c` para repetir el punto de partida
    de #229, el español tratado como inglés."""
    calls = _spy_on(monkeypatch, fake_signals())

    signals = await _run_signals(
        SPANISH_HEADLINE, "El cuerpo de la noticia.", ENGLISH, ENGLISH
    )

    assert all(signal.status == SignalStatus.OK for signal in signals)
    assert set(calls) == {"classify", "incoherence", "lexical", "linear"}


# ----- precalentado (#125), medido de verdad (#138) -----
#
# Hasta #138 lo único probado era que el `lifespan` LLAMA a `preheat`. Lo que
# hace por dentro —a qué señales toca, y qué pasa si una revienta— no lo
# recorría ningún test, y ahí vive la garantía de que un modelo que no carga no
# impide servir `/tools` ni `/history`.


@pytest.mark.asyncio
async def test_with_local_backend_those_with_a_model_are_warmed_up(
    fake_signals, monkeypatch
):
    """Las tres señales con modelo, y en español la dedicada (#242) y el tono
    (#233)."""
    fake_signals()
    monkeypatch.setattr(settings, "nlp_backend", "local")

    timings = await orchestrator.preheat()

    assert set(timings) == {
        "detect_clickbait",
        "detect_clickbait (es)",
        "analyze_sentiment",
        "analyze_sentiment (es)",
        "detect_clickbait_incoherence",
    }
    assert all(measurement >= 0 for measurement in timings.values())


@pytest.mark.asyncio
async def test_the_spanish_model_is_warmed_up_too(fake_signals, monkeypatch):
    """#230: cada idioma que analiza cada señal, con la misma regla que la
    puerta. El inglés conserva sus etiquetas de siempre."""
    fake_signals()
    monkeypatch.setattr(settings, "nlp_backend", "local")
    monkeypatch.setattr(
        settings, "nlp_models_es", {"analyze_sentiment": "prueba/tono-multilingue"}
    )

    timings = await orchestrator.preheat()

    assert set(timings) == {
        "detect_clickbait",
        "detect_clickbait (es)",
        "analyze_sentiment",
        "analyze_sentiment (es)",
        "detect_clickbait_incoherence",
    }


@pytest.mark.asyncio
async def test_with_remote_backend_only_incoherence_is_warmed_up(
    fake_signals, monkeypatch
):
    """Con `remote`, las señales de titular van por HTTP a HuggingFace:
    calentar sus modelos en local sería cargar lo que no se va a usar. La
    incoherencia corre siempre aquí, así que sí se calienta."""
    fake_signals()
    monkeypatch.setattr(settings, "nlp_backend", "remote")

    timings = await orchestrator.preheat()

    assert set(timings) == {"detect_clickbait_incoherence"}


@pytest.mark.asyncio
async def test_a_signal_that_does_not_load_does_not_prevent_startup(
    fake_signals, monkeypatch
):
    """El fallo se registra con un tiempo NEGATIVO y no se propaga.

    Es lo que sostiene la decisión de #125 de precalentar bloqueando el
    arranque: si una excepción subiera, un modelo corrupto dejaría la API sin
    levantar entera, cuando `/tools` y `/history` no necesitan ningún modelo.

    El doble LANZA, y un detector de verdad no lo hace al cargar: devuelve el
    fallo como `ToolResult.fail`, que vigila
    `test_a_model_that_does_not_load_is_logged_even_without_raising`. Ésta cubre lo
    que sí puede subir, como un error de la factoría.
    """
    doubles = fake_signals()
    monkeypatch.setattr(settings, "nlp_backend", "remote")

    async def blows_up(headline, content):
        raise RuntimeError("el modelo no está")

    monkeypatch.setattr(doubles.detector, "detect", blows_up)

    timings = await orchestrator.preheat()

    assert timings["detect_clickbait_incoherence"] == -1.0


@pytest.mark.asyncio
async def test_a_signal_that_does_not_load_leaves_its_traceback(
    fake_signals, monkeypatch
):
    """R10.2 (#292): el fallo no se propaga, a propósito (la prueba de arriba),
    así que su traza sólo puede quedar en el registro. Un modelo que no carga
    es justo el caso en que hace falta saber dónde."""
    doubles = fake_signals()
    monkeypatch.setattr(settings, "nlp_backend", "remote")

    async def blows_up(headline, content):
        raise RuntimeError("el modelo no está")

    monkeypatch.setattr(doubles.detector, "detect", blows_up)

    with capture_logs() as logged:
        await orchestrator.preheat()

    failure = next(line for line in logged if line["event"] == "preheat.failed")
    assert "Traceback (most recent call last)" in failure.get("traza", "")
    assert "RuntimeError: el modelo no está" in failure.get("traza", "")


@pytest.mark.asyncio
async def test_a_model_that_does_not_load_is_logged_even_without_raising(
    fake_signals, monkeypatch
):
    """Los detectores de verdad no lanzan al cargar: `classify`, `zero_shot` e
    `IncoherenceDetector.detect` capturan el fallo y lo DEVUELVEN como
    `ToolResult.fail`. Hasta la revisión de antes de congelar, el precalentado
    sólo miraba si subía una excepción, así que un modelo que no cargaba salía
    con 0,0 s y sin `preheat.failed`: lo contrario de lo que se lee para dar
    por bueno un despliegue (`spikes/precalentado_maquina1.sh`)."""
    doubles = fake_signals()
    monkeypatch.setattr(settings, "nlp_backend", "remote")

    async def does_not_load(headline, content):
        return ToolResult.fail("El modelo no está en la caché.")

    monkeypatch.setattr(doubles.detector, "detect", does_not_load)

    with capture_logs() as logged:
        timings = await orchestrator.preheat()

    assert timings["detect_clickbait_incoherence"] == -1.0
    failure = next(line for line in logged if line["event"] == "preheat.failed")
    assert failure["signal"] == "detect_clickbait_incoherence"
    assert failure["error"] == "El modelo no está en la caché."


@pytest.mark.asyncio
async def test_the_data_of_each_signal_says_which_language_was_analyzed(fake_signals):
    """#230: el orquestador añade `language` a la salida de cada señal, como
    cada herramienta suelta. El contrato publica la misma forma para las dos."""
    fake_signals()

    signals = await _run_signals("Un titular", "Un cuerpo", ENGLISH, ENGLISH)

    assert all(
        signal.data is not None and signal.data["language"] == ENGLISH
        for signal in signals
    )


def test_a_standalone_signal_is_labeled_with_the_card_of_its_language(monkeypatch):
    """La traza del agente sólo trae el `data`, y desde #230 el `data` dice su
    idioma: la tarjeta lleva la ficha de ese idioma, no la inglesa. Sin
    `language` —una salida de antes— se analizó en inglés."""
    monkeypatch.setattr(
        settings, "nlp_models_es", {"detect_clickbait": "prueba/multilingue"}
    )
    data = {"label": "clickbait", "score": 0.9}

    in_spanish = orchestrator.signal_from(
        "detect_clickbait", {**data, "language": "es"}
    )
    without_language = orchestrator.signal_from("detect_clickbait", data)

    assert in_spanish is not None and "prueba/multilingue" in in_spanish.label
    assert (
        without_language is not None
        and "prueba/multilingue" not in without_language.label
    )


@pytest.mark.asyncio
async def test_the_card_labels_the_model_that_ran(fake_signals, monkeypatch):
    """La tercera puerta de la divergencia de #116, y la peor de las tres.

    Detectado ejecutando el sistema con otro modelo configurado: el catálogo y
    `describe_models` ya decían el efectivo, pero la tarjeta del análisis seguía
    rotulada «RoBERTa dedicado (entrenado en Webis-17)» — y ésa es justo la que
    mira quien lee el resultado.
    """
    fake_signals()
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})

    signals = {s.name: s for s in await _run_signals("Un titular", None, ENGLISH, None)}
    dedicated = signals["detect_clickbait"]

    assert "otra/cosa" in dedicated.label
    assert "Webis" not in dedicated.label
    # Lo que describe a la señal y no al modelo no cambia.
    assert dedicated.dimension == Dimension.FORM


# ----- Una señal suelta, fuera del análisis (#191) -----


@pytest.mark.parametrize(
    ("name", "data", "vote"),
    [
        ("detect_clickbait", {"label": "clickbait", "score": 0.97}, True),
        (
            "detect_clickbait_lexical",
            {"score": 0, "is_clickbait": False, "matches": [], "headline": "x"},
            False,
        ),
        (
            "detect_clickbait_incoherence",
            {
                "similarity": 0.12,
                "incoherent": True,
                "threshold": 0.3,
                "headline": "x",
                "content": "y",
            },
            True,
        ),
        # El tono no vota, tampoco suelto.
        ("analyze_sentiment", {"label": "neutral", "score": 0.7}, None),
    ],
)
def test_a_standalone_signal_is_wrapped_with_the_analysis_rule(name, data, vote):
    """El agente llama a veces a una señal sola, y su traza sólo trae el `data`.
    Para pintarla con la misma tarjeta que el análisis, el voto sale de la MISMA
    regla (`verdict`) y el rótulo, la dimensión y el tipo, de la misma ficha."""
    signal = orchestrator.signal_from(name, data)

    assert signal is not None
    assert signal == _build(
        _SPECS[name], SignalStatus.OK, language=ENGLISH, is_clickbait=vote, data=data
    )


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("get_nyt_news", {"result": []}),  # no es una señal
        ("analyze_headline", {"headline": "x"}),  # es un análisis entero
        ("detect_clickbait_lexical", {"inesperado": True}),  # forma rota
        ("detect_clickbait", None),
    ],
    ids=["news", "analysis", "broken_shape", "no_data"],
)
def test_what_is_not_a_signal_is_not_wrapped(name, data):
    """`None` y no una tarjeta a medias: la interfaz lo pinta en crudo, que es
    degradar, no afirmar un voto que nadie ha calculado."""
    assert orchestrator.signal_from(name, data) is None
