"""Los ejemplos del formulario de Analizar dan lo que dicen sus etiquetas (#282).

El botón «caso ambiguo» rellenaba un titular que dejó de ser ambiguo el 25 de
agosto (#109), nueve días antes de que se creara el botón (#127), y nadie lo vio
hasta preparar la demostración: nada comprobaba que un ejemplo diera lo que
promete.

Comprobarlo del todo pide los modelos, y el CI no los carga. Por eso va en dos
mitades. `spikes/ejemplos_formulario.py` pasa cada botón por `analyze()` con los
modelos y graba lo que dio en `spikes/ejemplos_formulario/medida.json`. Aquí se
juzga sin ellos: el idioma, el léxico, el lineal y la regla del veredicto se
ejecutan DE VERDAD, porque no necesitan modelo, y de la medida se toma sólo lo
que respondieron los modelos opacos, la dedicada y el tono.

Falla pidiendo volver a medir cuando la medida deja de valer: si se cambia un
botón, o si la ficha de un modelo medido pasa a otro modelo o a otra revisión,
que es lo que pasó en #115. Y falla cuando lo que da el sistema ya no es lo que
promete la etiqueta.

Prueba el repositorio en sí, no un módulo, como `test_documentation.py`.
"""

import json
import re
from pathlib import Path

import pytest

from backend.analysis import orchestrator
from backend.analysis.domain import AnalyzeRequest, OverallVerdict
from backend.config.settings import settings
from backend.core.language import ENGLISH, SPANISH
from backend.core.models import ToolResult
from backend.integrations.nlp import dedicated
from backend.integrations.nlp.model_cards import declared_card

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "frontend" / "src" / "app" / "analysis" / "analysis-page.html"
MEASUREMENT = ROOT / "spikes" / "ejemplos_formulario" / "medida.json"

# Un botón de ejemplo: `(click)="useExample('…')"` y, dentro, su etiqueta. Es la
# misma expresión que usa el guion, escrita aparte a propósito: si las dos
# lecturas de la plantilla divergieran, la primera prueba lo diría.
BUTTON = re.compile(
    r"""\(click\)="useExample\('(?P<titular>(?:[^'\\]|\\.)*)'\)"\s*>"""
    r"""\s*(?P<etiqueta>[^<]+?)\s*</button>"""
)

# Lo que promete cada etiqueta. Vive sólo aquí: el guion mide, no juzga.
PROMISED_VERDICT = {
    "clickbait claro": OverallVerdict.STYLISTIC_CLICKBAIT,
    "titular factual": OverallVerdict.FACTUAL,
    "caso ambiguo": OverallVerdict.AMBIGUOUS,
}

# Este botón no promete un veredicto concreto: existe para enseñar que un
# titular en español se reconoce como tal y recibe alguno (#234).
IN_SPANISH = "en español"

MEASURE_AGAIN = (
    "La medida grabada ya no vale. Lanza `.venv/bin/python "
    "spikes/ejemplos_formulario.py`, que carga los modelos, y commitea "
    "`spikes/ejemplos_formulario/medida.json`."
)

# La dedicada traduce la etiqueta del modelo a la del contrato, y la medida
# guarda la del contrato. Se deshace aquí para que el doble responda como el
# modelo y la traducción de verdad se ejecute.
MODEL_LABEL = {
    contract_label: model_label
    for model_label, contract_label in dedicated.LABELS.items()
}


def _buttons() -> list[tuple[str, str]]:
    """Etiqueta y titular de cada botón de ejemplo, en el orden de la plantilla."""
    return [
        (button["etiqueta"], button["titular"].replace("\\'", "'"))
        for button in BUTTON.finditer(TEMPLATE.read_text(encoding="utf-8"))
    ]


def _measurement() -> dict:
    return json.loads(MEASUREMENT.read_text(encoding="utf-8"))


class _RecordedModels:
    """Backend NLP que responde lo que la medida grabó de cada modelo.

    Despacha por titular Y por modelo, como el de verdad: lo que se le pida de
    un modelo que no se midió no tiene respuesta, y se apunta en `unmeasured`
    en vez de inventarla.
    """

    def __init__(self, examples: list[dict]) -> None:
        self._recorded: dict[tuple[str, str], tuple[str, dict]] = {}
        for example in examples:
            analysis = example["analysis"]
            for signal in analysis["signals"]:
                if signal["status"] != "ok":
                    continue
                card = declared_card(signal["name"], signal["data"]["language"])
                if card is None or card["model_id"] is None:
                    continue  # el léxico y el lineal se ejecutan de verdad
                key = (analysis["headline"], card["model_id"])
                self._recorded[key] = (signal["name"], signal["data"])
        self.unmeasured: list[tuple[str, str]] = []

    async def classify(self, text: str, model: str) -> ToolResult:
        if (text, model) not in self._recorded:
            self.unmeasured.append((text, model))
            return ToolResult.fail("no hay medida de este modelo")
        signal, data = self._recorded[(text, model)]
        label = data["label"]
        if signal == "detect_clickbait":
            label = MODEL_LABEL[label]
        return ToolResult.ok({"label": label, "score": data["score"]})

    async def zero_shot(self, text: str, model: str, labels: list[str]) -> ToolResult:
        # La medida es de las fichas, y ninguna llama así a su modelo.
        self.unmeasured.append((text, model))
        return ToolResult.fail("no hay medida de este modelo")


@pytest.fixture(autouse=True)
def _with_the_card_settings(monkeypatch):
    """Los modelos y umbrales de las fichas, diga lo que diga el `.env` de quien
    lanza la suite: son los que se midieron, y los que se sirven."""
    monkeypatch.setattr(settings, "nlp_models", {})
    monkeypatch.setattr(settings, "nlp_models_es", {})
    monkeypatch.setattr(settings, "nlp_thresholds", {})
    monkeypatch.setattr(settings, "nlp_thresholds_es", {})
    monkeypatch.setattr(settings, "nlp_linear_top_cues", None)


def test_each_example_button_has_its_promise():
    # También es lo que impide que las demás pasen sin comprobar nada: si la
    # plantilla cambiara de forma y la expresión no encontrara los botones,
    # esto no daría las cuatro etiquetas.
    labels = [label for label, _ in _buttons()]

    assert sorted(labels) == sorted([*PROMISED_VERDICT, IN_SPANISH])


def test_the_template_buttons_are_the_measured_ones():
    measured_models = [
        (example["label"], example["analysis"]["headline"])
        for example in _measurement()["ejemplos"]
    ]

    assert _buttons() == measured_models, MEASURE_AGAIN


def test_the_measurement_is_from_the_card_models():
    conditions = _measurement()["condiciones"]
    measured_models = {
        (model["signal"], model["language"]): (model["model_id"], model["revision"])
        for model in conditions["modelos"]
    }

    assert conditions["ajustes"] == {}, MEASURE_AGAIN
    # Que no pase sin comparar nada: la dedicada, en los dos idiomas.
    assert {("detect_clickbait", ENGLISH), ("detect_clickbait", SPANISH)} <= set(
        measured_models
    )
    for (signal, language), measured in measured_models.items():
        card = declared_card(signal, language)
        assert card is not None, MEASURE_AGAIN
        assert (card["model_id"], card["revision"]) == measured, MEASURE_AGAIN


@pytest.mark.asyncio
@pytest.mark.parametrize("label", [*PROMISED_VERDICT, IN_SPANISH])
async def test_each_example_gives_what_its_label_promises(label, monkeypatch):
    examples = _measurement()["ejemplos"]
    recorded = next(
        (example["analysis"] for example in examples if example["label"] == label),
        None,
    )
    assert recorded is not None, f"No hay medida de «{label}». {MEASURE_AGAIN}"
    models = _RecordedModels(examples)
    monkeypatch.setattr(orchestrator, "get_nlp_backend", lambda: models)

    analysis = await orchestrator.analyze(AnalyzeRequest(headline=recorded["headline"]))

    assert models.unmeasured == [], MEASURE_AGAIN
    # Lo que aquí se ejecuta de verdad sigue votando como cuando se midió. Si
    # no, la medida describe otro sistema, aunque el veredicto coincidiera.
    votes = {signal.name: signal.is_clickbait for signal in analysis.signals}
    recorded_ones = {
        signal["name"]: signal["is_clickbait"] for signal in recorded["signals"]
    }
    assert votes == recorded_ones, MEASURE_AGAIN

    if label == IN_SPANISH:
        assert analysis.language == SPANISH
        assert analysis.verdict != OverallVerdict.NO_DATA
    else:
        assert analysis.verdict == PROMISED_VERDICT[label]
