"""Tests del cliente y la herramienta de NewsData.io (#235).

Sin red: `respx` hace de NewsData.io, con respuestas de la forma medida en
`spikes/noticias_es.py`. La clave es de prueba (`with_key`): en el CI no hay
`NEWSDATA_API_KEY`. Los `integration` van contra la API real.
"""

import pytest
import respx
from httpx import Response
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from structlog.testing import capture_logs

from backend.core.models import ToolResult
from backend.integrations.newsdata import tool as newsdata_tool
from backend.integrations.newsdata.client import NewsDataAPI, _iso_date

TEST_KEY = "clave-newsdata-de-prueba-235"
LATEST = f"{NewsDataAPI.BASE_URL}latest"


def news_item(title: str | None = "WeatherNext 3, el modelo de IA de Google") -> dict:
    """Una noticia con la forma que devuelve NewsData.io (medida el 9 oct 2026)."""
    return {
        "article_id": "a1b2c3",
        "title": title,
        "link": "https://www.ejemplo.com/tecnologia/weathernext",
        "description": "Google DeepMind ha desarrollado un modelo de previsión.",
        # Lo que llega SIEMPRE en el plan gratuito: un aviso, no el texto.
        "content": "ONLY AVAILABLE IN PAID PLANS",
        "pubDate": "2026-10-08 21:51:12",
        "pubDateTZ": "UTC",
        "source_id": "ambito",
        "source_name": "Ámbito",
        "language": "spanish",
        "country": ["argentina"],
        "keywords": ["inteligencia artificial"],
    }


def response(*news: dict, headers: dict | None = None) -> Response:
    return Response(
        200,
        json={
            "status": "success",
            "totalResults": len(news),
            "results": list(news),
        },
        headers=headers,
    )


@pytest.fixture
def with_key(monkeypatch):
    monkeypatch.setattr(NewsDataAPI, "API_KEY", TEST_KEY)


@pytest.mark.asyncio
async def test_extracts_the_fields_and_never_reads_content(with_key):
    """`content` es «ONLY AVAILABLE IN PAID PLANS» en todas (medido): el cuerpo
    sale de `description`, y la fecha, a ISO 8601 como las demás fuentes."""
    expected = news_item()
    with respx.mock:
        respx.get(LATEST).mock(return_value=response(expected))
        result = await NewsDataAPI().latest_articles("inteligencia artificial")

    assert result.success
    assert len(result.data) == 1
    assert result.data[0]["title"] == expected["title"]
    assert result.data[0]["url"] == expected["link"]
    assert result.data[0]["date"] == "2026-10-08T21:51:12Z"
    assert result.data[0]["content"] == expected["description"]
    assert result.data[0]["source"] == expected["source_name"]


@pytest.mark.asyncio
async def test_without_the_outlet_name_it_uses_its_id(with_key):
    without_name = {**news_item(), "source_name": None}
    with respx.mock:
        respx.get(LATEST).mock(return_value=response(without_name))
        result = await NewsDataAPI().latest_articles()

    assert result.data[0]["source"] == "ambito"


@pytest.mark.asyncio
async def test_with_a_topic_it_searches_in_the_headline(with_key):
    """`qInTitle` y no `q`: `q` busca también en el texto completo, que el plan
    gratuito no da, y trajo 1 y 4 de 10 noticias del tema; `qInTitle`, 10 y 10
    (parte `busqueda` del spike)."""
    with respx.mock:
        path = respx.get(LATEST).mock(return_value=response(news_item()))
        await NewsDataAPI().latest_articles("inteligencia artificial")

    sent = path.calls.last.request.url.params
    assert sent["qInTitle"] == "inteligencia artificial"
    assert "q" not in sent
    assert sent["language"] == "es"
    assert sent["apikey"] == TEST_KEY
    # Ni país (noticias en español, no de un país) ni ventana de fechas, que
    # en el plan gratuito da 422 (medido).
    assert "country" not in sent
    assert "timeframe" not in sent


@pytest.mark.asyncio
async def test_without_a_topic_it_does_not_filter(with_key):
    with respx.mock:
        path = respx.get(LATEST).mock(return_value=response(news_item()))
        result = await NewsDataAPI().latest_articles()

    assert result.success
    sent = path.calls.last.request.url.params
    assert "qInTitle" not in sent
    assert "q" not in sent


@pytest.mark.asyncio
async def test_each_news_item_says_the_requested_language(with_key):
    """El `lang` de cada titular en la pantalla del asistente sale de aquí
    (#263): es el idioma que se le pidió a NewsData.io, el del parámetro
    `language`, y no el nombre que trae cada noticia («spanish»)."""
    with respx.mock:
        path = respx.get(LATEST).mock(
            return_value=response(news_item(), news_item("Otro titular"))
        )
        result = await NewsDataAPI().latest_articles("inteligencia artificial")

    requested = path.calls.last.request.url.params["language"]
    assert requested == "es"
    assert [article["language"] for article in result.data] == [requested, requested]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [{"status": "success", "totalResults": 0, "results": []}, {"status": "success"}],
)
async def test_no_news(with_key, body):
    with respx.mock:
        respx.get(LATEST).mock(return_value=Response(200, json=body))
        result = await NewsDataAPI().latest_articles("nadaquecoincidaabcde")

    assert not result.success
    assert result.error == "No articles found"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [401, 422, 429, 500])
async def test_an_api_failure_is_not_disguised_as_no_news(with_key, state):
    """Como NYT (#212) y Guardian (#196). 401 es una clave que no existe y 422
    un parámetro que el plan no admite (los dos, medidos); 429, la cuota."""
    with respx.mock:
        respx.get(LATEST).mock(
            return_value=Response(state, json={"status": "error", "results": {}})
        )
        result = await NewsDataAPI().latest_articles("elecciones")

    assert not result.success
    assert "No articles found" not in result.error
    assert str(state) in result.error


@pytest.mark.asyncio
async def test_the_published_error_carries_neither_the_key_nor_the_url(with_key):
    """El error es una salida pública (#163)."""
    with respx.mock:
        respx.get(LATEST).mock(
            return_value=Response(401, text=f"Invalid key: {TEST_KEY}")
        )
        result = await NewsDataAPI().latest_articles("elecciones")

    assert not result.success
    assert TEST_KEY not in result.error
    assert "newsdata.io" not in result.error


@pytest.mark.asyncio
async def test_without_a_key_it_requests_nothing_and_says_it_is_missing(monkeypatch):
    monkeypatch.setattr(NewsDataAPI, "API_KEY", None)
    # La ruta, en el enrutador de ESTE `with` (#259): con argumentos,
    # `respx.mock` crea uno nuevo, y con `respx.get` la ruta quedaba en el
    # global, así que `path.called` era falso pidiera lo que pidiera el cliente.
    with respx.mock(assert_all_called=False) as router:
        path = router.get(LATEST)
        result = await NewsDataAPI().latest_articles("elecciones")

    assert not path.called
    assert not result.success
    assert "NEWSDATA_API_KEY" in result.error


@pytest.mark.asyncio
async def test_removes_duplicate_headlines(with_key):
    """La misma noticia llega a veces dos veces (medido): se queda la primera.
    Las que no traen titular no se comparan, y se quedan todas."""
    repeated = news_item("Medio millón de pingüinos desaparecen")
    other = news_item("Lesaka estudiará sus bosques ante el cambio climático")
    without_headline = news_item(None)
    with respx.mock:
        respx.get(LATEST).mock(
            return_value=response(
                repeated, other, repeated, without_headline, without_headline
            )
        )
        result = await NewsDataAPI().latest_articles("cambio climático")

    assert [article["title"] for article in result.data] == [
        "Medio millón de pingüinos desaparecen",
        "Lesaka estudiará sus bosques ante el cambio climático",
        None,
        None,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "remaining"),
    [
        ({"x-api-limit-remaining": "187"}, 187),
        ({"x-api-limit-remaining": "unlimited"}, None),
        ({}, None),
    ],
)
async def test_the_remaining_quota_comes_from_the_header(with_key, headers, remaining):
    """NewsData.io publica los créditos del día que quedan (medido). Una cabecera
    rara no puede convertir en un fallo una petición que salió bien."""
    with respx.mock:
        respx.get(LATEST).mock(return_value=response(news_item(), headers=headers))
        api = NewsDataAPI()
        result = await api.latest_articles("elecciones")

    assert result.success
    assert api.remaining_quota == remaining


@pytest.mark.parametrize(
    ("date", "zone", "expected"),
    [
        ("2026-10-08 21:51:12", "UTC", "2026-10-08T21:51:12Z"),
        # Con otra zona o con otro formato, tal cual: mejor una fecha en un
        # formato raro que una mal convertida.
        ("2026-10-08 21:51:12", "CET", "2026-10-08 21:51:12"),
        ("8/10/2026", "UTC", "8/10/2026"),
        (None, "UTC", None),
    ],
)
def test_the_date_becomes_iso_only_if_it_is_the_measured_one(date, zone, expected):
    assert _iso_date(date, zone) == expected


@pytest.mark.asyncio
async def test_a_topic_that_only_says_none_means_searching_without_topic(monkeypatch):
    """#197, como en NYT y Guardian."""
    received = []

    async def search(self, topic=None):
        received.append(topic)
        return ToolResult.ok([])

    monkeypatch.setattr(NewsDataAPI, "latest_articles", search)
    mcp = FastMCP("test")
    newsdata_tool.register(mcp)

    await mcp.call_tool("get_newsdata_news", {"topic": "None"})

    assert received == [None]


@pytest.mark.asyncio
async def test_the_tool_without_a_key_says_it_is_missing(monkeypatch):
    monkeypatch.setattr(NewsDataAPI, "API_KEY", None)
    mcp = FastMCP("test")
    newsdata_tool.register(mcp)

    # `capture_logs`: el decorador de la herramienta registra el fallo con su
    # traza, y con la configuración de structlog por defecto eso avisa.
    with capture_logs(), pytest.raises(ToolError, match="NEWSDATA_API_KEY"):
        await mcp.call_tool("get_newsdata_news", {"topic": "elecciones"})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_bad_key_gives_the_real_error(monkeypatch):
    """Contra la API real: a una clave que no existe NewsData.io responde 401
    (medido el 9 oct 2026). La clave tampoco puede salir."""
    monkeypatch.setattr(NewsDataAPI, "API_KEY", "clave-que-no-existe-235")
    result = await NewsDataAPI().latest_articles("elecciones")

    assert not result.success
    assert "No articles found" not in result.error, result.error
    assert "401" in result.error
    assert "clave-que-no-existe-235" not in result.error


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(NewsDataAPI.API_KEY is None, reason="sin NEWSDATA_API_KEY")
async def test_fetches_news_in_spanish():
    """Gasta uno de los 200 créditos del día."""
    result = await NewsDataAPI().latest_articles("inteligencia artificial")

    assert result.success, result.error
    assert result.data[0]["title"]
    assert result.data[0]["url"]
    assert "ONLY AVAILABLE" not in (result.data[0]["content"] or "")
