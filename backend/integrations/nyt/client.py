"""Cliente de la Article Search API de The New York Times.

Con tema, ordena por relevancia; sin él, por fecha. Con `sort=newest`, `q` deja
de filtrar y devuelve lo último publicado, sea de lo que sea (#47). La clave va
en la URL, y la cuota es de **500 llamadas al día** (`DAILY_LIMIT`), que es lo
que obliga a cachear `/health` (#169).

La clave es opcional desde #259 (`settings.nyt_api_key`): sin ella,
`make_request` no hace ninguna petición, y el fallo dice qué falta.
"""

from datetime import UTC, datetime, timedelta

from backend.config.settings import settings
from backend.core.base_api import BaseAPI
from backend.core.language import ENGLISH
from backend.core.models import ToolResult


class NYTAPI(BaseAPI):
    BASE_URL = "https://api.nytimes.com/svc/search/v2/"

    API_KEY = settings.nyt_api_key.get_secret_value() if settings.nyt_api_key else None
    API_KEY_PARAM = "api-key"
    KEY_SETTING = "NYT_API_KEY"

    # El idioma que se dice de cada noticia (#263). No se pide: el NYT publica
    # en inglés, que es lo que la pantalla daba por hecho de todas.
    LANGUAGE = ENGLISH

    RATE_CALLS = 5  # Crea una instancia nueva con rate calls, no pasar por atributo o todos usan el mismo objecto.
    RATE_PERIOD = 60

    DAILY_LIMIT = 500

    async def search_articles(
        self, topic: str | None = None, days: int = 7
    ) -> ToolResult:
        """Buscar artículos del NYT.


        Llama a Article Search API (https://developer.nytimes.com/docs/articlesearch-product/1/overview).


        Args:
            topic (str, optional): keyword(s) de búsqueda libre. Si se omite, devuelve
                los artículos más recientes sin filtrar por tema. Defaults to None.

            days (int, optional): número de días hacia atrás desde hoy para acotar la
                búsqueda. Defaults to 7.

        Params enviados:
            - q: <topic> CONDICIONAL!
            - begin_date: YYYYMMDD
            - sort: newest

        Respuesta de llamada a endpoint (campos consumidos):
            response.docs[].web_url    → url
            response.docs[].headline.main  → title
            response.docs[].headline.print_headline  → print_headline
            response.docs[].pub_date   → date
            response.docs[].abstract   → content
            (`LANGUAGE`, siempre inglés)  → language

        Returns:
            ToolResult.ok([{title, print_headline, url, date, content, language}, ...]) si hay artículos.
            ToolResult.fail("No articles found") si docs está vacío o ausente.
            El error de `make_request`, tal cual, si la petición falla o si
                falta la clave (sin llamar a la API).
        """
        # UTC explícito, no la zona de la máquina: en Docker el contenedor va en
        # UTC y el equipo de desarrollo no, así que `date.today()` desplazaría la
        # ventana de búsqueda un día cerca de medianoche según dónde se ejecute.
        today = datetime.now(UTC).date()
        new_date = (today - timedelta(days=days)).strftime("%Y%m%d")  # Formato YYYYMMDD
        params = {"begin_date": new_date, "sort": "relevance" if topic else "newest"}
        if topic:
            params["q"] = topic

        endpoint = "articlesearch.json"
        response = await self.make_request(endpoint, "get", params)

        # Un fallo NO es «no hay noticias». El mensaje de `make_request` ya es
        # público (#89), y el agente decide con él: creyendo que no hay nada,
        # gastaría cuota probando otros temas (#212, como Guardian en #196).
        if not response.success:
            return response

        if not response.has_content():
            return ToolResult.fail("No articles found")

        results = response.unwrap().get("response", {}).get("docs")

        if not results:
            return ToolResult.fail("No articles found")

        articles = [
            {
                "title": article.get("headline", {}).get("main"),
                "print_headline": article.get("headline", {}).get("print_headline"),
                # De nuevo, sin {}, el primer get devuelve none y ahí no se puede hacer get.
                "url": article.get("web_url"),
                "date": article.get("pub_date"),
                "content": article.get("abstract"),
                "language": self.LANGUAGE,
            }
            for article in results
        ]

        return ToolResult.ok(articles)
