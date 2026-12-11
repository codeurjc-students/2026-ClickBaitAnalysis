"""Tests de la ejecución de una herramienta — `POST /tools/{name}/execute`.

Mismo montaje que el catálogo: se sustituye `mcp_session._http_client` por uno
sobre `ASGITransport`, así que el protocolo se habla entero en el mismo proceso
y sin abrir puertos. Se usan sólo tools locales y deterministas: nada de red.
"""

from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.api import execute
from backend.api.app import app as api_app
from backend.api.schemas import ExecuteStatus
from backend.config.settings import settings
from backend.core.mcp import session as mcp_session
from backend.core.mcp.tools import InvalidArguments, ToolNotFound
from backend.core.models import ToolResult

_BASE = "http://127.0.0.1:8765"
_URL = f"{_BASE}/mcp"

# Un servidor MCP caído: el puerto 1 está cerrado, así que la conexión se
# rechaza al momento, sin red de verdad y sin esperar a ningún corte.
_DOWN = "http://127.0.0.1:1/mcp"


class _MixedTransport(httpx.AsyncBaseTransport):
    """El servidor en proceso para su dirección, y la red de verdad para las demás.

    Así un servidor caído falla como en producción —httpx no puede conectar y el
    cliente MCP lo envuelve en sus grupos— y no con una excepción fabricada, que
    es la trampa de #187: respx sustituye la causa, y la cadena que llega no es
    la de verdad.
    """

    def __init__(self, app):
        self._in_process = httpx.ASGITransport(app=app)
        self._network = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.port == 8765:
            return await self._in_process.handle_async_request(request)
        return await self._network.handle_async_request(request)

    async def aclose(self) -> None:
        await self._in_process.aclose()
        await self._network.aclose()


@asynccontextmanager
async def in_process_server(monkeypatch, mcp, servers=(_URL,)):
    app = mcp.streamable_http_app()

    # El gestor de sesiones de FastMCP arranca en el lifespan de la app, y
    # ASGITransport no lo ejecuta: hay que entrarlo a mano.
    async with app.router.lifespan_context(app):
        monkeypatch.setattr(
            mcp_session,
            "_http_client",
            lambda _timeout: httpx.AsyncClient(
                transport=_MixedTransport(app), base_url=_BASE
            ),
        )
        monkeypatch.setattr(settings, "mcp_servers", list(servers))
        yield


async def _execute(monkeypatch, mcp, name, arguments, servers=(_URL,)):
    """Ejecuta dentro del servidor en proceso y relanza los fallos FUERA.

    Si una excepción escapara atravesando `lifespan_context`, anyio la
    envolvería en un `ExceptionGroup` —el *lifespan* abre un task group— y
    `pytest.raises(InvalidArguments)` no la reconocería. Es artefacto del
    andamiaje, no del código: en producción la ruta no corre dentro del ciclo de
    vida del servidor MCP.
    """
    result = failure = None
    async with in_process_server(monkeypatch, mcp, servers):
        try:
            result = await execute.execute_tool(name, arguments)
        except Exception as exc:  # se relanza intacta más abajo
            failure = exc

    if failure is not None:
        raise failure
    return result


# ----- Camino correcto -----


@pytest.mark.asyncio
async def test_executes_and_returns_structured_data(monkeypatch, mcp_server):
    result = await _execute(
        monkeypatch,
        mcp_server,
        "detect_clickbait_lexical",
        {"headline": "10 Things You Won't Believe"},
    )

    assert result.status == ExecuteStatus.OK
    assert result.tool == "detect_clickbait_lexical"
    assert result.server == "tfg-mcp-server"
    # Estructurado, no una cadena que haya que parsear.
    assert result.data["is_clickbait"] is True
    assert result.detail is None


@pytest.mark.asyncio
async def test_a_text_output_arrives_wrapped_in_result(monkeypatch, mcp_server):
    # `describe_models` devuelve una lista, y el protocolo sólo deja sin
    # envolver los objetos: por eso llega bajo `result`. No es una carencia.
    result = await _execute(monkeypatch, mcp_server, "describe_models", {})

    assert result.status == ExecuteStatus.OK
    # Las cinco fichas en inglés, y en español la del lineal (#231) y la de la
    # dedicada (#242) y la del tono (#233).
    assert len(result.data["result"]) == 8


# ----- La herramienta se ejecuta y falla: 200 con status error -----


@pytest.mark.asyncio
async def test_a_tool_failure_is_not_an_http_error(monkeypatch, mcp_server):
    """La petición era correcta y el servidor la atendió; lo que falló es el
    análisis. Mismo criterio que en `/analyze`, donde una señal caída no tumba
    la respuesta.

    Esto sólo se puede distinguir desde que las tools **lanzan** en vez de
    devolver el error: antes llegaba por el mismo canal que un resultado válido.
    """
    result = await _execute(
        monkeypatch, mcp_server, "detect_clickbait_lexical", {"headline": "   "}
    )

    assert result.status == ExecuteStatus.ERROR
    assert result.data is None
    # El motivo real, no una queja genérica.
    assert "vacío" in result.detail


@pytest.mark.asyncio
async def test_the_reason_arrives_without_the_english_fastmcp_prefix(
    monkeypatch, mcp_server
):
    """#191: FastMCP antepone «Error executing tool <nombre>: » al mensaje de
    una herramienta que falla. El mensaje ya es público y está en castellano;
    el prefijo sólo repite el nombre en otro idioma, y salía por aquí, por la
    pantalla de Sistema y por la traza del agente."""
    result = await _execute(
        monkeypatch, mcp_server, "detect_clickbait_lexical", {"headline": "   "}
    )

    assert result.detail is not None
    assert not result.detail.startswith("Error executing tool")
    assert "vacío" in result.detail


# ----- Errores de la petición -----


@pytest.mark.asyncio
async def test_a_nonexistent_tool_is_404(monkeypatch, mcp_server):
    with pytest.raises(ToolNotFound):
        await _execute(monkeypatch, mcp_server, "no_existe", {})


@pytest.mark.asyncio
async def test_a_missing_argument_is_422(monkeypatch, mcp_server):
    with pytest.raises(InvalidArguments, match="headline"):
        await _execute(monkeypatch, mcp_server, "detect_clickbait_lexical", {})


@pytest.mark.asyncio
async def test_an_argument_of_the_wrong_type_is_422(monkeypatch, mcp_server):
    with pytest.raises(InvalidArguments):
        await _execute(
            monkeypatch, mcp_server, "detect_clickbait_lexical", {"headline": 42}
        )


@pytest.mark.asyncio
async def test_all_validation_problems_are_collected(monkeypatch, mcp_server):
    """Quien rellena un formulario prefiere corregirlo de una vez a descubrir
    los errores de uno en uno."""
    with pytest.raises(InvalidArguments) as error:
        await _execute(
            monkeypatch,
            mcp_server,
            "get_nyt_news",
            {"topic": 1, "days": 999},  # tipo malo y fuera de rango
        )

    assert "topic" in str(error.value)
    assert "days" in str(error.value)


@pytest.mark.asyncio
async def test_validation_happens_before_invoking(monkeypatch, mcp_server):
    """R4.5. Importa que sea *antes*: si validara MCP, un argumento mal escrito
    llegaría como fallo de ejecución y sería indistinguible de un análisis que
    salió mal — 200 con status error en vez del 422 que corresponde.
    """
    with pytest.raises(InvalidArguments):
        await _execute(
            monkeypatch, mcp_server, "detect_clickbait_lexical", {"headline": None}
        )


# ----- Un servidor MCP que no responde (R1.8, #292) -----


@pytest.mark.asyncio
async def test_a_down_server_in_front_does_not_prevent_execution(
    monkeypatch, mcp_server
):
    """Con varios servidores, la herramienta se busca en orden. Hasta #292, uno
    caído delante cortaba la búsqueda con su error de conexión, y nunca se
    llegaba al que la tiene: R1.8 pide seguir operando con los restantes."""
    result = await _execute(
        monkeypatch,
        mcp_server,
        "detect_clickbait_lexical",
        {"headline": "You Won't Believe What Happened Next"},
        servers=(_DOWN, _URL),
    )

    assert result.status == ExecuteStatus.OK


@pytest.mark.asyncio
async def test_without_the_tool_and_with_a_down_server_it_is_not_a_404(
    monkeypatch, mcp_server
):
    """Si la herramienta no está en los que respondieron, puede estar en el que
    no respondió: decir que no existe sería falso. Se dice que no responde."""
    from backend.core.mcp.tools import ServerUnavailable

    with pytest.raises(ServerUnavailable):
        await _execute(monkeypatch, mcp_server, "no_existe", {}, servers=(_URL, _DOWN))


def test_with_the_only_server_down_it_is_a_503_with_a_public_sentence(monkeypatch):
    """Hasta #292 era un 500 en texto plano: el error de conexión llega dentro de
    un `ExceptionGroup` y nadie lo capturaba. Es un 503, «el servicio no está
    disponible ahora», y la frase no nombra la excepción (#163)."""
    monkeypatch.setattr(settings, "mcp_servers", [_DOWN])
    client = TestClient(api_app, raise_server_exceptions=False)

    response = client.post(
        "/tools/detect_clickbait_lexical/execute",
        json={"arguments": {"headline": "You Won't Believe What Happened Next"}},
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "no responde" in detail
    assert "ConnectError" not in detail
    assert "TaskGroup" not in detail


def test_the_422_has_the_shape_the_contract_publishes(monkeypatch):
    """El contrato publica el 422 como `HTTPValidationError`, con `detail` como
    lista, y se respondía con una cadena. `detalleDeValidacion`, en el
    frontend, sólo lee la lista, así que Sistema enseñaba siempre la frase
    genérica, sin decir qué argumento no encajaba. Lo vio la revisión de antes
    de congelar: ninguna prueba HTTP vigilaba este 422."""
    problems = "days: 2.5 is not of type 'integer'"

    async def does_not_fit(name, arguments):
        raise InvalidArguments(problems)

    monkeypatch.setattr("backend.api.app.execute_tool", does_not_fit)
    client = TestClient(api_app)

    response = client.post(
        "/tools/get_nyt_news/execute", json={"arguments": {"days": 2.5}}
    )

    assert response.status_code == 422
    assert response.json() == {
        "detail": [
            {"loc": ["body", "arguments"], "msg": problems, "type": "value_error"}
        ]
    }


# ----- El texto vacío (R3.5) y lo que no se publica (R12.7), #292 -----


class _TrackingModel:
    """Un backend NLP que apunta con qué texto lo llaman, sin cargar nada."""

    def __init__(self):
        self.texts: list[str] = []

    async def classify(self, text: str, model: str) -> ToolResult:
        self.texts.append(text)
        return ToolResult.ok({"label": "neutral", "score": 0.5})


class _TrackingDetector:
    """Un detector de incoherencia que apunta con qué titular lo llaman."""

    def __init__(self):
        self.headlines: list[str] = []

    async def detect(self, headline: str, content: str) -> ToolResult:
        self.headlines.append(headline)
        return ToolResult.ok(
            {
                "similarity": 0.5,
                "incoherent": False,
                "threshold": 0.3,
                "headline": headline,
                "content": content,
            }
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "   "])
async def test_tone_rejects_empty_text_without_calling_the_model(
    monkeypatch, mcp_server, text
):
    """Hasta #292, `analyze_sentiment` clasificaba la cadena vacía: el detector
    de idioma la daba por inglés y el modelo devolvía una etiqueta de nada."""
    model = _TrackingModel()
    monkeypatch.setattr("backend.integrations.nlp.tool.get_nlp_backend", lambda: model)

    result = await _execute(
        monkeypatch, mcp_server, "analyze_sentiment", {"text": text}
    )

    assert result.status == ExecuteStatus.ERROR
    assert result.detail == "El texto está vacío o no es válido"
    assert model.texts == []


@pytest.mark.asyncio
@pytest.mark.parametrize("headline", ["", "   "])
async def test_incoherence_rejects_an_empty_headline_without_calling_the_model(
    monkeypatch, mcp_server, headline
):
    """Hasta #292 calculaba la similitud entre un titular vacío y el cuerpo."""
    detector = _TrackingDetector()
    monkeypatch.setattr(
        "backend.integrations.nlp.tool.get_incoherence_detector",
        lambda _language: detector,
    )

    result = await _execute(
        monkeypatch,
        mcp_server,
        "detect_clickbait_incoherence",
        {
            "headline": headline,
            "content": "The central bank kept interest rates unchanged on Tuesday.",
        },
    )

    assert result.status == ExecuteStatus.ERROR
    assert result.detail == "El titular está vacío o no es válido"
    assert detector.headlines == []


@pytest.mark.asyncio
@pytest.mark.parametrize("headline", ["", "   "])
async def test_the_full_analysis_rejects_an_empty_headline_with_its_sentence(
    monkeypatch, mcp_server, headline
):
    """Hasta #292, `analyze_headline` con un titular en blanco publicaba el error
    de validación de Pydantic entero: el nombre del modelo, la regla y la
    dirección de su documentación. Es el caso de R12.7 que se veía hoy."""
    result = await _execute(
        monkeypatch, mcp_server, "analyze_headline", {"headline": headline}
    )

    assert result.status == ExecuteStatus.ERROR
    assert result.detail == "El titular está vacío o no es válido"
    assert "AnalyzeRequest" not in result.detail


# ----- Lo que FastMCP genera fuera del decorador (R12.7), #301 -----


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_guardian_news", {"topic": "[1]"}),
        ("get_nyt_news", {"topic": '{"a": 1}'}),
        (
            "analyze_headline",
            {
                "headline": "You Won't Believe What Happened Next",
                "content": '{"cuerpo": 1}',
            },
        ),
    ],
    ids=["list-in-topic", "object-in-topic", "object-in-body"],
)
async def test_a_text_that_is_json_does_not_publish_the_pydantic_error(
    monkeypatch, mcp_server, tool, arguments
):
    """Hasta #301, FastMCP convertía en lista u objeto un texto opcional que
    fuera JSON (`pre_parse_json`), su modelo de argumentos lo rechazaba y el
    error de Pydantic salía entero: el modelo, el valor y la dirección de su
    documentación. Pasa antes de llamar a la herramienta, así que el decorador
    de #292 no lo ve. El texto cumple el esquema publicado: no es un 422."""
    result = await _execute(monkeypatch, mcp_server, tool, arguments)

    assert result.status == ExecuteStatus.ERROR
    assert result.detail is not None
    assert "validation error" not in result.detail
    assert "pydantic" not in result.detail.lower()
    assert "Arguments" not in result.detail
    assert "input_value" not in result.detail
    assert "no previsto" in result.detail


# ----- Los argumentos, en la respuesta y con ella en el historial (R9.2, #292) -----


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headline", ["You Won't Believe What Happened Next", "   "], ids=["ok", "error"]
)
async def test_the_response_carries_its_arguments(monkeypatch, mcp_server, headline):
    """R9.2 pide guardar los parámetros de cada ejecución, y el historial guarda
    la respuesta: hasta #292, un `get_guardian_news` no decía qué se buscó. Van
    también cuando la herramienta falla, que es cuando más hacen falta."""
    arguments = {"headline": headline}

    result = await _execute(
        monkeypatch, mcp_server, "detect_clickbait_lexical", arguments
    )

    assert result.arguments == arguments
