"""Pruebas de `describe_error`: la regla de #163, los casos medidos en #164 y
el 402 de Hugging Face sin crédito (#236)."""

import httpx
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData

from backend.core.errors import (
    describe_error,
    describe_http_response,
    public_message,
)

URL_WITH_SECRET = "https://ejemplo.invalido/search?api-key=clave-de-prueba-7f3a9c"


def _error_http(code: int) -> httpx.HTTPStatusError:
    """Un error HTTP como el de httpx, con la URL —y la clave— en su texto."""
    request = httpx.Request("GET", URL_WITH_SECRET)
    response = httpx.Response(code, request=request)
    return httpx.HTTPStatusError(
        f"Client error for url '{URL_WITH_SECRET}'",
        request=request,
        response=response,
    )


def test_an_http_error_gives_code_and_name_without_the_url():
    reason = describe_error(_error_http(421))

    assert reason == "HTTP 421 Misdirected Request"
    assert "clave-de-prueba" not in reason


def test_a_402_also_says_credit_is_missing():
    """«Payment Required» no le dice a quien lee la tarjeta qué ha pasado. Lo que
    pasa es que el proveedor no sirve la llamada porque la cuenta no tiene
    crédito: Hugging Face lo retiró de las cuentas gratuitas el 7 oct 2026, y
    la vía remota empezó a responder 402 (#236)."""
    reason = describe_http_response(_error_http(402))

    assert reason.startswith("HTTP 402 Payment Required")
    assert "falta de crédito" in reason
    assert "clave-de-prueba" not in reason


def test_a_code_understood_by_its_name_does_not_change():
    error = _error_http(503)

    assert describe_http_response(error) == describe_error(error)


def test_another_error_gives_its_type_name_and_not_its_text():
    reason = describe_error(httpx.ConnectError("All connection attempts failed"))

    assert reason == "ConnectError"


def test_opens_the_group_instead_of_describing_it():
    """Lo que enseñaba la pantalla de Sistema era el texto del grupo: «unhandled
    errors in a TaskGroup (1 sub-exception)», sin el motivo real."""
    group = ExceptionGroup("unhandled errors in a TaskGroup", [_error_http(421)])

    assert describe_error(group) == "HTTP 421 Misdirected Request"


def test_opens_nested_groups():
    """Medido: una ruta que no existe llega como un grupo DENTRO de otro."""
    session_terminated = McpError(ErrorData(code=-32000, message="Session terminated"))
    group = ExceptionGroup(
        "exterior", [ExceptionGroup("interior", [session_terminated])]
    )

    assert describe_error(group) == "McpError"


def test_a_timeout_arrives_without_a_group():
    """Medido: un servidor que acepta la conexión y no contesta da un
    `TimeoutError` suelto, no envuelto."""
    assert describe_error(TimeoutError()) == "TimeoutError"


def test_the_public_message_says_neither_the_type_nor_the_library_text():
    """La diferencia con `describe_error`: éste lo lee quien mira un resultado,
    no quien inspecciona el sistema. Un `KeyError: 'is_clickbait'` le cuenta a un
    tercero cómo está estructurado el código (#89)."""
    reason = public_message(KeyError("is_clickbait"))

    assert reason.startswith("falló por un motivo no previsto")
    assert "KeyError" not in reason
    assert "is_clickbait" not in reason


def test_the_families_that_change_what_the_reader_can_do():
    """Tres familias, porque tres respuestas distintas: esperar, mirar si el
    servicio está caído, o mirar el log."""
    assert public_message(TimeoutError()) == "tardó demasiado en responder"
    assert public_message(httpx.ConnectTimeout("")) == "tardó demasiado en responder", (
        "un timeout de httpx hereda de TransportError: el orden de comprobación importa"
    )
    assert (
        public_message(httpx.ConnectError("sin ruta"))
        == "no pudo contactar con el servicio externo"
    )
    assert (
        public_message(_error_http(503))
        == "recibió un HTTP 503 Service Unavailable del servicio externo"
    )


def test_the_public_message_also_opens_groups():
    group = ExceptionGroup("varios", [_error_http(503), TimeoutError()])

    assert public_message(group) == (
        "recibió un HTTP 503 Service Unavailable del servicio externo, "
        "tardó demasiado en responder"
    )


def test_several_errors_join_their_reasons_without_repeats_and_in_order():
    group = ExceptionGroup(
        "varios",
        [httpx.ConnectError("uno"), TimeoutError(), httpx.ConnectError("dos")],
    )

    assert describe_error(group) == "ConnectError, TimeoutError"
