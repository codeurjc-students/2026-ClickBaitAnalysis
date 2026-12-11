"""Cliente de la Open Platform de The Guardian (búsqueda de artículos).

Un tema se busca primero como **tag** (`/tags`), porque la búsqueda libre `q`
casa palabras sueltas —«intelligence» traía espías y música— (#47). Pero una
etiqueta puede estar muerta: si no hay ninguna, o si la elegida no trae nada en
la ventana, se busca como texto libre (#196, donde le pasaba a 5 de 8 temas).
La clave va en la URL (`api-key`), y la cuota diaria que queda se lee de la
cabecera `x-ratelimit-remaining-day`.

La clave es opcional desde #259 (`settings.guardian_api_key`): sin ella,
`make_request` no hace ninguna petición —tampoco la de `/tags`— y el fallo dice
qué falta.
"""

from datetime import UTC, datetime, timedelta

from backend.config.settings import settings
from backend.core.base_api import BaseAPI
from backend.core.language import ENGLISH
from backend.core.models import ToolResult


class GuardianAPI(BaseAPI):
    BASE_URL = "https://content.guardianapis.com/"

    API_KEY = (
        settings.guardian_api_key.get_secret_value()
        if settings.guardian_api_key
        else None
    )
    API_KEY_PARAM = "api-key"
    KEY_SETTING = "GUARDIAN_API_KEY"

    # El idioma que se dice de cada noticia (#263). No se pide: The Guardian
    # publica en inglés, que es lo que la pantalla daba por hecho de todas.
    LANGUAGE = ENGLISH

    RATE_CALLS = 60
    RATE_PERIOD = 60

    async def search_articles(
        self, topic: str | None = None, days: int = 7
    ) -> ToolResult:
        """Buscar artículos de The Guardian.


        Args:
            topic (str, optional): tema a buscar. Se resuelve a un tag de The Guardian
                (vía /tags) para filtrar con precisión; si no hay tag, o si el suyo no
                trae nada, se usa como búsqueda libre `q` (fallback). Si se omite,
                devuelve lo más reciente. Defaults to None.

            days (int, optional): número de días hacia atrás desde hoy para acotar la
                búsqueda. Defaults to 7.

        Params enviados:
            - from-date: YYYY-MM-DD
            - tag: <id> si /tags encuentra uno para `topic`; si no, q: <topic> (fallback)
            - q: <topic> en una segunda búsqueda, si con el tag no hubo resultados

        Respuesta de llamada a endpoint (campos consumidos):
            response.results[].webUrl    → url
            response.results[].webTitle  → title
            response.results[].webPublicationDate   → date
            response.results[].fields.trailText   → content
            (`LANGUAGE`, siempre inglés)  → language

        Returns:
            ToolResult.ok([{title, url, date, content, language}, ...]) si hay artículos.
            ToolResult.fail("No articles found") si results está vacío o ausente.
            El error de `make_request`, tal cual, si la petición falla o si
                falta la clave (sin llamar a la API).
        """
        # UTC explícito, no la zona de la máquina: en Docker el contenedor va en
        # UTC y el equipo de desarrollo no, así que `date.today()` desplazaría la
        # ventana de búsqueda un día cerca de medianoche según dónde se ejecute.
        today = datetime.now(UTC).date()
        new_date = today - timedelta(days=days)
        params = {"from-date": new_date, "show-fields": "trailText"}
        tag_id = None
        if topic:  # Usa buscador de tags
            tag_id = await self._find_tag(topic)
            if tag_id:
                params["tag"] = tag_id
            else:
                params["q"] = topic  # fallback

        endpoint = "search"
        response = await self.make_request(endpoint, "get", params)

        # Con tema, con etiqueta y sin nada: la etiqueta está muerta —una serie
        # cerrada, una sección vacía esa semana— y se repite con la búsqueda
        # libre, menos precisa (#47) pero con noticias (#196).
        if topic and tag_id and response.success and not self._results(response):
            params.pop("tag")
            params["q"] = topic
            response = await self.make_request(endpoint, "get", params)

        # Un fallo NO es «no hay noticias». El mensaje de `make_request` ya es
        # público (#89), y el agente decide con él: creyendo que no hay nada,
        # gastaría cuota probando otros temas (#196).
        if not response.success:
            return response

        results = self._results(response)

        if not results:
            return ToolResult.fail("No articles found")

        articles = [
            {
                "title": article.get("webTitle"),
                "url": article.get("webUrl"),
                "date": article.get("webPublicationDate"),
                "content": article.get("fields", {}).get("trailText"),
                "language": self.LANGUAGE,
            }
            for article in results
        ]

        return ToolResult.ok(articles)

    @staticmethod
    def _results(response: ToolResult) -> list:
        """Los artículos de una respuesta de `/search`; vacía si no trae ninguno."""
        if not response.has_content():
            return []
        return response.unwrap().get("response", {}).get("results") or []

    # Busqueda por tags especifica de The guardian

    # Fix: No coger tags[0] ya que suelen ser niches, para tema principal sistema X/X
    # (#196: ninguna de las dos garantiza noticias —`weather/weather` no tenía
    # ninguna en una semana—; de eso se ocupa la vuelta a `q=` de arriba.)
    async def _find_tag(self, topic: str) -> str | None:
        result = await self.make_request("tags", "get", {"q": topic, "page-size": 10})
        # `has_content()` y no `success`: un éxito sin cuerpo llegaba hasta el
        # `.get` y reventaba con un AttributeError sobre None.
        if not result.has_content():
            return None
        tags = result.unwrap().get("response", {}).get("results", [])
        if not tags:
            return None

        for t in tags:
            parts = t.get("id", "").split("/")  # Divid parts por /
            if len(parts) == 2 and parts[0] == parts[1]:  # Si las dos coinciden
                return t.get("id")
        return tags[0].get("id")

    def _read_quota(self, response):
        val = response.headers.get("x-ratelimit-remaining-day")
        self._remaining = int(val) if val is not None else None
