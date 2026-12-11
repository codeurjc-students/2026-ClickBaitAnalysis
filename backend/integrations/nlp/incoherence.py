"""Señal híbrida: la incoherencia entre titular y cuerpo (`IncoherenceDetector`).

Embeddings de los dos textos con sentence-transformers y similitud del coseno:
por debajo del umbral (por defecto `THRESHOLD`, 0,3, calibrado en #92), el
titular no se corresponde con lo que cuenta la noticia. El rasgo es opaco, pero
la decisión es un corte legible, y por eso el umbral viaja con el resultado
(#133).

No tiene vía remota: corre siempre en local, y sin `sentence-transformers`
falla con cualquier `nlp_backend`, diciendo qué falta (#158). El id del modelo
y el umbral los RECIBE, con la ficha y `THRESHOLD` como defecto (#119, #93).
"""

import asyncio
import threading
import traceback

import structlog

from backend.core.errors import public_message
from backend.core.language import ENGLISH
from backend.core.models import ToolResult
from backend.integrations.nlp.dependencies import (
    MissingDependency,
    reason_if_missing,
    reason_if_model_missing,
)
from backend.integrations.nlp.model_cards import model_id_of

log = structlog.get_logger()


class IncoherenceDetector:
    # El id sale de la ficha (#116). Antes estaba aquí como "all-MiniLM-L6-v2",
    # SIN el prefijo `sentence-transformers/` que sí llevaba la ficha: dos
    # cadenas distintas para el mismo modelo. Resolvían igual —la librería busca
    # los nombres desnudos en su propia organización—, así que la divergencia no
    # rompía nada y podía sobrevivir indefinidamente mientras la divulgación
    # decía una cosa y el código cargaba otra. Es el caso exacto que motiva #116.
    MODEL = model_id_of("detect_clickbait_incoherence", ENGLISH)

    # Similitud POR DEBAJO de esto = incoherente = posible clickbait. Ojo al
    # sentido, que es el contrario del habitual y confunde a quien lo lee rápido.
    #
    # El valor era una estimación sin contrastar. Contrastado en #92 sobre
    # 19.484 pares titular↔cuerpo de Webis-17, eligiendo en una mitad y
    # midiendo en la otra: supera con holgura el suelo de precisión que se
    # fijó antes de medir, 0,50 (0,697 en la mitad de elección y 0,649 en la
    # otra), a cambio de pronunciarse sólo en el 7,4 % de los titulares. El
    # criterio fijado, el mayor recall con ese suelo, daba 0,46. No es el
    # punto más preciso de la curva —por debajo sube la precisión y baja la
    # cobertura, y la curva no tiene codo—: es el más preciso de los tres
    # umbrales que se compararon.
    #
    # Se conserva justamente por eso. `deception` desempata en `_overall` cuando
    # la forma está dividida, así que un falso positivo suyo declara «engañoso»
    # por encima de las señales de forma: aquí la precisión pesa más que el
    # recall, y los umbrales más generosos la hunden (0,516 con 0,46; 0,412 con
    # 0,56). Hasta #124 pisaba también a una forma unánime en «no», donde
    # acertaba el 13 %; desde entonces eso da `ambiguous`.
    #
    # Es el DEFECTO: desde #93 se puede poner otro por configuración, y la
    # ficha publicada lo avisa, porque sus cifras se midieron con éste.
    #
    # Reproducible: python -m backend.evaluation.eval_incoherence
    THRESHOLD = 0.3

    # El modelo trunca a 256 tokens haga lo que haga quien le pase el texto, y
    # los cuerpos reales miden ~959: el 84 % se descartaba EN SILENCIO, cortado
    # además a mitad de frase. Recortar aquí no cambia el resultado —medido en
    # #92: trocear el artículo entero y quedarse con la mayor similitud da 0,717
    # de AUC frente a 0,716 truncando— pero convierte un límite invisible en uno
    # explícito, y corta por donde termina una frase en vez de por donde acaba
    # un token. ~4 caracteres por token en inglés.
    LEAD_CHARS = 1000

    def __init__(
        self, model: str | None = None, threshold: float | None = None
    ) -> None:
        # El id y el umbral se RECIBEN, con la ficha y `THRESHOLD` como defecto
        # (#119, #93). Resolverlos aquí obligaría a este módulo a leer
        # `settings`, y entonces importarlo exigiría un `.env` con las claves de
        # API — justo lo que el test de arquitectura protege: los detectores se
        # prueban sin montar nada.
        self.model_id = model or self.MODEL
        # `is None` y no `or`: un umbral de 0 es un umbral.
        self.threshold = self.THRESHOLD if threshold is None else threshold
        self._model = None  # Singleton
        # Una carga a la vez: ver `_get_model` (#267).
        self._load_lock = threading.Lock()

    def _get_model(self):
        # Dentro del cargador y no en la puerta de `detect`, por lo mismo que en
        # `local.py`: los tests sustituyen ESTE método, y comprobar antes los
        # secuestraría en cualquier entorno sin el paquete — como el CI.
        if reason := reason_if_missing("sentence_transformers"):
            raise MissingDependency(reason)

        if self._model is not None:
            return self._model

        # Con el candado, y la comprobación otra vez dentro, por lo mismo que en
        # `local.py` (#267): una llamada que llegue a mitad del precalentado
        # espera a esa carga en vez de repetirla.
        with self._load_lock:
            if self._model is None:
                # `sentence-transformers` vive en `requirements-dev.txt`, no en
                # `requirements.txt`, porque arrastra torch y wheels de CUDA. El CI
                # instala sólo el segundo, así que ahí este import NO se puede
                # resolver y pyright lo dice con razón — en local sí resuelve.
                #
                # El import es perezoso justamente por eso: la dependencia sólo hace
                # falta cuando se usa esta señal, y el resto del sistema arranca sin
                # ella. El `ignore` declara esa asimetría en vez de esconderla.
                from sentence_transformers import (  # pyright: ignore[reportMissingImports]
                    SentenceTransformer,
                )

                try:
                    self._model = SentenceTransformer(self.model_id)
                except OSError as error:
                    # Lo mismo que en `local.py`: sólo el modelo que no se puede
                    # descargar con la descarga desactivada deja de ser «inesperado».
                    if reason := reason_if_model_missing(self.model_id, error):
                        raise MissingDependency(reason) from error
                    raise
        return self._model

    @classmethod
    def _lead(cls, content: str) -> str:
        """Recorta el cuerpo a lo que el modelo va a leer de todas formas.

        Corta por final de frase, no por carácter: media frase produce un
        embedding que no representa nada, y ese ruido entra en la similitud como
        si fuera contenido.
        """
        if len(content) <= cls.LEAD_CHARS:
            return content
        trim = content[: cls.LEAD_CHARS]
        end = trim.rfind(". ")
        # Si no hay ningún punto en la segunda mitad, cortar por la frase dejaría
        # un texto ridículamente corto: en ese caso vale más el corte crudo.
        return trim[: end + 1] if end > cls.LEAD_CHARS // 2 else trim

    async def detect(self, headline: str, content: str) -> ToolResult:
        try:
            model = self._get_model()
            embedding = await asyncio.to_thread(
                model.encode, [headline, self._lead(content)]
            )

            # Usa coseno por debajo
            sim = model.similarity(embedding[0], embedding[1]).item()
            # Devuelve tensors, necesitamos .item

            # Tensors: Array de Números de N dimensiones. En este caso 2 embeddings x 1-D Tensor de 384 floats de los cuales reducimos a 1 float x 1 Tensor con similarity (y que extraemos con item)

            inc = sim < self.threshold
            return ToolResult.ok(
                {
                    "similarity": sim,
                    "incoherent": inc,
                    # El umbral VIAJA con el resultado (#133). Ésta es la señal
                    # híbrida del sistema, y su tesis es que la decisión es
                    # transparente —un corte legible— aunque el rasgo sea opaco.
                    # Una tarjeta que dijera «similitud 0,62 · coherente» sin
                    # enseñar contra qué se comparó pierde exactamente eso.
                    #
                    # Y cablearlo en la interfaz sería peor que copiarlo: desde
                    # #93 este número se configura, así que la interfaz
                    # enseñaría uno que quizá no es el que decidió.
                    "threshold": self.threshold,
                    "headline": headline,
                    "content": content,
                }
            )
        except MissingDependency as missing:
            # Esta señal NO tiene vía remota: si falta el paquete, no funciona
            # con ningún `nlp_backend`. Su mensaje ya lo explica, así que sale
            # tal cual.
            return ToolResult.fail(str(missing))
        except Exception as error:
            # Al log el fallo entero; fuera, sólo qué pasó (#89).
            log.warning(
                "nlp.incoherencia.fallo",
                modelo=self.model_id,
                tipo=type(error).__name__,
                detalle=str(error),
                traza="".join(traceback.format_exception(error)),
            )
            return ToolResult.fail(f"La incoherencia {public_message(error)}.")
