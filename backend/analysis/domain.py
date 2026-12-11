"""El vocabulario del análisis: señales, dimensiones y veredicto.

Estos tipos describen **qué es el clickbait para este sistema**, no cómo se
sirve. Por eso viven aquí y no en ``api/schemas.py``: existirían igual si el
proyecto fuera sólo un servidor MCP, o sólo una función de Python.

Tres principios los gobiernan:

1. **Envoltorio uniforme por señal.** Las señales son una LISTA de objetos con la
   misma forma, no un objeto con un campo por señal. Así el frontend itera y
   pinta tarjetas sin conocerlas de antemano: añadir una quinta señal no obliga a
   tocar Angular. Es el mismo desacople que en el catálogo.

2. **El estado va por señal, no global.** Un único campo ``status`` cubre dos
   situaciones que, desde el punto de vista de la respuesta, son la misma —esa
   señal no tiene resultado, pero las demás sí—: que falten datos de entrada
   (``not_applicable``: la incoherencia necesita el cuerpo) y que la ejecución
   falle (``error``: ~1 de cada 5 llamadas a HuggingFace da timeout, medido en la
   Épica 4). El análisis NO devuelve error global mientras alguna señal funcione:
   perder tres análisis correctos porque el cuarto falló sería el mismo error que
   evita R6.13.

3. **Veredicto por dimensiones, no por mayoría.** Las señales miden cosas
   distintas (forma vs engaño), así que promediarlas produce un veredicto
   engañoso: tres señales de forma de acuerdo no significan que el titular mienta.
   La dimensión de cada señal se lee de ``MODEL_CARDS`` (R3.9), no se cablea aquí.

   El tono se presenta como una señal más, pero no vota: alejarse de la
   objetividad no es lo mismo que hacer clickbait, y cuánto pesa eso es juicio
   de quien lee. No hace falta ningún caso especial para conseguirlo —
   simplemente no emite veredicto, igual que una señal que ha fallado.

**Las claves van en inglés y sin diacríticos** (#134). Los valores de estos enums
son claves de máquina: viajan por JSON, acaban como atributos del DOM y como
selectores CSS. Traducirlos a «Engaño», «Híbrido» o «Sin datos» es trabajo de la
capa de vocabulario del frontend, que es donde vive esa decisión.

Hasta #134 convivían dos reglas opuestas en este mismo fichero —``engano``
renunciaba a la ñ y ``híbrido`` la conservaba—, así que no se podía responder
«¿las claves llevan tildes?» mirando el código. El síntoma era una función en el
frontend cuyo único trabajo era convertir ``híbrido`` en ``hibrido`` para poder
casarla en CSS.
"""

from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints

from backend.core.language import Language
from backend.core.text import OptionalText

# Recorta antes de medir. Con un simple `min_length=1`, un titular de un solo
# espacio pasa la validación —mide 1 carácter— y llega hasta las señales, que
# fallan una a una: la respuesta sería un 200 con veredicto `no_data` en vez
# del 422 que corresponde a una petición inválida. Pydantic aplica
# `strip_whitespace` antes que `min_length`, así que el blanco se rechaza aquí.
NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SignalStatus(str, Enum):
    """Por qué una señal tiene o no resultado."""

    OK = "ok"
    NOT_APPLICABLE = "not_applicable"  # faltan datos de entrada (p. ej. el cuerpo)
    ERROR = "error"  # la ejecución falló (timeout, proveedor caído...)


class Dimension(str, Enum):
    """Qué mide una señal. Determina cómo se agrupan los veredictos."""

    FORM = "form"  # sensacionalismo en la redacción
    DECEPTION = "deception"  # el titular promete algo que el cuerpo no cumple
    TONE = "tone"  # carga emocional; contexto que se muestra, no veredicto


class SignalType(str, Enum):
    """Naturaleza del modelo. Se muestra como badge en la interfaz.

    No mide cuán complejo es el modelo sino **dónde está la transparencia**:
    ``hybrid`` es decisión transparente sobre un rasgo opaco — un umbral legible
    aplicado a una similitud de embeddings, por ejemplo.
    """

    INTERPRETABLE = "interpretable"
    HYBRID = "hybrid"
    OPAQUE = "opaque"


class SignalResult(BaseModel):
    """Resultado de UNA señal, con el mismo envoltorio sea cual sea (principio 1)."""

    name: str = Field(description="Nombre de la herramienta MCP que la produjo.")
    label: str = Field(
        description=(
            "Etiqueta para personas, tomada de la ficha del modelo (R3.9). "
            "«Léxico por reglas (…)» frente al `name` de máquina "
            "`detect_clickbait_lexical`."
        )
    )
    status: SignalStatus
    dimension: Dimension
    type: SignalType = Field(
        description="Naturaleza del modelo, para el badge de la UI."
    )

    is_clickbait: bool | None = Field(
        default=None,
        description=(
            "Veredicto de esta señal, o None si no aporta ninguno: porque no "
            "pudo ejecutarse, o porque por naturaleza no lo emite (el tono). El "
            "agregado ignora los None en ambos casos; ``status`` distingue cuál "
            "de los dos ha sido."
        ),
    )
    data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "JSON CRUDO devuelto por la herramienta, sin aplanar. Es lo que "
            "alimenta las tarjetas de explicabilidad (spans, top_cues, "
            "similitud...). No se transforma aquí para no perder información "
            "que la interfaz pueda necesitar."
        ),
    )
    detail: str | None = Field(
        default=None,
        description=(
            "Motivo legible cuando no hay resultado: «requiere el cuerpo de la "
            "noticia», «el proveedor no respondió». Permite pintar la tarjeta en "
            "gris explicando por qué, en vez de omitirla sin más."
        ),
    )


class DimensionVerdict(BaseModel):
    """Veredicto agregado de las señales que miden lo mismo (principio 3).

    Solo aparecen las dimensiones en las que alguna señal llegó a emitir
    veredicto. Si ninguna lo hizo —fallaron, faltaba el cuerpo, o la dimensión
    no vota— la dimensión no se incluye, en vez de añadir un objeto vacío que la
    interfaz tendría que aprender a ignorar. El motivo no se pierde: está en la
    tarjeta de cada señal, que es donde el usuario lo lee.
    """

    dimension: Dimension
    is_clickbait: bool | None = Field(
        default=None,
        description=(
            "None si las señales de esta dimensión se contradicen: no se "
            "promedian ni se resuelven por mayoría, se declara la discrepancia."
        ),
    )
    contributing: list[str] = Field(
        default_factory=list,
        description="Señales que han contribuido a este veredicto.",
    )


class OverallVerdict(str, Enum):
    """Etiqueta única, para listados compactos como el historial.

    Se deriva de las dimensiones con una jerarquía explícita —el engaño desempata
    una forma dividida, pero no contradice a una forma unánime— en lugar de por
    mayoría de señales.
    """

    DECEPTIVE = "deceptive"  # hay engaño: el cuerpo no corresponde al titular
    STYLISTIC_CLICKBAIT = "stylistic_clickbait"  # sensacionalista, pero sin engañar
    FACTUAL = "factual"
    # Las señales de una dimensión se contradicen, o el engaño contradice a una
    # forma unánime en «no» (#124).
    AMBIGUOUS = "ambiguous"
    NO_DATA = "no_data"  # ninguna señal llegó a emitir veredicto


class AnalyzeRequest(BaseModel):
    headline: NonBlankStr = Field(
        description=(
            "Titular a analizar. Cada señal lo analiza si tiene un modelo en "
            "su idioma —en inglés, todas; en español, todas menos el léxico y "
            "la incoherencia—; si no, queda en 'not_applicable' con el motivo."
        )
    )
    # «None» o «null» escritos como texto son la AUSENCIA de cuerpo, no un
    # cuerpo (#197): el modelo del agente mandó «None», y la incoherencia lo
    # comparó con el titular. Por aquí pasan las dos fachadas.
    content: OptionalText = Field(
        default=None,
        description=(
            "Cuerpo o teaser. Opcional: sin él, la señal de incoherencia queda "
            "en 'not_applicable' y no se puede evaluar la dimensión de engaño."
        ),
    )


class AnalyzeResponse(BaseModel):
    headline: str
    content: str | None = None
    # El idioma con el que se decidió qué señales se ejecutan (#229): el que usó
    # ESTE análisis, que es lo que se guarda en el historial y lo que lee la
    # pantalla para el atributo `lang` del titular.
    language: Language = Field(
        description=(
            "Idioma detectado del titular: 'en', 'es' o 'und' (otro). Si las "
            "señales no analizan ese idioma, ninguna se ejecuta."
        )
    )

    signals: list[SignalResult]
    dimensions: list[DimensionVerdict]
    verdict: OverallVerdict

    @property
    def has_any_result(self) -> bool:
        """¿Alguna señal llegó a ejecutarse? Si no, la respuesta es informativa
        (dice por qué falló cada una) pero no hay análisis que mostrar."""
        return any(s.status == SignalStatus.OK for s in self.signals)
