# factory.py
"""Qué hay configurado de verdad: qué backend, qué modelo y qué ficha.

Este módulo es —con `remote.py`, que necesita el token— **el único de la capa NLP
al que se le permite leer `settings`**, y `tests/test_architecture.py` lo vigila.
Esa restricción es la que decide la forma de todo lo de abajo: los detectores no
resuelven su configuración, la **reciben**. Si `incoherence.py` llamara aquí para
saber su id, arrastraría `settings`, y su comportamiento dependería del `.env`
de quien lo ejecuta: probarlo obligaría a montar una configuración, que es justo
lo que el test protege. Hasta #259 había además un motivo más duro: los campos
de API eran obligatorios, y el detector dejaba de poder importarse sin un `.env`.

Su oficio era «decidir DÓNDE corre el modelo». Desde #119 decide también **cuál
es** y **qué ficha se publica**, que es el mismo trabajo con un parámetro más;
desde #93, **con qué umbral decide** cada señal que corta por uno; desde #159,
**cómo se le llama** al modelo de `detect_clickbait` (`get_invocation`); y desde
#229, **en qué idiomas se analiza** (`reason_if_not_analyzed`).

Desde #230, todo eso **por idioma**. Cada `get_*` y `effective_card` reciben el
idioma, y es obligatorio: con un defecto, quien lo olvidara recibiría el modelo
inglés para un titular en español sin que nada fallara, que es lo que #229
vino a cortar. Y cada señal decide si analiza un titular en ese idioma con una
sola regla, `_analyzes`, que miran la puerta, la publicación de las fichas y el
precalentado: así no se puede publicar la ficha de un modelo que no se ejecuta,
ni ejecutar uno sin ficha.
"""

from collections.abc import Mapping
from functools import lru_cache
from typing import cast

from backend.config.settings import (
    ConfigurableThreshold,
    ModelWithInvocation,
    settings,
)
from backend.core.language import ENGLISH, LANGUAGE_NAMES, SPANISH, Language
from backend.integrations.nlp import dedicated, lexical, linear
from backend.integrations.nlp.base import NLPBackend
from backend.integrations.nlp.incoherence import IncoherenceDetector
from backend.integrations.nlp.local import LocalNLPClient  # local.py
from backend.integrations.nlp.model_cards import (
    DeclaredCard,
    cards_in,
    declared_card,
    model_id_of,
)
from backend.integrations.nlp.outputs import ModelCard
from backend.integrations.nlp.remote import HFClient  # remote.py

# Los umbrales POR DEFECTO, leídos del detector que los usa (#93). Viven allí y
# no aquí porque allí está escrito por qué valen lo que valen (E4-03, #92); aquí
# sólo se decide si la configuración los sustituye.
_DETECTOR_THRESHOLDS: dict[ConfigurableThreshold, float] = {
    "detect_clickbait_lexical": lexical.THRESHOLD,
    "detect_clickbait_incoherence": IncoherenceDetector.THRESHOLD,
}

_INCOHERENCE = "detect_clickbait_incoherence"

# Los idiomas en que puede analizar una señal (#230), en el orden en que se
# publican sus fichas. Cuál analiza cada señal lo dicen sus fichas y la
# configuración: ver `_analyzes`.
SIGNAL_LANGUAGES: tuple[Language, ...] = (ENGLISH, SPANISH)

# Las señales que NO analizan un idioma por decisión, no por falta de modelo, y
# el motivo que dan. Decidido al definir `v0.8` (7 oct): unas listas del léxico
# en español son trabajo futuro.
_NOT_ANALYZED: dict[tuple[str, Language], str] = {
    ("detect_clickbait_lexical", SPANISH): (
        "El titular parece estar en español: el léxico no lo analiza, porque sus "
        "listas de pistas son de titulares en inglés (Chakraborty)."
    ),
}

# Por qué una señal no analiza un idioma cuando se MIDIÓ que su modelo no sirve.
# Al revés que `_NOT_ANALYZED`, que es una decisión, no impide probar otro modelo
# por configuración (#230): sólo sustituye al «aún no lo analiza» genérico.
# La incoherencia en español: #233 midió un modelo multilingüe en TA1C, y la
# similitud entre titular y cuerpo no separa el clickbait (AUC 0,594; ningún
# umbral llega a precisión 0,50).
_MEASURED_REASONS: dict[tuple[str, Language], str] = {
    (_INCOHERENCE, SPANISH): (
        "El titular parece estar en español: la incoherencia no lo analiza, "
        "porque en titulares en español la similitud con el artículo apenas "
        "distingue el clickbait (medido con TA1C)."
    ),
}


def _configured_models(language: Language) -> Mapping[str, str | ModelWithInvocation]:
    """Los modelos puestos por configuración para un idioma (#230), leídos en
    cada llamada como todo lo de aquí (#87)."""
    if language == SPANISH:
        return settings.nlp_models_es
    if language == ENGLISH:
        return settings.nlp_models
    return {}


def _configured_thresholds(language: Language) -> Mapping[str, float]:
    """Los umbrales puestos por configuración para un idioma (#230).

    Con `cast` porque las claves son `Literal` distintos en cada idioma —en
    español falta el léxico— y `Mapping` no admite una clave más estrecha donde
    se pide una más ancha. Leer con una que no está da `None`, que es lo que se
    quiere: el umbral del detector.
    """
    if language == SPANISH:
        return cast(Mapping[str, float], settings.nlp_thresholds_es)
    if language == ENGLISH:
        return cast(Mapping[str, float], settings.nlp_thresholds)
    return {}


def _analyzes(signal: str, language: Language) -> bool:
    """¿Analiza esta señal un titular en este idioma? La regla única (#230).

    Sí si tiene ficha en él, o si es un modelo descargable y tiene uno puesto
    por configuración para ese idioma: un experimento, que se ejecuta con una
    ficha «sin evaluar». No si no lo analiza por decisión (`_NOT_ANALYZED`), ni si
    no es un modelo descargable: al léxico y al lineal no se les puede cambiar
    un modelo que no tienen. El lineal analiza el español por su ficha: es
    bilingüe desde #231.
    """
    if (signal, language) in _NOT_ANALYZED:
        return False
    if declared_card(signal, language) is not None:
        return True
    english = declared_card(signal, ENGLISH)
    downloadable = english is not None and english["model_id"] is not None
    return downloadable and signal in _configured_models(language)


def languages_of(signal: str) -> list[Language]:
    """En qué idiomas analiza una señal, en el orden en que se publican.

    Lo usan quienes publican las fichas —`describe_models` y el catálogo— y
    `preheat`. Miran la misma regla que la puerta, así que no pueden enseñar
    la ficha de un modelo que no se ejecuta, ni dejar uno sin calentar.
    """
    return [language for language in SIGNAL_LANGUAGES if _analyzes(signal, language)]


def reason_if_not_analyzed(signal: str, language: Language) -> str | None:
    """Por qué una señal no analiza un titular en ese idioma, o `None` si lo
    analiza.

    Desde #230 lo decide cada señal: en inglés, todas; en español, las que
    tengan modelo (en `v0.8`, el lineal, la dedicada y el tono), y el léxico
    nunca; en otro idioma, ninguna. La incoherencia da el motivo medido de
    `_MEASURED_REASONS` (#233).
    Hasta entonces era una puerta para el titular entero (#229).

    La frase vive aquí, y no en cada fachada, para que el análisis completo y las
    herramientas sueltas digan exactamente lo mismo (la lección de #116: dos
    copias de un texto acaban diciendo cosas distintas).
    """
    if language not in SIGNAL_LANGUAGES:
        return f"El titular parece estar en {LANGUAGE_NAMES[language]}: ninguna señal lo analiza."
    if reason := _NOT_ANALYZED.get((signal, language)):
        return reason
    if _analyzes(signal, language):
        return None
    if reason := _MEASURED_REASONS.get((signal, language)):
        return reason
    return f"El titular parece estar en {LANGUAGE_NAMES[language]}: esta señal aún no lo analiza."


def reason_if_body_not_compared(language: Language) -> str | None:
    """Por qué la incoherencia no compara un cuerpo en ese idioma, o `None` si
    lo compara.

    La puerta del titular no basta: la incoherencia compara titular y cuerpo
    con un modelo de un idioma, y con el cuerpo en otro la similitud se hunde
    aunque diga lo mismo, hasta cruzar el umbral (medido en #229). Las demás
    señales no leen el cuerpo, así que se siguen ejecutando.

    Desde #230 la compara si la incoherencia analiza el idioma del cuerpo.
    #233 no trajo modelo en español (no separa en TA1C), así que hoy sólo
    compara inglés con inglés. Con uno puesto por configuración, un titular y un
    cuerpo en idiomas distintos se compararían con el modelo del titular: está
    apuntado en #217.
    """
    if _analyzes(_INCOHERENCE, language):
        return None
    languages = " y ".join(LANGUAGE_NAMES[one] for one in languages_of(_INCOHERENCE))
    return (
        f"El cuerpo parece estar en {LANGUAGE_NAMES[language]}: por ahora la incoherencia "
        f"sólo compara titular y cuerpo en {languages}."
    )


@lru_cache(maxsize=2)
def _backend_for(name: str) -> NLPBackend:
    """Un cliente por backend, construido la primera vez que hace falta.

    **La clave de caché es la configuración**, y eso resuelve #87 sin inventar
    nada: antes el cliente se creaba a nivel de módulo, así que quedaba atado al
    backend que dijera `settings` en el instante de importar y cambiarlo después
    no tenía efecto. Ahora un cambio de setting produce otra clave, y el cliente
    correcto sale solo.

    Se reutiliza la instancia a propósito: `LocalNLPClient` cachea los pipelines
    y crear uno por petición recargaría el modelo cada vez. Lo que estaba mal era
    **cuándo** se creaba, no que se reutilizara.

    `maxsize=2` porque los backends son dos. Volver al anterior no recarga nada,
    a cambio de tenerlos los dos residentes — que es lo que se quiere en una
    prueba y es inocuo en despliegue, donde sólo se usa uno. El idioma no entra
    en la clave (#230): el mismo cliente sirve los modelos de los dos idiomas,
    y cachea cada `pipeline` por su id.
    """
    match name:
        case "local":
            return LocalNLPClient()
        case "remote":
            return HFClient()
        case _:
            return LocalNLPClient()  # Default


def get_nlp_backend() -> NLPBackend:
    """El backend NLP que dice la configuración AHORA."""
    return _backend_for(settings.nlp_backend)


@lru_cache(maxsize=4)
def _detector_for(model_id: str, threshold: float) -> IncoherenceDetector:
    """Un detector por modelo Y umbral: la caché va por el valor de la
    configuración (#119), así que cambiar cualquiera de los dos da otro.

    Cambiar sólo el umbral carga el modelo otra vez en la instancia nueva. Se
    acepta: el umbral no se mueve con el sistema en marcha, se pone al
    desplegar o para un experimento (#93).

    `maxsize=4` desde #230: con un detector por idioma, dos huecos los ocupaban
    el inglés y el español, y cualquier umbral de prueba echaba a uno —que
    volvería a cargar su modelo en la siguiente petición—. Cuatro dan un
    experimento por idioma.
    """
    return IncoherenceDetector(model_id, threshold)


def get_incoherence_detector(language: Language) -> IncoherenceDetector:
    """El detector de incoherencia configurado, siempre el mismo objeto.

    Vive aquí y no en cada fachada por el mismo motivo que el backend: carga su
    modelo de forma perezosa y lo cachea **por instancia**, así que dos
    instancias serían dos copias del modelo en memoria. Con un único punto,
    `preheat()` calienta exactamente el objeto que va a usar la petición —
    que antes era una advertencia escrita en el orquestador y ahora lo garantiza
    la construcción.
    """
    return _detector_for(
        get_model_id(_INCOHERENCE, language),
        get_threshold(_INCOHERENCE, language),
    )


def get_threshold(signal: ConfigurableThreshold, language: Language) -> float:
    """El umbral con el que decide una señal: el configurado, o el de su detector.

    Como el modelo, se resuelve en cada llamada: una constante de módulo
    quedaría fijada en el primer import, y cambiar la configuración después
    sería un ajuste que no hace nada sin fallar (#87).

    Desde #230, el del idioma. Sin uno configurado, el del detector también en
    español, aunque se calibró en inglés: #233 midió en TA1C un modelo
    multilingüe y no separa (AUC 0,594; ningún umbral llega a precisión 0,50),
    así que un modelo en español sigue siendo un experimento con su ficha «sin
    evaluar».
    """
    return _configured_thresholds(language).get(signal, _DETECTOR_THRESHOLDS[signal])


def get_top_cues() -> int:
    """Cuántas pistas devuelve el lineal como explicación: las configuradas, o
    las de su detector. No toca el veredicto: la probabilidad suma todas."""
    return settings.nlp_linear_top_cues or linear.TOP_CUES


def get_model_id(signal: str, language: Language) -> str:
    """El modelo que ejecuta una señal en un idioma: el configurado, o el de su
    ficha.

    Se resuelve en cada llamada y no al importar. Parece un detalle y no lo es:
    hasta #119 esto vivía en constantes de módulo —`MODEL` en `dedicated.py`,
    `_SENTIMENT_MODEL` en el orquestador— así que el valor quedaba fijado en el
    primer import y ninguna configuración posterior lo movía.
    """
    return get_invocation(signal, language).id


def get_invocation(signal: str, language: Language) -> ModelWithInvocation:
    """El modelo de una señal y cómo se le llama (#159): el configurado, o el de
    su ficha como clasificador con sus etiquetas de siempre.

    Una cadena en `nlp_models` es sólo el id, como desde #119; el objeto, en
    `detect_clickbait`, trae además el modo y las etiquetas. Desde #230, de la
    configuración y la ficha del idioma: en uno que la señal no analiza no hay
    nada que devolver, y `model_id_of` lo dice. La puerta va antes.
    """
    configured = _configured_models(language).get(signal)
    if isinstance(configured, ModelWithInvocation):
        return configured
    return ModelWithInvocation(id=configured or model_id_of(signal, language))


def effective_card(signal: str, language: Language) -> ModelCard:
    """La ficha que se publica, con el modelo que se ejecuta de verdad.

    Cuando el modelo está sobrescrito por configuración pasan dos cosas, y las
    dos importan:

    1. **El `model_id` publicado es el efectivo.** Si no, se reabre el fallo que
       #116 vino a cerrar: dos cadenas para el mismo modelo, una divulgada y otra
       ejecutada, divergiendo sin que nada falle.
    2. **Las limitaciones medidas NO se publican.** Son de otro modelo: se
       midieron sobre él, issue a issue (#109, #115, #121). Heredarlas sería
       divulgar como propias unas medidas ajenas, que es peor que no tener
       ninguna — y la ausencia es información: dice que eso es un experimento,
       no una señal caracterizada.

    Lo que SÍ sobrevive es lo que describe **el hueco** y no a su ocupante: qué
    dimensión mide, de qué tipo es y qué tarea cumple. Por eso se conserva el
    resto de la ficha en vez de devolverla vacía.

    Y en las dos ramas, **las notas de operación no salen** (#211): son de quien
    opera el sistema, no de quien lee la señal. Por aquí pasan
    ``describe_models``, el catálogo y el orquestador, así que ésta es la única
    puerta entre la ficha declarada y la publicada.

    Desde #93, un umbral puesto por configuración añade un aviso delante: ver
    ``_with_threshold_notice``. Y desde #159 cuenta también CÓMO se llama al
    modelo: un zero-shot o un clasificador con otras etiquetas es otra señal
    aunque el id sea el mismo, y la ficha publica qué se le pregunta.

    Desde #230, la de un idioma. Si la señal no tiene ficha en él, sólo lo
    analiza con un modelo puesto por configuración, y se publica como cualquier
    modelo cambiado: el hueco de su ficha inglesa —dimensión y tipo—, sin
    medidas. Pedirla en un idioma que la señal no analiza es un error de quien
    llama: la puerta (`reason_if_not_analyzed`) va antes.

    Y desde #234, la revisión de los pesos (``revision``): con un modelo
    puesto por configuración se publica la de la ficha mientras el id sea el
    suyo, aunque se le llame de otra forma, porque los pesos son los mismos;
    con otro id, ``None``, porque ése no se fija ni se hornea.
    """
    if not _analyzes(signal, language):
        raise ValueError(
            f"La señal «{signal}» no analiza titulares en {LANGUAGE_NAMES[language]}."
        )
    declared = declared_card(signal, language)
    configured = _configured_models(language).get(signal)
    if isinstance(configured, ModelWithInvocation):
        invocation, model = configured, configured.id
    else:
        invocation, model = None, configured

    if declared is not None and (
        not model or (model == declared["model_id"] and _as_measured(invocation))
    ):
        return _with_threshold_notice(signal, language, _publishable(declared))

    card = declared or cards_in(ENGLISH)[signal]
    if declared is None:
        substitution = f"Este modelo se ha puesto por configuración para los titulares en {LANGUAGE_NAMES[language]}, que la señal no analiza con ningún modelo medido en este proyecto."
    elif model != declared["model_id"]:
        substitution = f"Este modelo se ha puesto por configuración en lugar de `{declared['model_id']}`, así que las limitaciones medidas de aquél no se publican aquí: eran suyas."
    else:
        substitution = "Este modelo se llama por configuración de otra forma que como se midió, así que sus limitaciones medidas no se publican aquí: eran de la otra forma."
    zero_shot = invocation is not None and invocation.task == dedicated.ZERO_SHOT
    published: ModelCard = {
        **_publishable(card),
        "language": language,
        "model_id": model,
        "revision": card["revision"] if model == card["model_id"] else None,
        "name": f"{model} ({'zero-shot, ' if zero_shot else ''}puesto por configuración)",
        "limitations": [
            f"SIN EVALUAR EN ESTE PROYECTO. {substitution} Lo que sigue siendo cierto es lo que describe la señal y no al modelo — mide `{card['dimension']}` y es de tipo `{card['type']}`.",
            *_how_it_is_called(invocation),
        ],
    }
    if zero_shot:
        published["task"] = (
            "Clasifica el titular como clickbait vs factual con un modelo zero-shot: "
            "no se entrenó para esta tarea, y elige entre las etiquetas que se le "
            "preguntan."
        )
    return _with_threshold_notice(signal, language, published)


def _as_measured(invocation: ModelWithInvocation | None) -> bool:
    """¿Se llama al modelo como se midió: clasificador, con sus etiquetas?"""
    return invocation is None or (
        invocation.task == dedicated.CLASSIFICATION
        and invocation.labels in (None, dedicated.LABELS)
    )


def _how_it_is_called(invocation: ModelWithInvocation | None) -> list[str]:
    """Lo que la ficha tiene que decir del modo y de las etiquetas (#159)."""
    if invocation is None:
        return []
    if invocation.task == dedicated.ZERO_SHOT:
        questions = invocation.labels or dedicated.ZERO_SHOT_LABELS
        items = " y ".join(
            f"«{question}» (→ {label})" for question, label in questions.items()
        )
        return [
            f"ZERO-SHOT: no se entrenó para esta tarea; se le pregunta entre {items}. La redacción de esas etiquetas forma parte de la pregunta: con otras, el mismo modelo da otro resultado."
        ]
    if invocation.labels:
        translation = ", ".join(
            f"«{word}» → {label}" for word, label in invocation.labels.items()
        )
        return [f"Sus etiquetas se traducen así: {translation}."]
    return []


def _with_threshold_notice(
    signal: str, language: Language, card: ModelCard
) -> ModelCard:
    """La ficha, con un aviso delante si el umbral no es el de sus medidas (#93).

    Al revés que con otro modelo (#119), las limitaciones NO se quitan: el
    modelo es el mismo, y límites como «sólo inglés» o «acoplada al léxico»
    siguen siendo ciertos. Lo que deja de valer son las cifras de acierto,
    medidas con el umbral por defecto, y eso es lo que dice el aviso.
    """
    if signal not in _DETECTOR_THRESHOLDS:
        return card
    default = _DETECTOR_THRESHOLDS[signal]
    threshold = get_threshold(signal, language)
    if threshold == default:
        return card
    notice = (
        f"UMBRAL PUESTO POR CONFIGURACIÓN: {threshold:g} en lugar de {default:g}. "
        f"Las cifras de esta ficha se midieron con {default:g}; con este umbral, "
        "la precisión y el recall son otros, sin medir en este proyecto."
    )
    return {**card, "limitations": [notice, *card["limitations"]]}


def _publishable(card: DeclaredCard) -> ModelCard:
    """La ficha sin las notas de operación (#211).

    Clave a clave y no copiando el diccionario: así no se cuela nada que se
    declare de más, y si ``ModelCard`` gana un campo, pyright exige
    añadirlo aquí.
    """
    return {
        "signal": card["signal"],
        "language": card["language"],
        "model_id": card["model_id"],
        "revision": card["revision"],
        "name": card["name"],
        "task": card["task"],
        "type": card["type"],
        "dimension": card["dimension"],
        "limitations": card["limitations"],
        "backend": card["backend"],
    }
