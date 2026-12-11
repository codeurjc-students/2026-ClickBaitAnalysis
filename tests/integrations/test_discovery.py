"""Tests del descubrimiento automático de integraciones.

El test central es `test_a_new_package_appears_without_touching_main`: crea una
integración de mentira en un directorio temporal y comprueba que aparece sola.

El truco para no ensuciar el repositorio es extender `__path__` del paquete
`backend.integrations`: Python usa esa lista para localizar submódulos, así que
añadirle un directorio temporal hace que el import funcione de verdad, sin
copiar ficheros dentro del proyecto.
"""

import asyncio
import sys

import pytest
from mcp.server.fastmcp import FastMCP
from structlog.testing import capture_logs

from backend import integrations
from backend.integrations import discovery

REAL_INTEGRATIONS = ("gnews", "guardian", "newsdata", "nlp", "nyt", "weather")
# Integraciones que el sistema consume por dentro y que no publican herramientas.
INTEGRATIONS_WITHOUT_TOOLS = ("llm",)

_TOOL_OK = """
def register(mcp):
    @mcp.tool()
    async def tool_de_prueba(texto: str) -> str:
        '''Una tool de prueba.'''
        return texto
"""

_TOOL_THAT_BLOWS_UP = """
def register(mcp):
    raise RuntimeError("esta integración está rota")
"""

_WITHOUT_REGISTER = """
CONSTANTE = 1
"""


@pytest.fixture
def fake_integration(tmp_path, monkeypatch):
    """Crea un paquete de integración temporal y lo hace descubrible."""
    created: list[str] = []

    def create(name: str, body: str | None = _TOOL_OK):
        package = tmp_path / name
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        # `None`: un paquete sin módulo `tool`.
        if body is not None:
            (package / "tool.py").write_text(body, encoding="utf-8")
        created.append(name)
        # `__path__` es la lista donde Python busca submódulos del paquete:
        # ampliarla hace que `backend.integrations.<nombre>` sea importable.
        monkeypatch.setattr(
            integrations, "__path__", [*integrations.__path__, str(tmp_path)]
        )
        return name

    yield create

    # Los módulos importados quedan cacheados en sys.modules y contaminarían
    # otros tests, así que se retiran.
    for name in created:
        for key in list(sys.modules):
            if key.startswith(f"backend.integrations.{name}"):
                del sys.modules[key]


def test_discovers_the_real_integrations():
    result = discovery.discover_and_register(FastMCP("test"))

    assert result.registered == REAL_INTEGRATIONS
    assert result.without_tools == INTEGRATIONS_WITHOUT_TOOLS
    assert not result.failed
    assert not result.degraded


def test_the_order_is_deterministic():
    # El catálogo y varios tests dependen de él; el orden del sistema de
    # ficheros no está garantizado, así que se ordena explícitamente.
    first = discovery.discover_and_register(FastMCP("a")).registered
    second = discovery.discover_and_register(FastMCP("b")).registered

    assert first == second == tuple(sorted(first))


def test_really_registers_the_tools():
    mcp = FastMCP("test")
    discovery.discover_and_register(mcp)

    names = {t.name for t in asyncio.run(mcp.list_tools())}
    # Una de cada integración, para comprobar que no se queda a medias.
    assert names >= {
        "get_guardian_news",
        "get_nyt_news",
        "get_forecast",
        "detect_clickbait_lexical",
    }


def test_health_is_not_an_integration():
    result = discovery.discover_and_register(FastMCP("test"))

    assert "health" not in result.registered


# ----- Añadir una integración sin tocar código existente -----


def test_a_new_package_appears_without_touching_main(fake_integration):
    fake_integration("integracion_nueva")
    mcp = FastMCP("test")

    result = discovery.discover_and_register(mcp)

    assert "integracion_nueva" in result.registered
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert "tool_de_prueba" in names
    # Y las de siempre siguen ahí.
    assert set(REAL_INTEGRATIONS) <= set(result.registered)


# ----- Aislamiento de fallos -----


def test_an_integration_that_blows_up_does_not_bring_down_the_rest(fake_integration):
    fake_integration("integracion_rota", _TOOL_THAT_BLOWS_UP)

    result = discovery.discover_and_register(FastMCP("test"))

    assert "integracion_rota" in result.failed
    assert "RuntimeError" in result.failed["integracion_rota"]
    assert result.degraded
    # Las otras cuatro se registran igualmente. Un paquete roto
    # no puede dejar al sistema sin las herramientas restantes.
    assert set(REAL_INTEGRATIONS) <= set(result.registered)


def test_an_integration_that_blows_up_leaves_its_traceback(fake_integration):
    """R10.2 (#292): el fallo no se propaga, para no tumbar a las demás, así que
    su traza sólo puede quedar en el registro. Hasta #292 quedaba el mensaje,
    que no dice en qué línea del `register` falló."""
    fake_integration("integracion_rota", _TOOL_THAT_BLOWS_UP)

    with capture_logs() as logged:
        discovery.discover_and_register(FastMCP("test"))

    failure = next(line for line in logged if line["event"] == "integracion.fallo")
    assert "Traceback (most recent call last)" in failure.get("traza", "")
    assert "RuntimeError" in failure.get("traza", "")


def test_a_package_without_register_is_skipped_without_breaking(fake_integration):
    fake_integration("paquete_de_apoyo", _WITHOUT_REGISTER)

    result = discovery.discover_and_register(FastMCP("test"))

    assert "paquete_de_apoyo" in result.failed
    assert "paquete_de_apoyo" not in result.registered
    assert set(REAL_INTEGRATIONS) <= set(result.registered)


def test_a_package_without_a_tool_module_is_not_a_failure(fake_integration):
    """No publicar herramientas no es estar roto (#187).

    `llm/` es una integración —envuelve el servidor de modelos— que el sistema
    consume por dentro: la usa el agente y no se ofrece al catálogo. Antes caía
    en `failed`, y el servidor MCP la habría anunciado como integración rota en
    cada arranque, que es justo el aviso que sirve para ver un sistema
    degradado. Un `tool.py` que existe y falla sigue siendo un fallo (el test
    de arriba).
    """
    fake_integration("sin_herramientas", None)

    result = discovery.discover_and_register(FastMCP("test"))

    assert "sin_herramientas" in result.without_tools
    assert "sin_herramientas" not in result.failed
    assert "sin_herramientas" not in result.registered
    assert not result.degraded
