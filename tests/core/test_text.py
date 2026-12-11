"""`OptionalText`: la ausencia escrita como texto es ausencia (#197).

El modelo del agente llamó a `analyze_headline` con `content="None"` —la cadena,
no la ausencia—, la herramienta lo tomó como el cuerpo de la noticia, y el
veredicto salió `deceptive`.
"""

import pytest
from pydantic import BaseModel

from backend.core.text import OptionalText


class _WithText(BaseModel):
    text: OptionalText = None


@pytest.mark.parametrize(
    "absent",
    [None, "", "   ", "\n\t", "None", "none", "NONE", " None ", "null", "Null"],
)
def test_absence_written_as_text_is_absence(absent):
    assert _WithText(text=absent).text is None


@pytest.mark.parametrize(
    "present",
    [
        "None of Us Knew",
        "Nonetheless, markets rallied",
        "A small trial found modest effects in mice",
        "nullify",
    ],
)
def test_a_text_that_starts_the_same_is_still_text(present):
    """Sólo la palabra sola: un titular o un cuerpo que la contienen son texto."""
    assert _WithText(text=present).text == present


def test_the_schema_does_not_change():
    """Ni el contrato REST ni lo que lee el modelo cambian: sigue siendo texto o
    nada. El tipo corrige lo que llega, no lo que se pide."""
    schema = _WithText.model_json_schema()["properties"]["text"]
    assert schema["anyOf"] == [{"type": "string"}, {"type": "null"}]
