"""La regla de la clave de `BaseAPI` (#259).

Las pruebas de cada cliente comprueban su caso; éstas, la regla misma, con dos
clientes de mentira: uno que declara `KEY_SETTING` y otro que no, como el del tiempo
u Ollama. La regla vive en `make_request`, por donde pasa toda petición, para
que ningún método —tampoco uno nuevo— pueda olvidarla.
"""

import pytest
import respx
from httpx import Response
from structlog.testing import capture_logs

from backend.core.base_api import BaseAPI

URL = "https://ejemplo.invalido/"
TEST_KEY = "clave-de-prueba-259"


class WithKey(BaseAPI):
    BASE_URL = URL
    KEY_SETTING = "EJEMPLO_API_KEY"


class WithoutKey(BaseAPI):
    BASE_URL = URL


@pytest.mark.asyncio
async def test_without_the_key_it_needs_it_does_not_hit_the_network():
    with respx.mock(assert_all_called=False) as router:
        path = router.get(f"{URL}datos").mock(return_value=Response(200, json={}))
        result = await WithKey().make_request("datos", "get")

    assert not path.called
    assert not result.success
    assert "EJEMPLO_API_KEY" in result.error


@pytest.mark.asyncio
async def test_with_the_key_it_requests_and_sends_it():
    client = WithKey()
    client.API_KEY = TEST_KEY
    with respx.mock(assert_all_called=False) as router:
        path = router.get(f"{URL}datos").mock(return_value=Response(200, json={}))
        result = await client.make_request("datos", "get")

    assert result.success
    assert path.calls.last.request.url.params["api-key"] == TEST_KEY


@pytest.mark.asyncio
async def test_an_api_that_needs_no_key_requests_without_it():
    """El tiempo y Ollama no declaran `KEY_SETTING`: la regla no les cambia nada."""
    with respx.mock(assert_all_called=False) as router:
        path = router.get(f"{URL}datos").mock(return_value=Response(200, json={}))
        result = await WithoutKey().make_request("datos", "get")

    assert path.called
    assert result.success


@pytest.mark.asyncio
async def test_an_unexpected_failure_leaves_its_traceback():
    """R10.2 (#292): un 200 que no es JSON no es un error HTTP ni de conexión,
    así que cae en el `except` genérico. Fuera sale la frase pública; al
    registro, hasta #292, sólo el tipo y el mensaje, sin la traza."""
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{URL}datos").mock(return_value=Response(200, text="no es json"))
        with capture_logs() as logged:
            result = await WithoutKey().make_request("datos", "get")

    assert not result.success
    assert "no previsto" in result.error
    failure = next(line for line in logged if line["event"] == "api.error")
    assert "Traceback (most recent call last)" in failure.get("traza", "")
    assert "JSONDecodeError" in failure.get("traza", "")
