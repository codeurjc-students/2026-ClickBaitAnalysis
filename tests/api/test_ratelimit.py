"""Tests del límite de velocidad de las peticiones entrantes (R12.4, #169).

**Ninguno duerme.** El criterio de la issue lo pide explícitamente, y no es
manía: comprobar que una ventana de un minuto se vacía esperando un minuto
convierte la suite en algo que ya nadie ejecuta en cada cambio. Por eso
`RateLimiter` recibe su reloj, y aquí se le da uno que sólo avanza cuando se lo
mandan.

Hay dos capas, y responden preguntas distintas. La de arriba prueba la cuenta
—cuántas caben, cuánto hay que esperar, quién es quién— sin HTTP de por medio.
La de abajo prueba lo que sólo se ve a través de la aplicación montada: qué
código sale, qué cabeceras lleva y que las rutas baratas no caen con las caras.
"""

import pytest
from fastapi.testclient import TestClient

from backend.analysis.domain import AnalyzeResponse, OverallVerdict
from backend.api import app as app_mod
from backend.api import ratelimit
from backend.api.app import app
from backend.api.ratelimit import EXPENSIVE, POLLING, REST, Budget, RateLimiter
from backend.config.settings import settings


class Stopwatch:
    """Un reloj que sólo avanza cuando se lo mandan."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ----- La cuenta -----


def test_those_within_budget_pass_and_the_next_must_wait():
    limiter = RateLimiter({REST: Budget(3, 60.0)}, clock=Stopwatch())

    allowed = [limiter.consume("10.0.0.1", REST) for _ in range(3)]

    assert allowed == [None, None, None]
    assert limiter.consume("10.0.0.1", REST) == pytest.approx(60.0)


def test_the_wait_lasts_until_the_oldest_expires():
    """Lo que hace exacto el `Retry-After`, y la razón de la ventana deslizante.

    Con un cubo de fichas el número sería una estimación del ritmo de recarga;
    aquí es el instante en que vuelve a haber sitio de verdad.
    """
    stopwatch = Stopwatch()
    limiter = RateLimiter({REST: Budget(2, 60.0)}, clock=stopwatch)

    limiter.consume("10.0.0.1", REST)
    stopwatch.advance(10)
    limiter.consume("10.0.0.1", REST)
    stopwatch.advance(5)

    assert limiter.consume("10.0.0.1", REST) == pytest.approx(45.0)


def test_after_leaving_the_window_it_fits_again():
    stopwatch = Stopwatch()
    limiter = RateLimiter({REST: Budget(2, 60.0)}, clock=stopwatch)

    limiter.consume("10.0.0.1", REST)
    limiter.consume("10.0.0.1", REST)
    assert limiter.consume("10.0.0.1", REST) is not None

    stopwatch.advance(60.1)

    assert limiter.consume("10.0.0.1", REST) is None


def test_each_client_has_its_own_count():
    """El criterio de #169: se limita al cliente, no al proxy entero."""
    limiter = RateLimiter({REST: Budget(1, 60.0)}, clock=Stopwatch())

    assert limiter.consume("10.0.0.1", REST) is None
    assert limiter.consume("10.0.0.1", REST) is not None
    assert limiter.consume("10.0.0.2", REST) is None


def test_each_group_has_its_own_count():
    """Agotar lo caro no puede dejar sin nada a lo barato."""
    limiter = RateLimiter(
        {EXPENSIVE: Budget(1, 60.0), REST: Budget(3, 60.0)},
        clock=Stopwatch(),
    )

    limiter.consume("10.0.0.1", EXPENSIVE)

    assert limiter.consume("10.0.0.1", EXPENSIVE) is not None
    assert limiter.consume("10.0.0.1", REST) is None


def test_forgets_clients_that_stopped_coming():
    """Sin poda, el diccionario crece con cada IP que pase por delante."""
    stopwatch = Stopwatch()
    limiter = RateLimiter({REST: Budget(5, 60.0)}, clock=stopwatch, prune_from=3)

    for number in range(3):
        limiter.consume(f"10.0.0.{number}", REST)
    assert limiter.tracked == 3

    stopwatch.advance(61)
    limiter.consume("10.0.0.99", REST)

    assert limiter.tracked == 1


@pytest.mark.parametrize(
    ("path", "root", "expected"),
    [
        # Lo que llega en el despliegue: Caddy quita `/api` y uvicorn lo repone
        # en el `scope` por el `--root-path`.
        ("/api/health", "/api", "/health"),
        (
            "/api/tools/detect_clickbait/execute",
            "/api",
            "/tools/detect_clickbait/execute",
        ),
        # Sin montar: en desarrollo y en los tests no hay raíz que quitar.
        ("/health", "", "/health"),
        # La raíz a secas se queda en algo, no en cadena vacía.
        ("/api", "/api", "/"),
        # Y el prefijo sólo cuenta si acaba donde acaba un segmento.
        ("/apidocumentos", "/api", "/apidocumentos"),
    ],
)
def test_the_mount_prefix_is_removed_whole_or_not_at_all(path, root, expected):
    assert ratelimit.without_mount_prefix(path, root) == expected


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("POST", "/analyze", EXPENSIVE),
        ("POST", "/tools/detect_clickbait/execute", EXPENSIVE),
        ("GET", "/health", POLLING),
        ("GET", "/tools", REST),
        ("GET", "/history", REST),
        ("GET", "/history/7", REST),
        # Cada conversación ocupa la GPU; sondearla sólo lee memoria (#189).
        ("POST", "/chat", EXPENSIVE),
        ("GET", "/chat/Zk3v9QeLx2Wm8TqRy4Ha", REST),
        ("GET", "/chat/Zk3v9QeLx2Wm8TqRy4Ha/events", REST),
        ("GET", "/agent", REST),
        # Exenta: la comprobación previa de CORS la hace el navegador solo y no
        # cuesta nada. Un 429 ahí llegaría a la pantalla como un fallo de CORS,
        # o sea, como «no hay API» — el diagnóstico equivocado.
        ("OPTIONS", "/analyze", None),
    ],
)
def test_each_route_falls_into_its_group(method, path, expected):
    assert ratelimit.group_of(method, path) == expected


# ----- A través de la aplicación -----

client = TestClient(app, client=("10.0.0.1", 40000))
other_client = TestClient(app, client=("10.0.0.2", 40000))


@pytest.fixture
def limit(monkeypatch):
    """Enciende el limitador con presupuestos diminutos.

    Encendido, porque la suite entera lo apaga (ver `tests/conftest.py`), y
    diminutos para no hacer sesenta peticiones por test.
    """
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_analyze", 2)
    monkeypatch.setattr(settings, "rate_limit_health", 2)
    monkeypatch.setattr(settings, "rate_limit_default", 3)
    ratelimit.reset_limiter()
    yield
    ratelimit.reset_limiter()


@pytest.fixture
def analysis(monkeypatch):
    """Sustituye la orquestación: aquí no se prueba analizar, sino contar."""

    async def fake_analyze(request):
        return AnalyzeResponse(
            headline=request.headline,
            content=None,
            language="en",
            signals=[],
            dimensions=[],
            verdict=OverallVerdict.NO_DATA,
        )

    monkeypatch.setattr(app_mod, "analyze", fake_analyze)


def test_when_exceeded_it_answers_429_saying_how_long_to_wait(limit):
    for _ in range(3):
        assert client.get("/history").status_code == 200

    response = client.get("/history")

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1
    assert "Vuelve a intentarlo" in response.json()["detail"]


def test_cheap_routes_do_not_fall_with_expensive_ones(limit, analysis):
    """El tercer criterio de #169, y el motivo de que haya tres presupuestos."""
    for _ in range(2):
        assert (
            client.post("/analyze", json={"headline": "Un titular"}).status_code == 200
        )

    exhausted = client.post("/analyze", json={"headline": "Un titular"})

    assert exhausted.status_code == 429
    assert client.get("/history").status_code == 200


def test_each_client_has_its_quota_over_http_too(limit):
    for _ in range(3):
        client.get("/history")
    assert client.get("/history").status_code == 429

    assert other_client.get("/history").status_code == 200


def test_the_429_comes_with_cors_headers(limit):
    """Lo que decide el ORDEN en que se registran los middlewares.

    Con el limitador por fuera del de CORS, esta respuesta no llevaría
    `Access-Control-Allow-Origin`: el navegador la daría por bloqueada y la
    pantalla diría «no se pudo contactar con la API» en vez del límite. Y sin
    `expose-headers`, el JavaScript vería el 429 pero no cuánto esperar.
    """
    headers = {"Origin": settings.cors_origins[0]}
    for _ in range(3):
        client.get("/history", headers=headers)

    response = client.get("/history", headers=headers)

    assert response.status_code == 429
    assert response.headers["access-control-allow-origin"] == settings.cors_origins[0]
    assert "Retry-After" in response.headers["access-control-expose-headers"]


def test_the_cors_preflight_does_not_spend_budget(limit, analysis):
    """Doble red: el middleware de CORS responde al *preflight* antes de que
    llegue aquí, y aun así `group_of` lo exime. Las dos cosas dicen lo mismo a
    propósito — la segunda deja de ser redundante el día que alguien cambie el
    orden de los middlewares."""
    preflight = {
        "Origin": settings.cors_origins[0],
        "Access-Control-Request-Method": "POST",
    }
    for _ in range(5):
        assert client.options("/analyze", headers=preflight).status_code == 200

    assert client.post("/analyze", json={"headline": "Un titular"}).status_code == 200


def test_all_routes_declare_the_429():
    """El contrato tiene que decirlo en TODAS, porque ninguna está exenta.

    Se declara una sola vez, en el constructor de `FastAPI`, y por eso lo que
    hay que vigilar no es que alguien se olvide en una ruta nueva —ya no puede—
    sino que nadie quite esa declaración global.
    """
    operations = [
        operation
        for methods in app.openapi()["paths"].values()
        for operation in methods.values()
    ]

    assert operations
    for operation in operations:
        assert "429" in operation["responses"], operation["summary"]


# Detrás de Caddy, uvicorn arranca con `--root-path /api`, y ahí pasa algo que
# no se ve desde la suite: **el prefijo vuelve al `scope`**. Medido en la
# máquina 1 con uvicorn 0.41.0, una petición a `/health` llega a la aplicación
# como `path="/api/health"`; el enrutado de Starlette le quita el prefijo
# después, pero un middleware corre ANTES de eso. La primera versión comparaba
# con `/analyze` y en el despliegue todo caía en el grupo barato — con los 42
# tests en verde, porque el `TestClient` no montaba nada.
mounted_client = TestClient(app, client=("10.0.0.3", 40000), root_path="/api")


def test_the_mount_prefix_does_not_mislead_the_classifier(limit, analysis):
    for _ in range(2):
        assert (
            mounted_client.post(
                "/api/analyze", json={"headline": "Un titular"}
            ).status_code
            == 200
        )

    exhausted = mounted_client.post("/api/analyze", json={"headline": "Un titular"})

    assert exhausted.status_code == 429


def test_when_off_it_limits_nothing(monkeypatch):
    """Lo que hace que el resto de la suite no tenga que saber de esto."""
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    ratelimit.reset_limiter()

    for _ in range(10):
        assert client.get("/history").status_code == 200
