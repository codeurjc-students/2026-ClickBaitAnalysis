"""Cliente de GNews, una de las dos fuentes de noticias en español (#235).

Con tema busca en `/search`; sin él, en `/top-headlines` (los titulares
destacados), porque `/search` exige `q`. Siempre con `lang=es` y sin filtrar por
país: lo que se pide son noticias en español, no de un país concreto.

Lo que no se deduce de aquí, medido con `spikes/noticias_es.py` (9 oct 2026):

- El `content` del plan gratuito llega RECORTADO (265–267 caracteres, con una
  marca de lo que falta), así que el cuerpo que se devuelve es `description`,
  una entradilla entera (103–420 caracteres en lo medido). Es lo que lee la
  incoherencia.
- Lo más reciente tiene unas 12 horas: el plan gratuito sirve con retraso.
- La misma noticia llega a veces repetida (la búsqueda de hace 30 a 25 días
  trajo dos veces el mismo titular): se queda la primera de cada titular
  (`_without_duplicates`), como en NewsData.io.
- La cuota no sale en ninguna cabecera, así que la restante es la que cuenta
  este proceso (`DAILY_LIMIT`), como en NYT.
- Una clave que no existe da 400 («You did not provide an API key.», como si
  faltara), no 401, y el cuerpo no la repite.
- El idioma de cada noticia es el que se pidió (`LANGUAGE`, #263), no el `lang`
  que trae cada una: con el filtro coinciden, y así lo dicen igual las cuatro
  fuentes. De ahí sale el `lang` de cada titular en la pantalla del asistente.

La clave es opcional (`settings.gnews_api_key`): sin ella, `make_request` no
hace ninguna petición, y el fallo dice qué falta (desde #259 lo decide
`BaseAPI`; hasta entonces, este cliente). Por la cuota, GNews no tiene sonda en
`/health`: con su caché de 30 s podría gastar las 100 peticiones del día.
"""

from datetime import UTC, datetime, timedelta

from backend.config.settings import settings
from backend.core.base_api import BaseAPI
from backend.core.language import SPANISH
from backend.core.models import ToolResult


def _without_duplicates(articles: list[dict]) -> list[dict]:
    """La primera noticia de cada titular, en el orden en que llegaron.

    Las que no traen titular se quedan todas: no hay con qué compararlas. La
    misma regla está en el cliente de NewsData.io.
    """
    seen: set[str] = set()
    unique = []
    for article in articles:
        title = article["title"]
        if title is not None and title in seen:
            continue
        if title is not None:
            seen.add(title)
        unique.append(article)
    return unique


class GNewsAPI(BaseAPI):
    BASE_URL = "https://gnews.io/api/v4/"

    API_KEY = (
        settings.gnews_api_key.get_secret_value() if settings.gnews_api_key else None
    )
    API_KEY_PARAM = "apikey"
    KEY_SETTING = "GNEWS_API_KEY"

    # El idioma que se pide, y el que se dice de cada noticia (#263): una sola
    # constante, para que no puedan divergir.
    LANGUAGE = SPANISH

    # El plan gratuito: una petición por segundo y 100 al día, con 30 días de
    # archivo (de ahí el tope de `days` en la herramienta).
    RATE_CALLS = 1
    RATE_PERIOD = 1

    DAILY_LIMIT = 100

    async def search_articles(
        self, topic: str | None = None, days: int = 7
    ) -> ToolResult:
        """Buscar noticias en español en GNews.

        Llama a la API v4 de GNews (https://docs.gnews.io/).

        Args:
            topic (str, optional): palabras clave. Si se omite, devuelve los
                titulares destacados. Defaults to None.

            days (int, optional): número de días hacia atrás desde ahora; el
                plan gratuito no sirve más de 30. Defaults to 7.

        Params enviados:
            - q: <topic> CONDICIONAL! (sólo en `/search`)
            - lang: es (`LANGUAGE`)
            - max: 10 (el máximo del plan gratuito)
            - from: YYYY-MM-DDTHH:MM:SSZ

        Sin `sortby`: GNews ordena por fecha, lo más reciente primero.

        Respuesta de llamada a endpoint (campos consumidos):
            articles[].title        → title
            articles[].url          → url
            articles[].publishedAt  → date (ISO 8601, en UTC)
            articles[].description  → content
            articles[].source.name  → source
            (el `lang` que se pidió) → language

        Returns:
            ToolResult.ok([{title, url, date, content, source, language}, ...])
                si hay artículos, sin titulares repetidos.
            ToolResult.fail("No articles found") si `articles` está vacío o ausente.
            El error de `make_request`, tal cual, si la petición falla o si
                falta la clave (sin llamar a la API).
        """
        # UTC explícito, como en NYT: la ventana no depende de la zona de la
        # máquina que ejecuta.
        since = datetime.now(UTC) - timedelta(days=days)
        params = {
            "lang": self.LANGUAGE,
            "max": 10,
            "from": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if topic:
            params["q"] = topic

        endpoint = "search" if topic else "top-headlines"
        response = await self.make_request(endpoint, "get", params)

        # Un fallo NO es «no hay noticias» (#196, #212): el agente decide con
        # este mensaje, y creyendo que no hay nada gastaría cuota con otros temas.
        if not response.success:
            return response

        if not response.has_content():
            return ToolResult.fail("No articles found")

        results = response.unwrap().get("articles")

        if not results:
            return ToolResult.fail("No articles found")

        articles = [
            {
                "title": article.get("title"),
                "url": article.get("url"),
                "date": article.get("publishedAt"),
                # El `content` viene recortado en el plan gratuito: ver arriba.
                "content": article.get("description"),
                "source": (article.get("source") or {}).get("name"),
                "language": self.LANGUAGE,
            }
            for article in results
        ]

        return ToolResult.ok(_without_duplicates(articles))
