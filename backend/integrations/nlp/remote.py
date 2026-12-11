"""Backend NLP remoto: la Inference API de Hugging Face (`HFClient`).

Implementa `NLPBackend` sobre `BaseAPI`, con tres reintentos ante un timeout o
un 503 (E4-02). Es, con `factory.py`, **el único módulo de la capa NLP que lee
`settings`**, porque necesita el token. Se llamaba `client.py` hasta #108, que
lo renombró para que el par `remote.py` / `local.py` diga lo que es: dos
implementaciones de la misma interfaz.

Ojo: `hf-inference` NO sirve ningún modelo de clickbait. El dedicado responde
`400 Model not supported by provider`, y es permanente, así que en despliegue
va `nlp_backend=local` (#156).

Y desde el 7 oct 2026 es DE PAGO: Hugging Face retiró el crédito de las cuentas
gratuitas (huggingface/hub-docs#2865), y con la del proyecto el tono y el
zero-shot responden `402`. Se conserva porque elegir dónde corre el modelo es
una opción de la arquitectura (#87) y con crédito vuelve a funcionar, pero ya
no es el defecto de `nlp_backend` (#236).

El token es opcional desde #259 (`settings.hf_token`): sin él, `make_request`
no hace la petición, y el fallo dice qué falta en vez de mandar `Bearer None` y
recibir un 401. Leerlo con cuidado importa más aquí que en los clientes de
noticias: `factory.py` importa este módulo al cargarse, así que un `None` mal
leído al definir la clase tumbaría toda la capa NLP, también la vía local.

Una respuesta con forma inesperada se registra entera y NO se publica: hasta el
2026-09-24 el mensaje de fallo llevaba la respuesta cruda del proveedor, y salía
por `/analyze`, por `/tools/.../execute` y por MCP. Era una quinta puerta de #89,
que se escapó al tapar las cuatro de entonces.
"""

import traceback

import structlog

from backend.config.settings import settings
from backend.core.base_api import BaseAPI
from backend.core.errors import public_message
from backend.core.models import ToolResult
from backend.integrations.nlp.base import NLPBackend

log = structlog.get_logger()


def _failure(task: str, model: str, error: Exception, response: object) -> ToolResult:
    """Registra la respuesta que no se esperaba y devuelve lo que puede salir.

    La frase pública es la misma que da `local.py` para lo mismo, así que quien
    lee la tarjeta de una señal caída ve lo mismo sea cual sea el backend. La
    respuesta va al log recortada, como hace `base_api.py` con los cuerpos de
    error: sirve para diagnosticar y no tiene por qué caber entera.
    """
    log.warning(
        "nlp.remoto.fallo",
        tarea=task,
        modelo=model,
        tipo=type(error).__name__,
        detalle=str(error),
        respuesta=str(response)[:1000],
        traza="".join(traceback.format_exception(error)),
    )
    return ToolResult.fail(f"El modelo `{model}` {public_message(error)}.")


class HFClient(BaseAPI, NLPBackend):
    # Importante
    BASE_URL = "https://router.huggingface.co/hf-inference/models/"
    API_KEY = settings.hf_token.get_secret_value() if settings.hf_token else None
    KEY_SETTING = "HF_TOKEN"
    MAX_RETRIES = 3

    def _apply_auth(self, headers, params):
        headers["Authorization"] = f"Bearer {self.API_KEY}"

    async def classify(self, text: str, model: str) -> ToolResult:
        result = await self.make_request(
            endpoint=model, method="POST", json={"inputs": text}
        )

        if not result.success:
            return result
        try:
            return ToolResult.ok(result.unwrap()[0][0])
        # `ValueError` lo aporta `unwrap()`: un éxito sin datos es otra forma de
        # respuesta inesperada, y se informa igual que las demás en vez de subir.
        except (IndexError, KeyError, TypeError, ValueError) as error:
            return _failure("text-classification", model, error, result.data)

    async def zero_shot(self, text: str, model: str, labels: list[str]) -> ToolResult:
        # Método creado para satisfacer nueva lógica de zero-shots y poder correr NLP con llamadas API.
        result = await self.make_request(
            endpoint=model,
            method="POST",
            json={
                "inputs": text,
                "parameters": {"candidate_labels": labels},
            },  # Parametros añadidos para zero shots (necesita labels parseadas para clasificaciones)
        )

        if not result.success:
            return result
        try:
            return ToolResult.ok(result.unwrap()[0])
        except (IndexError, KeyError, TypeError, ValueError) as error:
            return _failure("zero-shot-classification", model, error, result.data)
