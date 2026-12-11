"""Que un servidor MCP lento no cuelgue la petición.

Antes de esto, una herramienta que tardaba más que su timeout **no fallaba: se
colgaba para siempre**. Medido — la tool terminó en el servidor con éxito a los
151 s mientras la API llevaba seis minutos con la conexión abierta y 0 % de CPU.

Hay dos ficheros de test y prueban cosas distintas a propósito:

- **Éste**, rápido: sustituye la sesión por una que duerme, así que corre en
  milisegundos y entra en el CI. Prueba **la traducción** — que un timeout acaba
  en un 504 y no en un 500 ni en un `status: error`.
- **`tests/integration/test_timeout_real.py`**, marcado `integration`: levanta un
  servidor MCP de verdad con una tool lenta. Prueba **el mecanismo** — que
  `asyncio.timeout` corta donde el timeout de httpx no cortaba.

El rápido no vale por sí solo: si sustituyes la sesión, ya no estás probando la
capa que tenía el fallo. Y el fiel no puede ir en el CI porque tarda segundos por
escenario. Cada uno cubre lo que el otro no.
"""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.api import app as app_mod
from backend.api.app import app
from backend.api.execute import execute_tool
from backend.core.mcp import tools as mcp_tools
from backend.core.mcp.tools import InvalidArguments, ToolNotFound, ToolTimeout

client = TestClient(app)


@pytest.fixture
def slow_session(monkeypatch):
    """Una sesión MCP que tarda más de la cuenta, sin levantar nada.

    Reproduce la forma en que el fallo llega de verdad: el `TimeoutError` sale
    **envuelto en dos ExceptionGroup**, uno por cada task group de anyio
    (`streamable_http_client` y `ClientSession`). Es lo que hace que un
    `except TimeoutError` normal no lo capture.
    """

    def install(nesting: int = 2):
        async def fake_attempt(url, name, arguments, timeout):
            exc: BaseException = TimeoutError()
            for _ in range(nesting):
                exc = ExceptionGroup("unhandled errors in a TaskGroup", [exc])
            raise exc

        monkeypatch.setattr(mcp_tools, "_attempt", fake_attempt)

    return install


# ----- la traducción a HTTP -----


def test_a_timeout_returns_504(slow_session):
    """504 y no 500: la petición era correcta, lo que falló fue la espera."""
    slow_session()

    response = client.post("/tools/detect_clickbait/execute", json={"arguments": {}})

    assert response.status_code == 504


def test_the_504_says_it_may_still_be_running(slow_session):
    """El detalle importa porque el trabajo PUEDE haber salido bien: al agotarse
    la espera la herramienta sigue corriendo al otro lado. Decir «el análisis
    falló» sería mentir."""
    slow_session()

    detail = client.post(
        "/tools/detect_clickbait/execute", json={"arguments": {}}
    ).json()["detail"]

    assert "detect_clickbait" in detail
    assert "ejecutándose" in detail


def test_it_is_not_confused_with_a_failing_tool(slow_session):
    """Un timeout NO es un `status: error`. Aquel significa «se ejecutó y falló»
    y sale con 200; éste significa «dejamos de esperar» y sale con 504."""
    slow_session()

    response = client.post("/tools/detect_clickbait/execute", json={"arguments": {}})

    assert response.status_code != 200
    assert "status" not in response.json()


# ----- el desenvuelto del ExceptionGroup -----


@pytest.mark.parametrize("layers", [0, 1, 2, 3])
def test_it_is_recognized_at_any_depth(slow_session, layers):
    """`except*` compara por tipo a cualquier nivel del árbol, así que da igual
    cuántos task groups anidados ponga la librería. Hoy son dos; el test fija que
    seguirá funcionando si mañana son tres — o ninguno."""
    slow_session(nesting=layers)

    with pytest.raises(ToolTimeout):
        asyncio.run(execute_tool("detect_clickbait", {}))


@pytest.mark.parametrize("layers", [0, 2])
def test_an_httpx_timeout_is_also_a_timeout(monkeypatch, layers):
    """El corte de httpx mide inactividad entre bytes: salta con un servidor que
    acepta la conexión y deja de enviar (ver `_attempt`). Es un timeout como el
    de `asyncio`, y la herramienta puede haber terminado igual, así que es un
    504. Hasta #292 salía como un 500: `httpx.TimeoutException` no hereda de
    `TimeoutError`, y con R1.8 habría caído en «el servidor no responde»,
    porque sí hereda de `httpx.TransportError`."""

    async def httpx_gives_up(url, name, arguments, timeout):
        exc: BaseException = httpx.ReadTimeout("sin datos")
        for _ in range(layers):
            exc = ExceptionGroup("unhandled errors in a TaskGroup", [exc])
        raise exc

    monkeypatch.setattr(mcp_tools, "_attempt", httpx_gives_up)

    with pytest.raises(ToolTimeout):
        asyncio.run(execute_tool("detect_clickbait", {}))


def test_other_failures_follow_their_own_path(monkeypatch):
    """El desenvuelto no puede tragarse cualquier cosa: un fallo que no sea de
    tiempo tiene que seguir subiendo tal cual."""

    async def blows_up(url, name, arguments, timeout):
        raise ExceptionGroup(
            "unhandled errors in a TaskGroup", [ValueError("otra cosa")]
        )

    monkeypatch.setattr(mcp_tools, "_attempt", blows_up)

    with pytest.raises(BaseExceptionGroup):
        asyncio.run(execute_tool("detect_clickbait", {}))


# ----- que no se rompió lo de antes -----


def test_the_other_categories_do_not_change(monkeypatch):
    """404 y 422 seguían funcionando; el 504 se añade, no sustituye.

    Hasta la revisión de antes de congelar sólo se comprobaba el 404.
    """

    async def does_not_exist(name, arguments):
        raise ToolNotFound(name)

    async def does_not_fit(name, arguments):
        raise InvalidArguments("headline: 42 is not of type 'string'")

    monkeypatch.setattr(app_mod, "execute_tool", does_not_exist)
    assert (
        client.post("/tools/inventada/execute", json={"arguments": {}}).status_code
        == 404
    )
    monkeypatch.setattr(app_mod, "execute_tool", does_not_fit)
    assert (
        client.post(
            "/tools/detect_clickbait/execute", json={"arguments": {}}
        ).status_code
        == 422
    )


def test_the_contract_declares_the_four_endings(monkeypatch):
    """Que ocurran no basta: tienen que estar PUBLICADOS (#129).

    El cliente de Angular se genera del contrato, así que un código que sólo
    vive en el `raise` obliga a leer `app.py`. Aquí son cuatro y significan
    cosas distintas: el 404 es que la herramienta no existe, el 422 que los
    argumentos no encajan en su esquema, el 503 que el servidor MCP no responde
    (#292), y el 504 que se agotó la espera — que **no** es que la herramienta
    fallara: en #113 terminó bien a los 151 s con la API ya desistida.

    (El 200 con `status: error` no aparece aquí porque no es un final aparte:
    la petición fue correcta y la respuesta es un `ExecuteResponse` normal.)
    """
    responses = client.get("/openapi.json").json()["paths"]["/tools/{name}/execute"][
        "post"
    ]["responses"]

    assert {"404", "422", "503", "504"} <= set(responses)
    assert "no responde" in responses["503"]["description"]
    assert "espera" in responses["504"]["description"]
