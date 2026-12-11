import pytest
import respx
from httpx import Response
from mcp.server.fastmcp import FastMCP

from backend.core.models import ToolResult
from backend.integrations.nyt import tool as nyt_tool
from backend.integrations.nyt.client import NYTAPI

SEARCH = f"{NYTAPI.BASE_URL}articlesearch.json"

# Las que van contra la API real necesitan la clave de verdad. Se mira al
# cargar el módulo, antes de que el fixture de abajo ponga la de prueba.
WITH_REAL_KEY = pytest.mark.skipif(not NYTAPI.API_KEY, reason="sin NYT_API_KEY")


@pytest.fixture(autouse=True)
def _test_key_if_missing(monkeypatch):
    """Desde #259 la clave es opcional y el CI no la trae: sin ella el cliente
    no pide nada, así que las pruebas que hacen de NYT con `respx` reciben una
    de prueba. Una de verdad no se toca."""
    if not NYTAPI.API_KEY:
        monkeypatch.setattr(NYTAPI, "API_KEY", "clave-nyt-de-prueba-259")


@pytest.mark.asyncio
async def test_without_a_key_it_requests_nothing_and_says_it_is_missing(monkeypatch):
    """#259: sin clave el sistema arranca, y esta herramienta dice qué falta sin
    gastar una de sus 500 peticiones diarias. Como GNews (#235)."""
    monkeypatch.setattr(NYTAPI, "API_KEY", None)
    # La ruta, en el enrutador de ESTE `with`: con argumentos, `respx.mock`
    # crea uno nuevo, y `respx.get` la dejaría en el global, para las demás.
    with respx.mock(assert_all_called=False) as router:
        search_text = router.get(SEARCH)
        result = await NYTAPI().search_articles("technology")

    assert not search_text.called
    assert not result.success
    assert "NYT_API_KEY" in result.error


@pytest.fixture
def fake_payload():
    return {
        "headline": {
            "main": "Want to ‘Optimize’ Your Happiness? This Happiness Expert Says: Don’t.",
            "print_headline": "The Happiness Expert",
        },
        "web_url": "https://www.nytimes.com/2026/05/30/magazine/laurie-santos-interview.html",
        "pub_date": "2026-03-10T19:03:21Z",
        "abstract": "A happiness expert on why optimizing happiness backfires.",
    }


@pytest.mark.asyncio
async def test_search_articles_valid_response(fake_payload):

    with respx.mock:
        respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(200, json={"response": {"docs": [fake_payload]}})
        )

        api = NYTAPI()
        result = await api.search_articles("hapiness")

        assert result.success
        assert len(result.data) == 1
        assert result.data[0]["title"] == fake_payload["headline"]["main"]
        assert result.data[0]["url"] == fake_payload["web_url"]
        assert result.data[0]["date"] == fake_payload["pub_date"]
        assert result.data[0]["content"] == fake_payload["abstract"]
        assert (
            result.data[0]["print_headline"]
            == fake_payload["headline"]["print_headline"]
        )
        # #263: no se pide idioma; NYT publica en inglés.
        assert result.data[0]["language"] == "en"


@pytest.mark.asyncio
async def test_search_articles_no_results():
    with respx.mock:
        respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(200, json={"response": {"docs": []}})
        )

        api = NYTAPI()
        result = await api.search_articles("anything")

        assert not result.success
        assert "No articles found" in result.error


@pytest.mark.asyncio
async def test_search_articles_missing_docs_key():
    with respx.mock:
        respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(200, json={"response": {}})
        )

        api = NYTAPI()
        result = await api.search_articles("anything")

        assert not result.success
        assert "No articles found" in result.error


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [401, 429, 500])
async def test_an_api_failure_is_not_disguised_as_no_news(state):
    """#212, lo que #196 arregló en Guardian: con una clave mala, la cuota
    agotada o un error del servidor, el cliente decía «No articles found», y
    el agente, creyéndolo, gastaría cuota probando otros temas. El mensaje de
    `make_request` ya es público (#89): se devuelve ése."""
    with respx.mock:
        respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(state, json={"response": {}})
        )
        api = NYTAPI()
        result = await api.search_articles("anything")

    assert not result.success
    assert "No articles found" not in result.error
    assert str(state) in result.error


@pytest.mark.asyncio
async def test_the_published_error_carries_neither_the_key_nor_the_url(monkeypatch):
    """El error sale por la tool MCP y por `/tools/.../execute`, así que es una
    salida pública (#163). La clave de NYT va en la URL, y el proveedor puede
    repetirla en su respuesta: no puede salir ni una cosa ni la otra."""
    monkeypatch.setattr(NYTAPI, "API_KEY", "clave-de-prueba-212")
    with respx.mock:
        respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(401, text="Invalid ApiKey: clave-de-prueba-212")
        )
        api = NYTAPI()
        result = await api.search_articles("anything")

    assert not result.success
    assert "clave-de-prueba-212" not in result.error
    assert "nytimes.com" not in result.error


@pytest.mark.asyncio
async def test_topic_uses_relevance_sort(fake_payload):
    # Con topic, sort=relevance (el fix del bug) + q=<topic>.
    with respx.mock:
        route = respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(200, json={"response": {"docs": [fake_payload]}})
        )
        api = NYTAPI()
        await api.search_articles("artificial intelligence")

    sent = route.calls.last.request.url.params
    assert sent["sort"] == "relevance"
    assert sent["q"] == "artificial intelligence"


@pytest.mark.asyncio
async def test_no_topic_uses_newest_sort(fake_payload):
    # Sin topic, sort=newest (lo más reciente) y sin q.
    with respx.mock:
        route = respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(200, json={"response": {"docs": [fake_payload]}})
        )
        api = NYTAPI()
        await api.search_articles()

    sent = route.calls.last.request.url.params
    assert sent["sort"] == "newest"
    assert "q" not in sent


@pytest.mark.asyncio
async def test_tracking_and_derived_quota(fake_payload):
    with respx.mock:
        respx.get(f"{NYTAPI.BASE_URL}articlesearch.json").mock(
            return_value=Response(200, json={"response": {"docs": [fake_payload]}})
        )
        api = NYTAPI()
        assert api.remaining_quota is None  # sin llamadas aún

        await api.search_articles("technology")

    assert api.call_count == 1

    # Forzar a declarar Limite en NYTAPI.
    assert NYTAPI.DAILY_LIMIT is not None
    assert api.remaining_quota == NYTAPI.DAILY_LIMIT - api.call_count


@pytest.mark.integration
@pytest.mark.asyncio
@WITH_REAL_KEY
async def test_search_articles_valid_use():

    api = NYTAPI()
    result = await api.search_articles("technology")

    assert result.success
    # print(result.data)
    assert result.data[0]["title"] is not None
    assert result.data[0]["url"] is not None
    assert result.data[0]["date"] is not None


# WARNING!!!!
# COMPROBAR MANUALMENTE QUE EL TEMA SELECCIONADO NO EXISTE Y NO DEVUELVE RESULTADOS
@pytest.mark.integration
@pytest.mark.asyncio
@WITH_REAL_KEY
async def test_search_articles_invalid_topic():

    api = NYTAPI()
    result = await api.search_articles("nonexistingtopicabcde")
    # print(result.data)
    assert not result.success
    assert result.error
    assert "No articles found" in result.error


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_bad_key_gives_the_real_error(monkeypatch):
    """#212, contra la API real: con una clave que no existe, NYT responde 401
    (medido el 2026-10-02), y eso no es «no hay noticias». La clave tampoco
    puede salir."""
    monkeypatch.setattr(NYTAPI, "API_KEY", "clave-que-no-existe-212")
    api = NYTAPI()
    result = await api.search_articles("technology")

    assert not result.success
    assert "No articles found" not in result.error, result.error
    assert "401" in result.error
    assert "clave-que-no-existe-212" not in result.error


@pytest.mark.asyncio
async def test_a_topic_that_only_says_none_means_searching_without_topic(monkeypatch):
    """#197: el `topic` es opcional, y el modelo del agente puede escribir su
    ausencia como «None». Buscarlo como tema traería noticias sobre la palabra."""
    received = []

    async def search(self, topic=None, days=7):
        received.append(topic)
        return ToolResult.ok([])

    monkeypatch.setattr(NYTAPI, "search_articles", search)
    mcp = FastMCP("test")
    nyt_tool.register(mcp)

    await mcp.call_tool("get_nyt_news", {"topic": "None"})

    assert received == [None]
