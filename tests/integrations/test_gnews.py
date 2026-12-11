"""Tests del cliente y la herramienta de GNews (#235).

Sin red: `respx` hace de GNews, con respuestas de la forma medida en
`spikes/noticias_es.py`. La clave es de prueba (`with_key`): en el CI no hay
`GNEWS_API_KEY`, y sin ella el cliente no pide nada, que es lo que comprueba
otro test. Los `integration` van contra la API real.
"""

from datetime import UTC, datetime, timedelta

import pytest
import respx
from httpx import Response
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from structlog.testing import capture_logs

from backend.core.models import ToolResult
from backend.integrations.gnews import tool as gnews_tool
from backend.integrations.gnews.client import GNewsAPI

TEST_KEY = "clave-gnews-de-prueba-235"
SEARCH = f"{GNewsAPI.BASE_URL}search"
TOP_HEADLINES = f"{GNewsAPI.BASE_URL}top-headlines"


def news_item(title: str | None = "La IA resolvió el misterio del huevo") -> dict:
    """Una noticia con la forma que devuelve GNews (medida el 9 oct 2026)."""
    return {
        "id": "a1b2c3",
        "title": title,
        "description": "Un equipo de investigadores usó un modelo para responder.",
        "content": "Un equipo de investigadores usó un modelo... [2345 chars]",
        "url": "https://www.ejemplo.com/ciencia/huevo-gallina",
        "image": "https://www.ejemplo.com/huevo.jpg",
        "publishedAt": "2026-10-08T19:50:30Z",
        "lang": "es",
        "source": {
            "id": "s1",
            "name": "El Diario",
            "url": "https://www.ejemplo.com",
            "country": "es",
        },
    }


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setattr(GNewsAPI, "API_KEY", TEST_KEY)


@pytest.mark.asyncio
async def test_extracts_the_fields_and_the_body_comes_from_the_lead(with_key):
    """El `content` del plan gratuito llega recortado, con una marca de lo que
    falta: el cuerpo que se devuelve es `description`, entera."""
    expected = news_item()
    with respx.mock:
        respx.get(SEARCH).mock(
            return_value=Response(
                200, json={"totalArticles": 1, "articles": [expected]}
            )
        )
        result = await GNewsAPI().search_articles("inteligencia artificial")

    assert result.success
    assert len(result.data) == 1
    assert result.data[0]["title"] == expected["title"]
    assert result.data[0]["url"] == expected["url"]
    assert result.data[0]["date"] == expected["publishedAt"]
    assert result.data[0]["content"] == expected["description"]
    assert result.data[0]["source"] == expected["source"]["name"]


@pytest.mark.asyncio
async def test_with_a_topic_it_searches_in_search_in_spanish(with_key):
    with respx.mock:
        path = respx.get(SEARCH).mock(
            return_value=Response(200, json={"articles": [news_item()]})
        )
        await GNewsAPI().search_articles("inteligencia artificial")

    sent = path.calls.last.request.url.params
    assert sent["q"] == "inteligencia artificial"
    assert sent["lang"] == "es"
    assert sent["max"] == "10"
    assert sent["apikey"] == TEST_KEY
    # Noticias en español, no de un país.
    assert "country" not in sent


@pytest.mark.asyncio
async def test_without_a_topic_it_requests_the_top_headlines(with_key):
    """`/search` exige `q`: sin tema, `/top-headlines`."""
    with respx.mock:
        path = respx.get(TOP_HEADLINES).mock(
            return_value=Response(200, json={"articles": [news_item()]})
        )
        result = await GNewsAPI().search_articles()

    assert result.success
    sent = path.calls.last.request.url.params
    assert "q" not in sent
    assert sent["lang"] == "es"


@pytest.mark.asyncio
async def test_each_news_item_says_the_requested_language(with_key):
    """El `lang` de cada titular en la pantalla del asistente sale de aquí
    (#263): es el idioma que se le pidió a GNews, el del parámetro `lang`."""
    with respx.mock:
        path = respx.get(SEARCH).mock(
            return_value=Response(
                200, json={"articles": [news_item(), news_item("Otro titular")]}
            )
        )
        result = await GNewsAPI().search_articles("inteligencia artificial")

    requested = path.calls.last.request.url.params["lang"]
    assert requested == "es"
    assert [article["language"] for article in result.data] == [requested, requested]


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [1, 30])
async def test_the_days_set_the_start_in_utc(with_key, days):
    with respx.mock:
        path = respx.get(SEARCH).mock(
            return_value=Response(200, json={"articles": [news_item()]})
        )
        await GNewsAPI().search_articles("elecciones", days=days)

    since = datetime.strptime(
        path.calls.last.request.url.params["from"], "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=UTC)
    expected = datetime.now(UTC) - timedelta(days=days)
    assert abs(since - expected) < timedelta(minutes=1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{"totalArticles": 0, "articles": []}, {"totalArticles": 0}]
)
async def test_no_news(with_key, body):
    with respx.mock:
        respx.get(SEARCH).mock(return_value=Response(200, json=body))
        result = await GNewsAPI().search_articles("nadaquecoincidaabcde")

    assert not result.success
    assert result.error == "No articles found"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [400, 401, 403, 429, 500])
async def test_an_api_failure_is_not_disguised_as_no_news(with_key, state):
    """Como NYT (#212) y Guardian (#196): creyendo que no hay noticias, el
    agente gastaría cuota probando otros temas. 400 es lo que GNews responde a
    una clave que no existe (medido); 403, según su documentación, la cuota del
    día agotada; 429, más de una petición por segundo."""
    with respx.mock:
        respx.get(SEARCH).mock(return_value=Response(state, json={"errors": ["x"]}))
        result = await GNewsAPI().search_articles("elecciones")

    assert not result.success
    assert "No articles found" not in result.error
    assert str(state) in result.error


@pytest.mark.asyncio
async def test_the_published_error_carries_neither_the_key_nor_the_url(with_key):
    """El error es una salida pública (#163). La clave va en la URL, y el
    proveedor podría repetirla en su respuesta."""
    with respx.mock:
        respx.get(SEARCH).mock(
            return_value=Response(400, text=f"Invalid key: {TEST_KEY}")
        )
        result = await GNewsAPI().search_articles("elecciones")

    assert not result.success
    assert TEST_KEY not in result.error
    assert "gnews.io" not in result.error


@pytest.mark.asyncio
async def test_without_a_key_it_requests_nothing_and_says_it_is_missing(monkeypatch):
    """La clave es opcional (`settings.gnews_api_key`): sin ella el sistema
    arranca, y esta herramienta dice qué falta sin gastar una petición."""
    monkeypatch.setattr(GNewsAPI, "API_KEY", None)
    # La ruta, en el enrutador de ESTE `with` (#259): con argumentos,
    # `respx.mock` crea uno nuevo, y con `respx.get` la ruta quedaba en el
    # global, así que `path.called` era falso pidiera lo que pidiera el cliente.
    with respx.mock(assert_all_called=False) as router:
        path = router.get(SEARCH)
        result = await GNewsAPI().search_articles("elecciones")

    assert not path.called
    assert not result.success
    assert "GNEWS_API_KEY" in result.error


@pytest.mark.asyncio
async def test_removes_duplicate_headlines(with_key):
    """La misma noticia llega a veces dos veces (medido): se queda la primera.
    Las que no traen titular no se comparan, y se quedan todas."""
    repeated = news_item("Trump no pondrá freno a la IA")
    other = news_item("Quién gana cuando los dueños de la IA piden regularla")
    without_headline = news_item(None)
    with respx.mock:
        respx.get(SEARCH).mock(
            return_value=Response(
                200,
                json={
                    "articles": [
                        repeated,
                        other,
                        repeated,
                        without_headline,
                        without_headline,
                    ]
                },
            )
        )
        result = await GNewsAPI().search_articles("inteligencia artificial")

    assert [article["title"] for article in result.data] == [
        "Trump no pondrá freno a la IA",
        "Quién gana cuando los dueños de la IA piden regularla",
        None,
        None,
    ]


@pytest.mark.asyncio
async def test_the_remaining_quota_is_the_one_the_process_counts(with_key):
    """GNews no publica la cuota en ninguna cabecera (medido)."""
    with respx.mock:
        respx.get(SEARCH).mock(
            return_value=Response(200, json={"articles": [news_item()]})
        )
        api = GNewsAPI()
        assert api.remaining_quota is None  # sin llamadas aún

        await api.search_articles("elecciones")

    assert api.call_count == 1
    assert api.remaining_quota == GNewsAPI.DAILY_LIMIT - 1


@pytest.mark.asyncio
async def test_a_topic_that_only_says_none_means_searching_without_topic(monkeypatch):
    """#197, como en NYT y Guardian: el modelo del agente puede escribir la
    ausencia del tema como «None»."""
    received = []

    async def search(self, topic=None, days=7):
        received.append(topic)
        return ToolResult.ok([])

    monkeypatch.setattr(GNewsAPI, "search_articles", search)
    mcp = FastMCP("test")
    gnews_tool.register(mcp)

    await mcp.call_tool("get_gnews_news", {"topic": "None"})

    assert received == [None]


@pytest.mark.asyncio
async def test_the_tool_without_a_key_says_it_is_missing(monkeypatch):
    monkeypatch.setattr(GNewsAPI, "API_KEY", None)
    mcp = FastMCP("test")
    gnews_tool.register(mcp)

    # `capture_logs`: el decorador de la herramienta registra el fallo con su
    # traza, y con la configuración de structlog por defecto eso avisa.
    with capture_logs(), pytest.raises(ToolError, match="GNEWS_API_KEY"):
        await mcp.call_tool("get_gnews_news", {"topic": "elecciones"})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_bad_key_gives_the_real_error(monkeypatch):
    """Contra la API real: a una clave que no existe GNews responde 400, como si
    faltara (medido el 9 oct 2026), y eso no es «no hay noticias». La clave
    tampoco puede salir."""
    monkeypatch.setattr(GNewsAPI, "API_KEY", "clave-que-no-existe-235")
    result = await GNewsAPI().search_articles("elecciones")

    assert not result.success
    assert "No articles found" not in result.error, result.error
    assert "400" in result.error
    assert "clave-que-no-existe-235" not in result.error


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(GNewsAPI.API_KEY is None, reason="sin GNEWS_API_KEY")
async def test_fetches_news_in_spanish():
    """Gasta una de las 100 peticiones del día."""
    result = await GNewsAPI().search_articles("inteligencia artificial")

    assert result.success, result.error
    assert result.data[0]["title"]
    assert result.data[0]["url"]
    assert result.data[0]["content"]
