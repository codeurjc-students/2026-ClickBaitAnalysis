"""Tests del catálogo — `GET /tools`.

Ninguno abre un puerto. Se sustituye `catalog._http_client` por uno montado
sobre `ASGITransport` contra la app MCP real: el protocolo se habla entero
—handshake, `list_tools`— en el mismo proceso. Es el mismo truco de
`test_main.py`, y aquí es además necesario, porque el servidor arranca por
defecto en `stdio` y no hay nada escuchando en el puerto durante los tests.

**Por qué un gestor de contexto y no una fixture asíncrona.** El *lifespan* de
la app abre un ámbito de cancelación de anyio, y pytest-asyncio puede ejecutar
la fixture y el cuerpo del test en tareas distintas: al salir, anyio protesta
con «attempted to exit cancel scope in a different task». Abriéndolo dentro del
propio test, entrada y salida ocurren en la misma tarea.
"""

from contextlib import asynccontextmanager

import httpx
import pytest

from backend.api import catalog
from backend.api.schemas import ServerStatus
from backend.config.settings import settings
from backend.core.language import ENGLISH, SPANISH
from backend.core.mcp import session as mcp_session
from backend.integrations.nlp.model_cards import cards_in

# El Host debe llevar puerto: la protección anti DNS-rebinding de FastMCP acepta
# `127.0.0.1:*` y rechazaría con 421 un Host sin él.
_BASE = "http://127.0.0.1:8765"
_URL = f"{_BASE}/mcp"


@asynccontextmanager
async def in_process_server(monkeypatch, mcp):
    """Hace que el catálogo hable con la app MCP sin salir del proceso."""
    app = mcp.streamable_http_app()

    # El gestor de sesiones de FastMCP arranca en el lifespan de la app, y
    # ASGITransport no lo ejecuta: hay que entrarlo a mano o toda petición falla.
    async with app.router.lifespan_context(app):
        monkeypatch.setattr(
            mcp_session,
            "_http_client",
            lambda _timeout: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=_BASE
            ),
        )
        monkeypatch.setattr(settings, "mcp_servers", [_URL])
        yield


async def _catalog(monkeypatch, mcp):
    """Atajo: levanta el servidor en proceso y devuelve el catálogo."""
    async with in_process_server(monkeypatch, mcp):
        return await catalog.fetch_catalog()


async def _tools(monkeypatch, mcp):
    return {t.name: t for t in (await _catalog(monkeypatch, mcp)).tools}


# ----- Descubrimiento -----


@pytest.mark.asyncio
async def test_the_catalog_is_built_by_handshake(monkeypatch, mcp_server):
    result = await _catalog(monkeypatch, mcp_server)

    assert len(result.servers) == 1
    server = result.servers[0]
    assert server.status == ServerStatus.OK
    # El nombre lo declara el propio servidor en el handshake, no la config.
    assert server.name == "tfg-mcp-server"
    # 14, las de `main.py`: hasta #269 la fixture se dejaba `analyze_headline`,
    # y aquí ponía 13.
    assert server.tool_count == len(result.tools) == 14
    assert not result.degraded


@pytest.mark.asyncio
async def test_each_tool_has_name_description_and_schema(monkeypatch, mcp_server):
    # El esquema de parámetros viaja crudo, con sus restricciones.
    tools = await _tools(monkeypatch, mcp_server)

    lexical = tools["detect_clickbait_lexical"]
    assert lexical.description
    assert "headline" in lexical.input_schema["properties"]
    assert lexical.server == "tfg-mcp-server"


# ----- Categoría y procedencia  -----


@pytest.mark.asyncio
async def test_tools_declare_category_and_provenance(monkeypatch, mcp_server):
    tools = await _tools(monkeypatch, mcp_server)

    assert tools["get_nyt_news"].category == "Fuentes de contenido"
    assert tools["get_nyt_news"].integration == "nyt"
    assert tools["detect_clickbait_lexical"].category == "Señales de análisis"
    assert tools["detect_clickbait_lexical"].integration == "nlp"


@pytest.mark.asyncio
async def test_the_category_is_not_derived_from_the_package(monkeypatch, mcp_server):
    # `describe_models` vive en nlp/ pero es una utilidad: describe modelos, no
    # analiza nada. Es el caso que obliga a declarar la categoría a mano.
    tools = await _tools(monkeypatch, mcp_server)

    assert tools["describe_models"].integration == "nlp"
    assert tools["describe_models"].category == "Utilidades"


@pytest.mark.asyncio
async def test_a_core_tool_has_no_integration(monkeypatch, mcp_server):
    # health_check vive en core/ y no envuelve ninguna fuente externa.
    tools = await _tools(monkeypatch, mcp_server)

    assert tools["health_check"].category == "Utilidades"
    assert tools["health_check"].integration is None


# ----- Fichas de modelo -----


@pytest.mark.asyncio
async def test_signals_bring_their_model_card(monkeypatch, mcp_server):
    tools = await _tools(monkeypatch, mcp_server)

    cards = cards_in(ENGLISH)

    # Una sola, la inglesa: el léxico no analiza español (#230).
    [card] = tools["detect_clickbait_lexical"].model_cards
    assert card.language == ENGLISH
    assert card.type.value == "interpretable"
    assert card.dimension.value == "form"
    # Los límites medidos son lo que evita que el catálogo prometa de más.
    assert any("0.498" in limit for limit in card.limitations)

    # El nombre y la tarea viajan desde #128, y se comparan contra la ficha en
    # vez de contra una cadena escrita aquí: así renombrar una señal en
    # `model_cards.py` no puede desalinear el test de lo que se publica.
    assert card.name == cards["detect_clickbait_lexical"]["name"]
    assert card.task == cards["detect_clickbait_lexical"]["task"]
    # Sin ellos la pantalla sólo podía titular «detect_clickbait_lexical», que es
    # justo lo que `ToolModelCard` dice en su docstring que quiere evitar.
    assert "detect_clickbait_lexical" not in card.name


@pytest.mark.asyncio
async def test_the_catalog_does_not_publish_operation_notes(monkeypatch, mcp_server):
    """#211: las fichas separan lo que una señal no sabe hacer, que es público
    (R3.9), de cómo se instala o se sirve, que es de quien la opera. El
    catálogo es una de las puertas por las que sale una ficha (#116), y la
    pantalla de Sistema lo pinta tal cual."""
    tools = await _tools(monkeypatch, mcp_server)
    notes = {note for card in cards_in(ENGLISH).values() for note in card["operation"]}
    assert notes  # si no, el test no comprobaría nada

    for name, tool in tools.items():
        for card in tool.model_cards:
            assert notes.isdisjoint(card.limitations), name


@pytest.mark.asyncio
async def test_a_null_model_id_is_information_and_travels(monkeypatch, mcp_server):
    """`model_id` es `None` en el léxico y el lineal, y ese None se publica.

    Dice que la señal NO es un modelo descargable sino código propio y
    auditable, que bajo R3.9 es más divulgador que esconderlo. El dedicado sí
    trae su identificador de HuggingFace.
    """
    tools = await _tools(monkeypatch, mcp_server)

    [lexical] = tools["detect_clickbait_lexical"].model_cards
    # Una ficha por idioma: la dedicada tiene modelo en español desde #242.
    dedicated = {card.language: card for card in tools["detect_clickbait"].model_cards}

    assert lexical.model_id is None
    assert (
        dedicated[ENGLISH].model_id == cards_in(ENGLISH)["detect_clickbait"]["model_id"]
    )
    assert (
        dedicated[SPANISH].model_id == cards_in(SPANISH)["detect_clickbait"]["model_id"]
    )


@pytest.mark.asyncio
async def test_the_catalog_publishes_the_card_revision(monkeypatch, mcp_server):
    """#234: el commit de los pesos sale también por el catálogo REST, que
    construye su ficha campo a campo: si `catalog.py` no lo copiara, llegaría
    `null` sin que nada fallara, y la pantalla de Sistema no lo enseñaría."""
    tools = await _tools(monkeypatch, mcp_server)

    published = [
        (name, card) for name, tool in tools.items() for card in tool.model_cards
    ]
    # Si ninguna trae revisión, el test no comprobaría nada.
    assert any(card.revision for _, card in published)
    for name, card in published:
        declared = cards_in(card.language)[name]
        assert card.revision == declared["revision"], (name, card.language)


@pytest.mark.asyncio
async def test_only_signals_bring_a_card(monkeypatch, mcp_server):
    tools = await _tools(monkeypatch, mcp_server)

    with_card = {n for n, t in tools.items() if t.model_cards}
    signals = {n for n, t in tools.items() if t.category == "Señales de análisis"}

    # La categoría predice si hay ficha: no es casualidad, es el criterio.
    assert with_card == signals


# ----- Degradación  -----


@pytest.mark.asyncio
async def test_no_configured_servers_is_not_degradation(monkeypatch):
    """Cero servidores da catálogo vacío pero NO degradado, y es lo correcto.

    `gather()` sin corrutinas devuelve `[]`, el bucle no se ejecuta y `any([])`
    es False. Pero lo que importa es la semántica: `degraded` significa «algo
    declarado no responde», y sin nada declarado no ha fallado nada. Esto es una
    **mala configuración**, no una degradación.

    La distinción vale la pena porque el contrato permite separar las dos formas
    de acabar sin herramientas: `servers` vacío es que no hay nada configurado;
    `servers` con entradas `unreachable` es que está declarado y no responde. Si
    la lista vacía marcara `degraded`, ambas colapsarían en una y la interfaz no
    podría decir cuál de las dos está pasando.
    """
    monkeypatch.setattr(settings, "mcp_servers", [])

    result = await catalog.fetch_catalog()

    assert result.servers == []
    assert result.tools == []
    assert not result.degraded


@pytest.mark.asyncio
async def test_a_down_server_does_not_break_the_response(monkeypatch, mcp_server):
    monkeypatch.setattr(settings, "mcp_servers", ["http://127.0.0.1:1/mcp"])
    monkeypatch.setattr(settings, "mcp_timeout", 1.0)

    result = await catalog.fetch_catalog()

    assert result.degraded
    server = result.servers[0]
    assert server.status == ServerStatus.UNREACHABLE
    # El motivo, y legible: hasta #164 era el texto del grupo que envuelve el
    # error —«unhandled errors in a TaskGroup»—, que no decía nada.
    assert server.detail == "ConnectError"
    assert server.tool_count == 0
    # Lo importante: hay respuesta, no una excepción.
    assert result.tools == []


@pytest.mark.asyncio
async def test_the_catalog_card_is_that_of_the_model_THAT_RUNS(monkeypatch, mcp_server):
    """Si se configura otro modelo, esta pantalla tiene que decir ése (#119).

    Es la divergencia que cerró #116, y se puede reabrir por esta puerta: el
    catálogo construía la ficha leyendo el índice declarado, así que con un
    modelo puesto por configuración la pantalla de Sistema habría dicho uno
    mientras `describe_models` decía otro — los dos «correctos» según su fuente,
    y ninguna forma de notarlo salvo comparándolos a mano.

    Y las medidas del anterior no viajan: eran suyas.
    """
    monkeypatch.setattr(settings, "nlp_models", {"detect_clickbait": "otra/cosa"})

    tools = await _tools(monkeypatch, mcp_server)
    # `nlp_models` es la configuración del inglés: la ficha española no cambia.
    dedicated = {card.language: card for card in tools["detect_clickbait"].model_cards}[
        ENGLISH
    ]

    assert dedicated.model_id == "otra/cosa"
    assert len(dedicated.limitations) == 1
    assert "SIN EVALUAR" in dedicated.limitations[0]
    # Lo que describe a la señal y no al modelo se conserva: el hueco no cambia.
    assert dedicated.dimension == cards_in(ENGLISH)["detect_clickbait"]["dimension"]


@pytest.mark.asyncio
async def test_a_signal_brings_one_card_per_language(monkeypatch, mcp_server):
    """#230: con un modelo en español puesto por configuración, la señal lo
    analiza, y Sistema enseña sus dos fichas: la inglesa, como siempre, y la
    española, «sin evaluar». Por la misma regla que la puerta y que
    `describe_models`."""
    monkeypatch.setattr(
        settings, "nlp_models_es", {"detect_clickbait": "prueba/multilingue"}
    )

    tools = await _tools(monkeypatch, mcp_server)
    english, spanish = tools["detect_clickbait"].model_cards

    assert (english.language, spanish.language) == (ENGLISH, "es")
    assert english.model_id == cards_in(ENGLISH)["detect_clickbait"]["model_id"]
    assert spanish.model_id == "prueba/multilingue"
    assert "SIN EVALUAR" in spanish.limitations[0]
    assert len(tools["detect_clickbait_lexical"].model_cards) == 1
