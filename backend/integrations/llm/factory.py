"""Qué modelo de lenguaje hay configurado de verdad: el backend, si está
disponible y qué ficha se publica.

Como `nlp/factory.py`, es el ÚNICO módulo de este paquete que lee `settings`, y
`tests/test_architecture.py` lo vigila: el cliente recibe su configuración, así
que se prueba sin montar un entorno.

`llm_backend` vale `None` por defecto, y entonces no hay agente: es el estado
«sin configurar» de R6.10 y R6.14, distinto de «configurado pero apagado», que
es lo normal cuando nadie tiene abierta una sesión en la máquina de la GPU.

Con `grabado` (#265), el backend reproduce una grabación, y la ficha es la suya:
el texto lo escribió el modelo que se grabó, no el de `llm_model`, que entonces
no se usa. `recording()` dice, para la pantalla, que las respuestas son
grabadas.
"""

from functools import lru_cache

from backend.config.settings import settings
from backend.integrations.llm import recorded
from backend.integrations.llm.base import Availability, LLMBackend
from backend.integrations.llm.model_card import CARD, LLMCard
from backend.integrations.llm.ollama import OllamaClient
from backend.integrations.llm.recorded import RecordingInfo, RecordingPlayer


@lru_cache(maxsize=4)
def _backend_for(
    backend: str,
    url: str,
    model: str,
    num_ctx: int,
    keep_alive: str,
    timeout: float,
    temperature: float,
    presence_penalty: float,
    num_predict: int | None,
) -> LLMBackend:
    """Un cliente por configuración, construido la primera vez que hace falta.

    **La clave de caché es la configuración entera** (#119): cambiar un ajuste
    produce otro cliente, y nadie queda atado a lo que hubiera al importar.
    """
    match backend:
        case "ollama":
            return OllamaClient(
                url,
                model,
                num_ctx=num_ctx,
                keep_alive=keep_alive,
                timeout=timeout,
                temperature=temperature,
                presence_penalty=presence_penalty,
                num_predict=num_predict,
            )
        case _:
            raise ValueError(f"Backend de modelo de lenguaje desconocido: {backend}")


@lru_cache(maxsize=4)
def _player_for(name: str) -> RecordingPlayer:
    """Un reproductor por grabación, que lee su fichero una sola vez.

    Aparte de `_backend_for` porque de la configuración sólo le importa el
    nombre: con la clave entera, cambiar la URL de Ollama lo volvería a leer.
    """
    return RecordingPlayer(recorded.FOLDER / f"{name}.json")


def get_llm_backend() -> LLMBackend | None:
    """El backend que dice la configuración AHORA, o `None` si no hay agente."""
    if settings.llm_backend is None:
        return None
    if settings.llm_backend == "grabado":
        return _player_for(settings.llm_recording)
    return _backend_for(
        settings.llm_backend,
        settings.llm_url,
        settings.llm_model,
        settings.llm_num_ctx,
        settings.llm_keep_alive,
        settings.llm_timeout,
        settings.llm_temperature,
        settings.llm_presence_penalty,
        settings.llm_num_predict,
    )


async def availability() -> Availability:
    """Si el asistente se puede usar ahora, con los cuatro estados de R6.14."""
    backend = get_llm_backend()
    if backend is None:
        return Availability(
            "not_configured",
            "El asistente no está configurado en este despliegue.",
        )
    return await backend.availability()


def effective_card() -> LLMCard:
    """La ficha que se publica, con el modelo que se usa de verdad.

    Si el modelo configurado no es el de la ficha, se publica el configurado y
    las limitaciones medidas NO: eran de otro modelo (#119). Sobrevive lo que
    describe el hueco —la tarea y el tipo—, no a su ocupante.

    Con `grabado`, la de la grabación (#265): dice de cuándo es, sobre qué
    commit, y que sólo responde a lo grabado.
    """
    if settings.llm_backend == "grabado":
        return _player_for(settings.llm_recording).card()

    configured = settings.llm_model
    if configured == CARD["model_id"]:
        return CARD

    return {
        **CARD,
        "model_id": configured,
        "name": f"{configured} (puesto por configuración)",
        "limitations": [
            f"SIN EVALUAR EN ESTE PROYECTO. Este modelo se ha puesto por configuración en lugar de `{CARD['model_id']}`, así que las limitaciones medidas de aquél no se publican aquí: eran suyas. Lo que sigue siendo cierto es lo que describe el hueco y no al modelo: es de tipo `{CARD['type']}`, y el veredicto no es suyo.",
        ],
    }


def recording() -> RecordingInfo | None:
    """Si las respuestas son grabadas: de qué modelo, de cuándo y sobre qué
    commit (#265). La pantalla lo avisa siempre que no sea `None`.

    También es `None` si la grabación no se puede leer: entonces el asistente
    no está disponible, y lo explica `availability()`.
    """
    if settings.llm_backend != "grabado":
        return None
    return _player_for(settings.llm_recording).info()
