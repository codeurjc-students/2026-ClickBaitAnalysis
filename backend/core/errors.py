"""Cómo se describe un error en una salida pública.

**Dos funciones, porque hay dos destinatarios.** `describe_error` escribe para
quien INSPECCIONA el sistema —el detalle de `/health` y del catálogo, que la
interfaz marca como técnico— y da el código HTTP o el nombre del tipo.
`public_message` escribe para quien LEE UN RESULTADO —la tarjeta de una señal
caída (#89)— y no dice ni nombres de clase ni nada de cómo está hecho el
sistema por dentro: un `KeyError: 'is_clickbait'` le cuenta a un tercero cómo
está estructurado el código. Entre las dos, `describe_http_response` (#236)
da el código de una respuesta de error y, si su nombre no lo dice, qué
significa: lo usa `base_api.py`, cuyo mensaje lee los dos. Y `missing_key`
(#259), el fallo de una API que pide una clave que no está configurada. Y
`unexpected` (#301), lo mismo que `public_message` para lo imprevisto, para
quien no tiene una excepción que clasificar sino un texto que no se puede
publicar.

**La regla (#163): el texto de una excepción de librería no sale hacia fuera.**
Un 401 de httpx lleva la URL entera en su mensaje, y Guardian y NYT llevan la
clave en ella: `health.py` la publicó así por `GET /health`. Salida pública es
cualquier respuesta HTTP, cualquier cosa que pinte el frontend y cualquier
resultado de una tool MCP, que recibiría el LLM del agente.

Vive aquí y no en cada consumidor porque la usan dos capas —`core/health.py` y
`api/catalog.py`, y mañana el agente—, y escrita dos veces acabaría divergiendo.

Qué ve el catálogo cuando un servidor MCP no responde, medido el 2026-09-17
(#164), y por qué hacía falta abrir los grupos:

- nombre del servicio rechazado → grupo con `httpx.HTTPStatusError` (421)
- puerto cerrado o nombre inexistente → grupo con `httpx.ConnectError`
- ruta que no existe → grupo DENTRO de otro grupo, con `McpError`
- servidor que acepta y no contesta → `TimeoutError`, sin grupo

El cliente MCP lee y escribe a la vez, en tareas concurrentes, y los errores de
esas tareas llegan envueltos en `ExceptionGroup` — cuyo texto, «unhandled errors
in a TaskGroup (1 sub-exception)», era lo único que enseñaba la pantalla.
"""

import httpx


def describe_error(exception: BaseException) -> str:
    """El motivo de un error, en una forma que se puede publicar.

    Un error HTTP da su código y su nombre (`HTTP 421 Misdirected Request`);
    cualquier otro, el nombre de su tipo (`ConnectError`). Un grupo se abre
    —a cualquier profundidad— y se juntan los motivos distintos, en orden.
    """
    if isinstance(exception, BaseExceptionGroup):
        # `dict.fromkeys` y no `set`: quita repetidos conservando el orden.
        reasons = dict.fromkeys(describe_error(child) for child in exception.exceptions)
        return ", ".join(reasons)
    if isinstance(exception, httpx.HTTPStatusError):
        response = exception.response
        return f"HTTP {response.status_code} {response.reason_phrase}"
    return type(exception).__name__


# Códigos cuyo nombre no le dice a quien lee la tarjeta qué ha pasado.
# «Payment Required» suena a que el sistema le pide pagar a él; lo que significa
# es que el proveedor no sirve la llamada porque la cuenta no tiene crédito. Lo
# destapó Hugging Face al retirar el crédito de las cuentas gratuitas el 7 oct
# 2026 (#236). Se añade un código cuando se ve llegar, no por si acaso.
_HTTP_MEANING = {
    402: "rechaza la llamada por falta de crédito o de pago en la cuenta",
}


def describe_http_response(error: httpx.HTTPStatusError) -> str:
    """El código de una respuesta de error y, si su nombre no lo dice, qué significa.

    Lo usa `base_api.py` en el mensaje de un fallo, que es público: el código
    sirve a quien depura, y el significado a quien lee. El cuerpo del proveedor
    sigue sin publicarse (#89).
    """
    reason = describe_error(error)
    meaning = _HTTP_MEANING.get(error.response.status_code)
    return f"{reason}: {meaning}" if meaning else reason


def missing_key(variable: str) -> str:
    """El fallo de una API que pide una clave que no está configurada (#259).

    Lo da `base_api.py` antes de salir a la red, para las cinco APIs con clave.
    Nombra la VARIABLE, que es lo que tiene que añadir quien despliega, y nunca
    un valor. Hasta #259 cada cliente tenía su frase; la de GNews y NewsData
    (#235) decía lo mismo con otras palabras.
    """
    return f"La API externa no está configurada: falta {variable} en la configuración."


# Predicados SIN SUJETO, a propósito: quien llama pone el suyo —«La señal…», «El
# modelo `X`…», «La llamada a la API externa…»— y la frase se lee entera. Con el
# sujeto dentro habría que elegir uno, y ninguno vale para los tres sitios.
_TOOK_TOO_LONG = "tardó demasiado en responder"
_NO_CONNECTION = "no pudo contactar con el servicio externo"
_UNEXPECTED = (
    "falló por un motivo no previsto; el detalle técnico queda en el log del servidor"
)


def public_message(exception: BaseException) -> str:
    """Qué le pasó, para quien lee un resultado y no va a depurar nada.

    Devuelve un predicado sin sujeto, y **nunca** nombres de clase, mensajes de
    librerías ni trazas: eso se registra en el log, que es donde sirve.

    Las familias son las que cambian lo que puede hacer quien lo lee: si la cosa
    tardó, si no se pudo llegar al servicio, o si respondió mal. Todo lo demás es
    «no previsto», y ahí la única acción posible es mirar el log.
    """
    if isinstance(exception, BaseExceptionGroup):
        reasons = dict.fromkeys(public_message(child) for child in exception.exceptions)
        return ", ".join(reasons)
    # El orden importa: `httpx.TimeoutException` hereda de `TransportError`, así
    # que comprobar la conexión antes se tragaría los timeouts.
    if isinstance(exception, TimeoutError | httpx.TimeoutException):
        return _TOOK_TOO_LONG
    if isinstance(exception, httpx.HTTPStatusError):
        return f"recibió un {describe_error(exception)} del servicio externo"
    if isinstance(exception, httpx.TransportError):
        return _NO_CONNECTION
    return _UNEXPECTED


def unexpected() -> str:
    """El predicado de un fallo imprevisto, cuando lo que hay es un texto (#301).

    `public_message` clasifica una excepción. `core/mcp/tools.py` recibe en
    cambio el texto de un fallo que llega de otro proceso, por MCP, y cuando no
    es la frase que redactó la herramienta no hay nada que clasificar: sólo se
    puede decir que no estaba previsto. Es la misma frase que da
    `public_message`, para que quien lee vea lo mismo en los dos casos.
    """
    return _UNEXPECTED
