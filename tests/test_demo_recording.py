"""La grabación de la demostración sigue siendo la de la guía (#265).

El plan B de la defensa reproduce `backend/integrations/llm/recordings/
demostracion.json`, la conversación del paso 6 de `docs/demostracion.md`
grabada con el 27B. El reproductor sólo narra lo grabado si el último turno del
usuario es una consulta grabada y si el prompt de sistema es, letra a letra, el
de la grabación (`recorded.py`). Las dos cosas pueden dejar de cumplirse sin que
nada falle hasta la sala:

- la guía dice qué se pega en el paso 6: si se cambia una pregunta, la grabada
  ya no se encuentra, y el asistente contesta que no está grabada;
- y si se toca el prompt en uso, o cambia el de por defecto, el reproductor se
  niega a narrar.

Lo que no se comprueba aquí son los resultados de las herramientas, que piden
los modelos: eso lo hace `spikes/grabar_demostracion.py --reproducir`, también
la víspera de la defensa.

Prueba el repositorio en sí, no un módulo, como `test_form_examples.py`.
"""

import re
from pathlib import Path

from pydantic import TypeAdapter

from backend.agent import prompts
from backend.config.settings import Settings
from backend.integrations.llm.recorded import FOLDER, Recording

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "demostracion.md"
RECORDING = FOLDER / "demostracion.json"

# La misma marca con la que las lee `spikes/grabar_demostracion.py` al grabar.
MARKER = "Las tres preguntas del paso 6:"


def _recording() -> Recording:
    return TypeAdapter(Recording).validate_json(RECORDING.read_bytes())


def _guide_questions() -> list[str]:
    """Los tres bloques `text` que siguen a la marca, tal cual."""
    text = GUIDE.read_text(encoding="utf-8")
    assert text.count(MARKER) == 1, f"La guía tiene que llevar una vez «{MARKER}»."
    after = text.split(MARKER, 1)[1]
    return re.findall(r"```text\n(.*?)\n```", after, re.DOTALL)[:3]


def test_the_recording_can_be_read():
    """Si no, el asistente saldría como no disponible (`model_missing`)."""
    _recording()


def test_its_queries_are_the_three_questions_of_step_6():
    queries = [turn["query"] for turn in _recording()["turns"]]
    assert queries == _guide_questions()


def test_its_prompt_is_the_default_one_and_has_not_changed():
    """El de por defecto, y no el del `.env` de quien ejecuta la prueba:
    `compose.yaml` no fija `LLM_PROMPT`, así que la API sirve ése."""
    prompt = _recording()["prompt"]
    assert prompt["name"] == Settings.model_fields["llm_prompt"].default
    assert prompt["text"] == prompts.load(prompt["name"])
