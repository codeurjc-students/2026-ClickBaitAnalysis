"""Backend NLP local: `transformers` en el propio proceso (`LocalNLPClient`).

Implementa `NLPBackend` con `pipeline()`, cacheado por `(task, model)` y
cargado la primera vez que se pide, o al arrancar con `preheat_models` (#125),
y una sola vez aunque lo pidan dos hilos a la vez (#267).
Corre en CPU: no pasa `device`, y la imagen lleva torch sin CUDA (#162).

Lo que falla sin ser una avería se dice con claridad (#158, #162): que falte
torch, o que un modelo no esté descargado con la descarga desactivada. El resto
se registra entero y sale con la frase pública de `core/errors.py` (#89).
"""

import asyncio
import threading
import traceback
from collections.abc import Callable
from typing import Any

import structlog

from backend.core.errors import public_message
from backend.core.models import ToolResult
from backend.integrations.nlp.base import NLPBackend
from backend.integrations.nlp.dependencies import (
    MissingDependency,
    reason_if_missing,
    reason_if_model_missing,
)

# Lo que devuelve `transformers.pipeline`: algo que se llama con un texto y
# devuelve su predicción. Se declara así y no como `object` porque `object` no es
# invocable, y con él `asyncio.to_thread(pipe, text)` era un error de tipos que
# nadie veía (#139). `Any` en el retorno es honesto: cada tarea devuelve una
# forma distinta, y quien la lee ya la interpreta a su manera.
Pipeline = Callable[..., Any]

log = structlog.get_logger()

# Lo más largo que recibe un clasificador, en piezas de su tokenizador. La
# pipeline de text-classification NO recorta por defecto, y un texto más largo
# que las posiciones del modelo fallaba dentro de torch: la dedicada y el tono
# salían en `error` con «motivo no previsto», y el veredicto, sólo del léxico y
# del lineal. Lo vio la revisión de antes de congelar; el caso realista es el
# agente pasándole al tono el cuerpo de una noticia. `truncation=True` solo no
# basta, porque hay tokenizadores que no declaran su tope de verdad
# (`spikes/recorte_512.py`). Los cuatro modelos que pasan por aquí admiten 512,
# y con menos piezas la salida no cambia. El zero-shot recorta por su cuenta.
MAX_PIECES = 512


def _failure(task: str, model: str, error: Exception) -> ToolResult:
    """Registra el fallo entero y devuelve lo único que puede salir fuera (#89).

    El texto de `transformers` o de torch puede traer rutas del contenedor y
    detalles de su implementación, y esto se publica: sale por `/analyze`, por
    `/tools/.../execute` y por la tool MCP. Al log va completo, que es donde
    sirve para depurar.
    """
    log.warning(
        "nlp.local.fallo",
        tarea=task,
        modelo=model,
        tipo=type(error).__name__,
        detalle=str(error),
        traza="".join(traceback.format_exception(error)),
    )
    return ToolResult.fail(f"El modelo `{model}` {public_message(error)}.")


class LocalNLPClient(NLPBackend):
    # Evitamos cargar en cada llamada añadiendo permanencia
    def __init__(self) -> None:

        self._pipelines: dict[tuple[str, str], Pipeline] = {}
        # Uno por instancia, como la caché que protege (#267).
        self._load_lock = threading.Lock()

    # Para devolver

    def _get_pipeline(self, task: str, model: str) -> Pipeline:
        # La comprobación va AQUÍ, dentro del cargador perezoso, y no al entrar
        # en `classify`. Lo destapó el CI (2026-09-08): allí torch no está
        # instalado de verdad, y con la comprobación en la puerta se disparaba
        # antes de que los tests pudieran sustituir este método — secuestrando
        # pruebas que no van de esto. Dentro del cargador, quien lo sustituye no
        # la ve, y quien va a cargar de verdad sí. En local no se veía: el
        # entorno de desarrollo sí tiene torch.
        if reason := reason_if_missing("torch"):
            raise MissingDependency(reason)

        key = (task, model)
        if key in self._pipelines:
            return self._pipelines[key]

        # Con el candado, y la comprobación otra vez dentro (#267): el servidor
        # MCP precalienta en un hilo mientras ya atiende, y una llamada que
        # llegue a mitad de una carga tiene que esperarla, no repetirla. Un
        # modelo ya cargado se devuelve arriba, sin esperar a nadie.
        with self._load_lock:
            if key not in self._pipelines:
                from transformers import pipeline

                # `task` llega como `str` y los stubs de transformers declaran una
                # sobrecarga por cada tarea concreta, así que ninguna casa. No es un
                # fallo nuestro: el valor sale de las dos llamadas de abajo y las dos
                # pasan una tarea válida.
                try:
                    pipe = pipeline(task, model=model)  # pyright: ignore[reportCallIssue, reportArgumentType]
                except OSError as error:
                    # Un modelo que no se puede descargar porque la descarga está
                    # desactivada es un estado normal de la imagen (#162), no un
                    # fallo. Cualquier otro `OSError` sigue su camino.
                    if reason := reason_if_model_missing(model, error):
                        raise MissingDependency(reason) from error
                    raise
                self._pipelines[key] = pipe

        return self._pipelines[key]

    # Usamos tupla con la clave (modelo, task), para evitar que se usen modelos para tasks no especificadas

    # Tasks que nos interesan "text-classification" y "zero-shot-classification"

    async def classify(self, text: str, model: str) -> ToolResult:
        try:
            pipe = self._get_pipeline("text-classification", model)
            result = await asyncio.to_thread(
                pipe, text, truncation=True, max_length=MAX_PIECES
            )  # Usamos thread ya que es una accion bloqueante
            # (func, *args)

            # El modelo termina

            return ToolResult.ok(result[0])
        except MissingDependency as missing:
            # Su mensaje ya está redactado para quien mira: envolverlo en «Error
            # inesperado» sería justo lo que se vino a arreglar.
            return ToolResult.fail(str(missing))
        except Exception as error:
            return _failure("text-classification", model, error)

    async def zero_shot(self, text: str, model: str, labels: list[str]) -> ToolResult:
        try:
            pipe = self._get_pipeline("zero-shot-classification", model)
            # Un modelo que no es de inferencia (NLI) no tiene etiqueta de
            # «entailment», y `transformers` NO falla: lo avisa en su log y
            # sigue con el último logit. Medido (#159, `spikes/
            # invocacion_casos.py`): el dedicado así daba «factual news» 0,506
            # a un titular clickbait, una moneda al aire con aspecto de
            # resultado. Se corta antes de llamarlo.
            if getattr(pipe, "entailment_id", None) == -1:
                return ToolResult.fail(
                    f"El modelo `{model}` no es de inferencia (NLI): no sirve "
                    "como zero-shot, porque no tiene la etiqueta «entailment» "
                    "con la que se lee la respuesta. Llámalo como clasificador."
                )
            output = await asyncio.to_thread(
                pipe, text, candidate_labels=labels
            )  # candidate_labels NO es posicional, tiene que declararse
            result = {"label": output["labels"][0], "score": output["scores"][0]}
            return ToolResult.ok(result)  # Etiqueta, valor (ganadores)
        except MissingDependency as missing:
            return ToolResult.fail(str(missing))
        except Exception as error:
            return _failure("zero-shot-classification", model, error)
