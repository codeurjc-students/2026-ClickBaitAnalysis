"""Pruebas del sondeo de salud.

Hay dos capas y responden preguntas distintas. Las de aquí usan `respx` y no
tocan la red: comprueban que `_probe` **interpreta** bien lo que recibe. La
marcada como `integration`, al final, comprueba que las URLs reales siguen
existiendo — otra pregunta, y por eso se conserva.

Hasta #138 sólo estaba la segunda, así que el CI —que corre
`-m "not integration"`— deseleccionaba la única prueba de `_probe` que había: el
cuerpo de la función no se ejecutaba nunca donde importa, y con él las dos ramas
que deciden si una integración responde.
"""

import asyncio
import json

import httpx
import pytest
import respx
from pydantic import SecretStr

from backend.config.settings import settings
from backend.core import health
from backend.core.health import PROBES, _aggregate_status, _probe, check_health

URL = "https://ejemplo.invalido/sonda"


@pytest.fixture(autouse=True)
def _test_keys_if_missing(request, monkeypatch):
    """Desde #259 las claves son opcionales y el CI no las trae: sin ellas, la
    sonda de Guardian y la de NYT no preguntan. Las pruebas que hacen de esas
    APIs con `respx` reciben unas de prueba; unas de verdad no se tocan, y las
    `integration` van con las que haya."""
    if request.node.get_closest_marker("integration"):
        return
    for field in health.KEY_SETTINGS.values():
        if not getattr(settings, field):
            monkeypatch.setattr(settings, field, SecretStr(f"{field}-de-prueba-259"))


def test_aggregate_status_all_ok():
    integrations = {
        "weather": {"reachable": True, "error": None},
        "guardian": {"reachable": True, "error": None},
        "nyt": {"reachable": True, "error": None},
    }
    assert _aggregate_status(integrations) == "ok"


def test_aggregate_status_one_fails():
    integrations = {
        "weather": {"reachable": True, "error": None},
        "guardian": {"reachable": False, "error": "boom"},
        "nyt": {"reachable": True, "error": None},
    }
    assert _aggregate_status(integrations) == "degraded"


def test_aggregate_status_some_fail():
    integrations = {
        "weather": {"reachable": False, "error": "boom"},
        "guardian": {"reachable": False, "error": "boom"},
        "nyt": {"reachable": True, "error": None},
    }
    assert _aggregate_status(integrations) == "degraded"


def test_aggregate_status_all_fail():
    integrations = {
        "weather": {"reachable": False, "error": "boom"},
        "guardian": {"reachable": False, "error": "boom"},
        "nyt": {"reachable": False, "error": "boom"},
    }
    assert _aggregate_status(integrations) == "down"


# ----- `_probe`: qué se considera «responde» -----


@pytest.mark.asyncio
async def test_a_correct_response_is_reachable():
    with respx.mock:
        respx.get(URL).mock(return_value=httpx.Response(200, json={}))

        assert await _probe(URL) == {"reachable": True, "error": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [404, 500])
async def test_an_error_code_is_not_reachable(code):
    """El `raise_for_status()` es lo que impide tratar un 4xx o un 5xx como
    respuesta aceptable: la API contestó, pero no sirve."""
    with respx.mock:
        respx.get(URL).mock(return_value=httpx.Response(code))

        result = await _probe(URL)

    assert result["reachable"] is False
    assert result["error"]


@pytest.mark.asyncio
async def test_a_network_failure_is_not_reachable():
    """La otra rama: no hay respuesta que interpretar, no llega la conexión.

    Hasta #163 este test exigía lo contrario de la última línea: que el texto de
    la excepción llegara a la respuesta. Es justo lo que filtraba la clave.
    """
    with respx.mock:
        respx.get(URL).mock(side_effect=httpx.ConnectError("sin ruta al host"))

        result = await _probe(URL)

    assert result["reachable"] is False
    assert result["error"] == "ConnectError"
    assert "sin ruta al host" not in result["error"]


@pytest.mark.asyncio
async def test_a_timeout_says_what_it_is():
    """Medido el 2026-09-17: `str()` de un timeout de httpx es una cadena VACÍA,
    y el indicador trataba ese error como «sin detalle»."""
    with respx.mock:
        respx.get(URL).mock(side_effect=httpx.ConnectTimeout(""))

        result = await _probe(URL)

    assert result["error"] == "ConnectTimeout"


# ----- La clave no sale por la respuesta (#163) -----

KEY_SETTING = "clave-de-prueba-7f3a9c"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (401, "HTTP 401 Unauthorized"),
        (429, "HTTP 429 Too Many Requests"),
        (500, "HTTP 500 Internal Server Error"),
    ],
)
async def test_an_http_error_says_the_code_and_not_the_url(code, expected):
    """El mensaje de httpx para un 4xx o 5xx lleva la URL entera, y Guardian y
    NYT llevan la clave en ella. Con una clave válida esto no desaparece: pasa
    cada vez que la API responde con error, un 429 por cuota incluido."""
    with respx.mock:
        respx.get(URL).mock(return_value=httpx.Response(code))

        result = await _probe(URL, {"api-key": KEY_SETTING})

    assert result["error"] == expected
    assert KEY_SETTING not in result["error"]


@pytest.mark.asyncio
async def test_check_health_does_not_publish_the_configured_keys(monkeypatch):
    """La prueba que fija el arreglo, sobre la respuesta ENTERA: cualquier campo
    que se añada mañana queda cubierto sin tener que acordarse de él. Con una
    clave conocida en cada sonda que la lleva; hasta #259 las leía de `PROBES`,
    que desde entonces no las guarda, y sin esto pasaría sin mirar nada."""
    keys = {
        field: f"{field}-que-no-puede-salir" for field in health.KEY_SETTINGS.values()
    }
    for field, key in keys.items():
        monkeypatch.setattr(settings, field, SecretStr(key))
    monkeypatch.setattr(settings, "health_cache_s", 0.0)

    with respx.mock:
        for configuration in PROBES.values():
            respx.get(configuration["url"]).mock(return_value=httpx.Response(401))

        health_json = json.dumps(await check_health())

    for key in keys.values():
        assert key not in health_json


@pytest.mark.asyncio
async def test_the_params_travel_in_the_request():
    """Las sondas de Guardian y NYT llevan su clave: sin ella, la API responde
    401 y la integración saldría caída estando viva."""
    with respx.mock:
        path = respx.get(URL).mock(return_value=httpx.Response(200, json={}))

        await _probe(URL, {"api-key": "una-clave"})

    assert path.calls.last.request.url.params["api-key"] == "una-clave"


# ----- `check_health`: el agregado -----


@pytest.mark.asyncio
async def test_check_health_probes_all_and_aggregates():
    """Una sola integración caída deja el sistema en `degraded`, no en `down`.

    Y las tres aparecen en el detalle: sin él, un semáforo en ámbar no dice
    CUÁL falla, que es lo único accionable.
    """
    with respx.mock:
        for name, configuration in PROBES.items():
            code = 500 if name == "guardian" else 200
            respx.get(configuration["url"]).mock(
                return_value=httpx.Response(code, json={})
            )

        health_json = await check_health()

    assert health_json["status"] == "degraded"
    assert set(health_json["integrations"]) == set(PROBES)
    assert health_json["integrations"]["guardian"]["reachable"] is False
    assert health_json["integrations"]["nyt"]["reachable"] is True
    # La marca de tiempo lleva zona horaria: sin ella, dos despliegues en husos
    # distintos producirían historiales que no se pueden ordenar entre sí.
    assert health_json["timestamp"].endswith("+00:00")


@pytest.mark.asyncio
async def test_an_api_without_key_shows_as_not_configured_without_asking(monkeypatch):
    """#259: la clave es opcional. Sin ella la sonda no pregunta —la API
    respondería 401, que parece una caída— y dice lo que pasa de verdad. Las
    demás se sondean igual, y el sistema queda `degraded`, no `down`."""
    monkeypatch.setattr(settings, "guardian_api_key", None)
    monkeypatch.setattr(settings, "health_cache_s", 0.0)
    # Las rutas, en el enrutador de ESTE `with`: con argumentos, `respx.mock`
    # crea uno nuevo, y `respx.get` las dejaría en el global, para las demás.
    with respx.mock(assert_all_called=False) as router:
        paths = {
            name: router.get(configuration["url"]).mock(
                return_value=httpx.Response(200, json={})
            )
            for name, configuration in PROBES.items()
        }

        health_json = await check_health()

    assert not paths["guardian"].called
    assert health_json["integrations"]["guardian"] == {
        "reachable": False,
        "error": "no configurada",
    }
    assert health_json["integrations"]["nyt"]["reachable"] is True
    assert health_json["status"] == "degraded"


# ----- La caché del sondeo (#169) -----


class FakeClock:
    """Ocupa el sitio del módulo `time` dentro de `health`.

    Sólo se le pide `monotonic`, así que basta con eso. Se sustituye el atributo
    del módulo y no la función global: un test que retrase el reloj de todo el
    proceso es un test que estropea a los demás.
    """

    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now


def _responding_probes() -> list:
    """Las tres APIs contestando 200. Se llama DENTRO de `respx.mock`."""
    return [
        respx.get(configuration["url"]).mock(return_value=httpx.Response(200, json={}))
        for configuration in PROBES.values()
    ]


@pytest.mark.asyncio
async def test_two_consecutive_probes_ask_only_once(monkeypatch):
    """Lo ÚNICO que acota la cuota diaria de NYT (#169).

    El límite de velocidad reparte el abuso entre clientes, pero cien clientes
    distintos agotan las 500 llamadas igual. Esto no depende de cuántos sean.
    """
    monkeypatch.setattr(settings, "health_cache_s", 30.0)
    health.forget_probe()

    with respx.mock:
        paths = _responding_probes()
        first = await check_health()
        second = await check_health()

    assert [path.call_count for path in paths] == [1, 1, 1]
    # Con el MISMO `timestamp`: una respuesta cacheada dice su propia edad en
    # vez de fingir que se acaba de sondear. Por eso no hizo falta tocar el
    # contrato para que la interfaz pueda decidir si le vale.
    assert second["timestamp"] == first["timestamp"]


@pytest.mark.asyncio
async def test_after_the_deadline_it_probes_again(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(health, "time", clock)
    monkeypatch.setattr(settings, "health_cache_s", 30.0)
    health.forget_probe()

    with respx.mock:
        paths = _responding_probes()
        await check_health()
        clock.now += 31
        await check_health()

    assert [path.call_count for path in paths] == [2, 2, 2]


@pytest.mark.asyncio
async def test_ten_simultaneous_requests_probe_only_once(monkeypatch):
    """El caso que de verdad dispara la cuota: varias pantallas a la vez.

    Sin el cerrojo, las diez encontrarían la caché vacía antes de que la primera
    terminara y saldrían treinta peticiones externas en lugar de tres.
    """
    monkeypatch.setattr(settings, "health_cache_s", 30.0)
    health.forget_probe()

    with respx.mock:
        paths = _responding_probes()
        results = await asyncio.gather(*(check_health() for _ in range(10)))

    assert [path.call_count for path in paths] == [1, 1, 1]
    assert all(result == results[0] for result in results)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(PROBES))
async def test_probe_reaches_api(name):
    if name in health.KEY_SETTINGS and not getattr(settings, health.KEY_SETTINGS[name]):
        pytest.skip(f"sin {health.KEY_SETTINGS[name].upper()}")
    result = await health._probe_one(name)
    assert result["reachable"] is True
    assert result["error"] is None
