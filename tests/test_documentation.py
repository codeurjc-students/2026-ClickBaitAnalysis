"""Lo que las guías del repositorio tienen que decir de la configuración (#251).

`docs/ejecucion.md` lista cada ajuste de `settings` con su valor por defecto,
y una tabla así caduca sin avisar: #235 añadió dos claves, y #93, #159 y #230,
otros ajustes. Igual `.env.example`. Aquí se comprueba contra `Settings`, que
es la única fuente: si un campo nuevo no está en la guía, o la guía nombra uno
que ya no existe, falla.

Prueba el repositorio en sí, no un módulo, como `test_architecture.py` y
`test_compose.py`.
"""

import re
from pathlib import Path
from urllib.parse import unquote

from backend.config.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
EXECUTION_GUIDE = ROOT / "docs" / "ejecucion.md"
ENV_EXAMPLE = ROOT / ".env.example"

# Una variable de entorno escrita como código: `NLP_MODELS`, `HF_TOKEN`.
VARIABLE_IN_GUIDE = re.compile(r"`([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)`")


def _settings_variables() -> set[str]:
    # pydantic-settings lee cada campo de la variable con su nombre, sin
    # distinguir mayúsculas: `nlp_models` sale de `NLP_MODELS`.
    return {field.upper() for field in Settings.model_fields}


def test_the_execution_guide_names_each_setting():
    named = set(VARIABLE_IN_GUIDE.findall(EXECUTION_GUIDE.read_text(encoding="utf-8")))

    assert sorted(_settings_variables() - named) == []


def test_the_execution_guide_names_no_settings_that_do_not_exist():
    named = set(VARIABLE_IN_GUIDE.findall(EXECUTION_GUIDE.read_text(encoding="utf-8")))

    assert sorted(named - _settings_variables()) == []


def test_env_example_only_has_settings_that_exist():
    variables = {
        line.split("=", 1)[0].strip()
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }

    assert variables, "no se leyó ninguna variable de .env.example"
    assert sorted(variables - _settings_variables()) == []


# --- Los enlaces de la documentación (#302) ---------------------------------
#
# Al pasar el README a `docs/diario.md` se reescribieron sus 130 enlaces
# relativos, y el README nuevo y los documentos de `docs/` enlazan entre sí y
# a secciones concretas. Un fichero que se renombra o un título que cambia
# dejan el enlace roto sin que nada falle: aquí se comprueba que cada enlace
# relativo lleva a un fichero que existe y, si lleva ancla, a un título que
# existe, con la regla con la que GitHub hace las anclas.

DOCUMENTS = [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]
LINK = re.compile(r"\]\(([^)\s]+)\)")
EXTERNAL = re.compile(r"(https?:|mailto:)")
INLINE_CODE = re.compile(r"`[^`]*`")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def _outside_code(text: str) -> list[str]:
    """Las líneas del texto que no están en un bloque de código."""
    lines = []
    in_code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            lines.append(line)
    return lines


def _links(document: Path) -> list[str]:
    text = document.read_text(encoding="utf-8")
    return [
        destination
        for line in _outside_code(text)
        for destination in LINK.findall(INLINE_CODE.sub("", line))
        if not EXTERNAL.match(destination)
    ]


def _anchor(title: str) -> str:
    """El ancla que GitHub da a un título: el texto que se ve, en minúsculas,
    sin signos (salvo el guion y el guion bajo) y con un guion por espacio."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
    text = text.replace("`", "").replace("*", "").lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _anchors(document: Path) -> set[str]:
    """Las anclas de los títulos de un documento, con el sufijo `-1`, `-2`…
    que GitHub añade a los repetidos."""
    seen: dict[str, int] = {}
    anchors = set()
    for line in _outside_code(document.read_text(encoding="utf-8")):
        title = HEADING.match(line)
        if not title:
            continue
        base = _anchor(title.group(2))
        repetitions = seen.get(base, 0)
        anchors.add(base if repetitions == 0 else f"{base}-{repetitions}")
        seen[base] = repetitions + 1
    return anchors


def test_there_are_links_to_check():
    # Que la expresión regular siga encontrando algo: sin esto, las dos de
    # abajo pasarían igual con una que no encontrara nada.
    assert sum(len(_links(document)) for document in DOCUMENTS) > 100


def test_each_relative_link_leads_to_an_existing_file():
    broken = [
        f"{document.relative_to(ROOT)}: {destination}"
        for document in DOCUMENTS
        for destination in _links(document)
        if not destination.startswith("#")
        and not (document.parent / unquote(destination.partition("#")[0])).exists()
    ]

    assert broken == []


def test_each_anchor_leads_to_an_existing_heading():
    broken = []
    for document in DOCUMENTS:
        for destination in _links(document):
            path, hash_mark, anchor = destination.partition("#")
            if not hash_mark:
                continue
            target = (document.parent / unquote(path)) if path else document
            if target.suffix != ".md" or not target.is_file():
                continue
            if unquote(anchor) not in _anchors(target):
                broken.append(f"{document.relative_to(ROOT)}: {destination}")

    assert broken == []
