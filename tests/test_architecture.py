"""Las reglas de capas, sostenidas por un test en vez de por un comentario.

Las dos que se comprueban aquí eran ciertas y no estaban escritas en ningún
sitio, así que nada impedía romperlas. Un diagrama las ilustra pero no las
defiende: se queda desfasado en silencio, que es exactamente lo que le pasó a la
cabecera de ``docs/arquitectura.md``, afirmando durante meses que sus diagramas
eran Mermaid cuando eran SVG.

**Se parsea el árbol, no se hace grep.** Un ``# from backend.api import ...``
comentado no debe hacer fallar nada, y ``ast`` distingue código de prosa.

**Se miran también los imports dentro de funciones.** ``ast.walk`` recorre el
árbol entero, no sólo la cabecera del fichero: hay imports locales legítimos —
``orchestrator.preheat()`` tiene uno— y el día que alguien esconda uno dentro
de una función para esquivar la regla, esto lo ve igual.

Se descartó ``import-linter``, que es la herramienta hecha para esto y expresa el
apilado entero de forma declarativa. Para dos reglas traería una dependencia más
y un paso de CI más —el job de Python instala sólo ``requirements.txt``— mientras
que esto usa la biblioteca estándar y corre en el pytest que ya existe. Si algún
día hay cinco contratos de capas, se reconsidera.
"""

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"

# Las fachadas: saben que están sirviendo a alguien. El núcleo no debe conocerlas.
FACADES = ("backend.api", "backend.main")

# El núcleo se define por EXCLUSIÓN: todo `backend/` menos esto.
#
# Antes se enumeraban los paquetes incluidos —`analysis`, `integrations`,
# `core`—, y eso dejaba un agujero silencioso: un paquete nuevo quedaba fuera de
# la regla sin que nadie lo notara. `backend/agent/` llega con R13 y es
# exactamente el caso, porque el agente orquesta herramientas y la tentación de
# reutilizar lo que hay en `api/` es real (#137).
#
# Con la lista invertida, un paquete nuevo entra cubierto por defecto y sacarlo
# exige editar esta línea a mano — que es la decisión consciente que se quiere
# forzar. Mismo criterio que la otra prueba de este fichero, que lista
# excepciones en vez de detectores.
OUTSIDE_CORE = {"api", "main.py"}

# Únicos módulos de la capa NLP a los que se les permite leer configuración:
# `remote.py` necesita el token y el trabajo de `factory.py` ES leer settings.
# (`remote.py` se llamaba `client.py` hasta #108: la excepción va por NOMBRE de
# fichero, así que un renombrado tiene que traerla consigo o este test falla.)
#
# La lista es de EXCEPCIONES, no de detectores, y eso es deliberado: un detector
# nuevo queda cubierto sin tocar nada, y meter `settings` en un módulo nuevo
# obliga a editar esta línea a mano — que es la decisión consciente que se quiere
# forzar cuando llegue la parametrización de umbrales.
#
# Por paquete, desde #187: el cliente del modelo de lenguaje sigue la misma
# regla, y ahí sólo lee la configuración su factoría. El cliente de Ollama la
# recibe.
#
# Por RUTA dentro de `backend/`, desde #188: el agente tampoco la lee —recibe
# backend, servidores, prompt y cortes, y lo monta la API (#189)—, y sin
# ninguna excepción. Es la misma regla fuera de `integrations/`.
CONFIG_READERS = {
    "integrations/nlp": {"remote.py", "factory.py"},
    "integrations/llm": {"factory.py"},
    "agent": set(),
}

CONFIGURATION = "backend.config.settings"


def _imports(file: Path) -> set[str]:
    """Módulos que importa el fichero, en cualquier punto del árbol."""
    tree = ast.parse(file.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def _core_modules() -> list[Path]:
    """Todo módulo de ``backend/`` que no sea una fachada."""
    return [
        file
        for file in sorted(BACKEND.rglob("*.py"))
        if file.relative_to(BACKEND).parts[0] not in OUTSIDE_CORE
    ]


def test_the_core_does_not_import_from_the_facades():
    """El núcleo no sabe quién lo llama, y por eso puede tener dos fachadas.

    Si `analysis/` importara de `api/`, servir el mismo análisis por MCP dejaría
    de ser posible sin arrastrar FastAPI detrás.
    """
    modules = _core_modules()

    # Sin esto, un fallo del recorrido —una ruta mal puesta, un `parts[0]` que
    # deja de casar— convertiría la prueba en un `assert not []` que pasa
    # siempre. Vigila al vigilante.
    assert modules, "No se recorrió ningún módulo: la regla no comprueba nada."

    violations = [
        f"{file.relative_to(BACKEND)} importa {module}"
        for file in modules
        for module in _imports(file)
        if module.startswith(FACADES)
    ]

    assert not violations, "El núcleo importa de las fachadas:\n" + "\n".join(
        violations
    )


@pytest.mark.parametrize("package", sorted(CONFIG_READERS))
def test_they_receive_their_config_and_do_not_read_it(package):
    """Los detectores, los clientes de modelos y el agente se prueban sin montar
    nada.

    En cuanto uno lea `settings`, probarlo exige un entorno con las claves
    puestas y deja de poder usarse como biblioteca suelta.
    """
    files = sorted((BACKEND / package).glob("*.py"))

    # Una ruta mal escrita en la lista daría una carpeta vacía, y la prueba
    # pasaría sin comprobar nada.
    assert files, f"`backend/{package}/` no tiene módulos: la regla no comprueba nada."

    violations = [
        f"{package}/{file.name} importa {CONFIGURATION}"
        for file in files
        if file.name not in CONFIG_READERS[package]
        and any(module.startswith(CONFIGURATION) for module in _imports(file))
    ]

    assert not violations, (
        f"Un módulo de `{package}/` que no debería lee la configuración:\n"
        + "\n".join(violations)
        + "\n\nSi es deliberado, añádelo a CONFIG_READERS y explica por qué."
    )
