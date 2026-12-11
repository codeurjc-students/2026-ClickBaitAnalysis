"""Tests del contrato de retorno de las tools MCP.

Este fichero cubre un hueco que se destapó al cambiar el contrato: los tests
existentes prueban la **capa cliente** (`lexical.detect`, `HFClient`…), que
devuelve `ToolResult`, pero nadie comprobaba cómo traduce eso la tool al
protocolo. Por eso el cambio de «devolver el error» a «lanzarlo» pasó sin que
fallara un solo test.

Se habla el protocolo real contra la app en el mismo proceso, con
`ASGITransport`. Se usan sólo tools locales y deterministas: nada de red.
"""

import json
from contextlib import asynccontextmanager

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

_BASE = "http://127.0.0.1:8765"

# Las que devuelven prosa formateada para leer, no datos: su esquema envuelto
# en `result` es correcto, no una carencia.
TEXT_TOOLS = {"get_alerts", "get_forecast"}


@asynccontextmanager
async def session(mcp):
    """Abre una sesión MCP contra la app, sin abrir puertos."""
    app = mcp.streamable_http_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=_BASE
        ) as http_client,
        streamable_http_client(f"{_BASE}/mcp", http_client=http_client) as (r, w, _),
        ClientSession(r, w) as s,
    ):
        await s.initialize()
        yield s


@pytest.mark.asyncio
async def test_all_tools_publish_their_output_schema(mcp_server):
    """Sin tipo declarado, MCP no publica `outputSchema` y el consumidor queda a
    ciegas: se comprobó que `-> dict` a secas lo deja en None."""
    async with session(mcp_server) as s:
        without_schema = [
            t.name for t in (await s.list_tools()).tools if not t.outputSchema
        ]

    assert without_schema == []


@pytest.mark.asyncio
async def test_all_tools_declare_they_only_read():
    """#269: ninguna herramienta modifica nada —traen noticias o analizan un
    titular—, y cada una lo declara con `readOnlyHint`. Sin la anotación, MCP
    manda al cliente suponer lo contrario: que puede modificar, y además
    destruir (`destructiveHint` vale `true` por defecto). Es una pista para el
    cliente, no una garantía: por sí sola no protege nada.

    Con el `mcp` de `main.py`, el objeto que se sirve (#188), y no con una
    réplica: que estén las 14 lo asegura `analyze_headline`, la que no viene
    del descubrimiento de integraciones."""
    from backend.main import mcp

    tools = await mcp.list_tools()

    assert "analyze_headline" in {tool.name for tool in tools}
    undeclared = [
        tool.name
        for tool in tools
        if not (tool.annotations and tool.annotations.readOnlyHint)
    ]
    assert undeclared == []


@pytest.mark.asyncio
async def test_data_tools_describe_their_fields(mcp_server):
    """Las que devuelven datos declaran sus campos; las de texto los envuelven.

    Un esquema con una sola propiedad `result` significa que la salida no es un
    objeto —una lista o una cadena— y MCP la envuelve. Correcto para las de
    texto; sospechoso para una señal de análisis, que sí tiene estructura.
    """
    async with session(mcp_server) as s:
        tools = {t.name: t for t in (await s.list_tools()).tools}

    lexical = tools["detect_clickbait_lexical"]
    assert set(lexical.outputSchema["properties"]) == {
        "score",
        "is_clickbait",
        "threshold",  # desde #93, como el de la incoherencia
        "matches",
        "headline",
        "language",  # desde #230, en qué idioma se analizó
    }

    # Las de texto sí van envueltas, y es lo esperado.
    for name in TEXT_TOOLS:
        assert list(tools[name].outputSchema["properties"]) == ["result"]


@pytest.mark.asyncio
async def test_a_list_declares_the_type_of_its_elements(mcp_server):
    # Envuelta en `result` por no ser objeto, pero con el esquema del elemento
    # dentro: el consumidor sabe qué campos trae cada artículo.
    async with session(mcp_server) as s:
        tools = {t.name: t for t in (await s.list_tools()).tools}

    schema = tools["get_nyt_news"].outputSchema
    assert schema["properties"]["result"]["type"] == "array"
    article = schema["$defs"]["Article"]
    assert "print_headline" in article["properties"]


@pytest.mark.asyncio
async def test_describe_models_does_not_publish_operation_notes(mcp_server):
    """#211: lo que el agente recibe de `describe_models` son los límites de cada
    señal, no cómo se instala o se sirve. Las notas de operación —`torch` y
    `sentence-transformers` fuera de `requirements.txt`, la vía remota que no
    existe— se las repetía a cualquiera que preguntara. Se mira lo que entrega
    el protocolo, en sus dos formas: la estructurada y el texto, que FastMCP
    manda en un bloque por ficha."""
    from backend.integrations.nlp.model_cards import MODEL_CARDS

    notes = {note for card in MODEL_CARDS for note in card["operation"]}
    assert notes  # si no, el test no comprobaría nada

    async with session(mcp_server) as s:
        result = await s.call_tool("describe_models", {})

    assert result.isError is False
    cards = result.structuredContent["result"]
    assert cards == [json.loads(block.text) for block in result.content]
    for card in cards:
        assert "operation" not in card, card["signal"]
        assert notes.isdisjoint(card["limitations"]), card["signal"]


@pytest.mark.asyncio
async def test_describe_models_publishes_one_card_per_language(mcp_server, monkeypatch):
    """#230: una ficha por cada idioma que analiza cada señal, con la misma
    regla que la puerta. Hoy, todas en inglés, y en español la del lineal
    (bilingüe desde #231), la de la dedicada (#242) y la del tono (#233); un
    modelo puesto por configuración en español añade la suya, y sólo la suya."""
    from backend.config.settings import settings

    # Una sola sesión: la app sólo se puede arrancar una vez, y la
    # configuración se lee en cada llamada, así que basta cambiarla entre dos.
    async with session(mcp_server) as s:
        before = (await s.call_tool("describe_models", {})).structuredContent["result"]
        monkeypatch.setattr(
            settings,
            "nlp_models_es",
            {"detect_clickbait_incoherence": "prueba/multilingue"},
        )
        after = (await s.call_tool("describe_models", {})).structuredContent["result"]

    assert {card["signal"] for card in before if card["language"] == "es"} == {
        "detect_clickbait",
        "detect_clickbait_linear",
        "analyze_sentiment",
    }
    new = [card for card in after if card not in before]
    assert [(card["signal"], card["language"], card["model_id"]) for card in new] == [
        ("detect_clickbait_incoherence", "es", "prueba/multilingue")
    ]


# ----- El eje éxito/fallo lo lleva el protocolo -----


@pytest.mark.asyncio
async def test_a_successful_execution_returns_structured_data(mcp_server):
    async with session(mcp_server) as s:
        result = await s.call_tool(
            "detect_clickbait_lexical", {"headline": "10 Things You Won't Believe"}
        )

    assert result.isError is False
    # Estructurado, no una cadena que haya que parsear.
    assert result.structuredContent["is_clickbait"] is True
    assert result.structuredContent["matches"]
    # Y dice en qué idioma lo analizó (#230): lo lee el historial.
    assert result.structuredContent["language"] == "en"


@pytest.mark.asyncio
async def test_the_tools_decide_with_the_configured_threshold(mcp_server, monkeypatch):
    """#93 por la fachada MCP: el umbral y el tope se piden a la factoría en
    cada llamada, así que cambiarlos después de registrar las herramientas cambia
    lo que devuelven (la trampa de #87). La fachada REST, en `test_nlp.py`."""
    from backend.config.settings import settings

    monkeypatch.setattr(settings, "nlp_thresholds", {"detect_clickbait_lexical": 2})
    monkeypatch.setattr(settings, "nlp_linear_top_cues", 1)

    async with session(mcp_server) as s:
        lexical = await s.call_tool(
            "detect_clickbait_lexical", {"headline": "Spain wins the World Cup?"}
        )
        linear = await s.call_tool(
            "detect_clickbait_linear",
            {"headline": "10 amazing things you won't believe"},
        )

    assert lexical.structuredContent["score"] == 1
    assert lexical.structuredContent["is_clickbait"] is False
    assert lexical.structuredContent["threshold"] == 2
    assert len(linear.structuredContent["top_cues"]) == 1


@pytest.mark.asyncio
async def test_a_tool_failure_sets_isError(mcp_server):
    """El caso que motivó el cambio.

    Antes, un titular vacío devolvía el mensaje de error por el mismo canal que
    un resultado válido, con `isError` a False: desde fuera era indistinguible
    de un éxito. Ahora la tool lanza y el protocolo lo marca.
    """
    async with session(mcp_server) as s:
        result = await s.call_tool("detect_clickbait_lexical", {"headline": "   "})

    assert result.isError is True
    assert result.structuredContent is None
    # El motivo sigue siendo legible para quien lo reciba.
    assert "vacío" in result.content[0].text


@pytest.mark.asyncio
async def test_an_invalid_parameter_also_sets_isError(mcp_server):
    # Este ya funcionaba: lo valida la capa MCP antes de llegar a la tool.
    async with session(mcp_server) as s:
        result = await s.call_tool("detect_clickbait_lexical", {"mal": "parametro"})

    assert result.isError is True
