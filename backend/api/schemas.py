"""Contrato de la API REST: análisis, catálogo, ejecución, historial y asistente.

Lo que hay aquí describe **el sistema que sirve el análisis** —qué servidores MCP
están conectados, qué herramientas exponen, cómo se ejecuta una y qué quedó
registrado—, no qué es el clickbait. Ese vocabulario vive en
``backend/analysis/domain.py``.

El criterio para saber dónde va un tipo: **si borraras la API REST y el servidor
MCP y dejaras sólo una función de Python que analiza titulares, ¿seguiría
haciendo falta?** Si la respuesta es sí, es dominio y va en ``analysis/``; si es
no, es contrato y va aquí.

La dependencia va en **un solo sentido**: este fichero importa de ``analysis/``,
nunca al revés. El dominio no sabe que lo están sirviendo, y por eso puede
servirse también por MCP. El día que ``analysis/`` necesite importar de aquí,
algo está mal colocado.

(``ToolModelCard`` ilustra la dirección permitida: se queda aquí —es el catálogo
hablando de sus componentes, o sea sistema— pero usa ``SignalType`` y
``Dimension``, que son dominio.)
"""

import re
from datetime import datetime
from enum import Enum
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    computed_field,
    model_validator,
)

from backend.agent.traza import EstadoFinal, PasoHerramienta, PasoModelo, Turno
from backend.analysis.domain import (
    AnalyzeResponse,
    Dimension,
    SignalResult,
    SignalType,
)
from backend.config.settings import settings
from backend.core.idioma import Idioma
from backend.integrations.llm.base import Disponibilidad
from backend.integrations.llm.grabado import InfoGrabacion
from backend.integrations.llm.model_card import FichaLLM

# --------------------------------------------------------------------------
# Análisis — POST /analyze
# --------------------------------------------------------------------------


class AnalyzeResult(BaseModel):
    """El análisis, más el id con el que quedó registrado en el historial.

    Un **sobre de la capa REST**, y por eso vive aquí y no en ``domain.py``: el
    id es de la fila de SQLite, no del clickbait. Aplicando el criterio de este
    fichero —si borraras la API, ¿seguiría haciendo falta?— la respuesta es no.

    Se compararon tres formas de sacar el id (#133) y ésta es la única que
    cumple las cuatro condiciones a la vez: no toca el dominio, viaja **tipada**
    al cliente generado, deja intacta la fachada MCP y no ensucia el payload
    guardado.

    **La descartada interesante es la cabecera ``Location``**, que es lo que
    haría un diseño REST de manual. Su problema es de garantías, no de estilo:
    una cabecera no viaja por el documento OpenAPI, así que el cliente recibiría
    un ``string | null`` sin tipo detrás, tendría que parsear una URL para
    recuperar un entero, y **el día que el backend dejara de mandarla no fallaría
    ningún guardián del CI**. Justo lo contrario de lo que se montó en #126.

    La otra descartada, un campo en ``AnalyzeResponse``, creaba además una
    contradicción **permanente**, y conviene no confundirla con deuda de datos:
    ``record()`` recibe el payload ANTES de que exista el id, así que TODA fila
    futura guardaría ``id: null`` mientras la respuesta devolvió ``id: 42``.
    Repoblar la base no lo arregla — el código nuevo vuelve a producirlo. La
    salida sería escribir dos veces (insertar, leer el id, volcar de nuevo y
    ``UPDATE``): dos escrituras por un campo que el sobre da gratis.

    Precio: un nivel de anidamiento (``respuesta.analysis.signals``). Se paga una
    vez, en el servicio de Angular.
    """

    id: int | None = Field(
        default=None,
        description=(
            "Id de la entrada del historial, o `null` si no se pudo registrar. "
            "Es opcional a propósito: `record()` no lanza cuando la escritura "
            "falla, porque perder un análisis correcto por un disco lleno sería "
            "peor que no guardarlo. La interfaz tiene que saber funcionar sin él."
        ),
    )
    analysis: AnalyzeResponse

    # El campo se llamó `analisis` en la issue, escrita el 2026-09-03. Pasó a
    # inglés al implementarla porque #134 —del día siguiente— fijó que las claves
    # de máquina van en inglés y sin diacríticos, y un nombre de campo lo es tanto
    # como el valor de un enum: viaja en el JSON y acaba en `schema.d.ts`.


# --------------------------------------------------------------------------
# Catálogo de herramientas — GET /tools
#
# El catálogo NO es un menú de lanzamiento: es la superficie que responde «qué
# compone este sistema y con qué límites». Por eso cada herramienta puede traer
# su ficha de modelo, y no sólo su nombre y su esquema.
# --------------------------------------------------------------------------


class ServerStatus(str, Enum):
    """Estado de un servidor MCP consultado."""

    OK = "ok"
    UNREACHABLE = "unreachable"  # no respondió, o tardó más que el timeout


class ServerInfo(BaseModel):
    """Un servidor MCP declarado en la configuración, respondiera o no.

    Aparece aunque esté caído: es lo que convierte «seguir operando con los
    restantes y reflejar el estado degradado» en algo observable en vez de en
    una lista más corta sin explicación.
    """

    url: str
    name: str | None = Field(
        default=None,
        description="Nombre que el propio servidor declara en el handshake.",
    )
    status: ServerStatus
    tool_count: int = 0
    detail: str | None = Field(
        default=None, description="Motivo legible cuando no se pudo consultar."
    )


class ToolModelCard(BaseModel):
    """Ficha del modelo que hay detrás de una señal de análisis.

    Es lo que evita que el catálogo enseñe «detect_clickbait_linear — Señales de
    análisis» y esconda que es interpretable, que mide forma y que su F1 cae
    fuera de dominio. Reutiliza los enums de las señales en vez de duplicar
    cadenas sueltas.

    Publicaba tres de los siete campos de la ficha hasta #128, y con eso la
    pantalla no podía enseñar ni cómo se llama el modelo ni qué hace: seguía
    diciendo «detect_clickbait_linear», que es justo lo que este tipo existe para
    evitar. El dato estaba en ``MODEL_CARDS`` y no salía — la misma forma que los
    cuatro huecos de #133.

    Desde #230 es la ficha de UN idioma: una señal trae una por cada idioma en
    que la analiza un modelo, y ``language`` dice cuál.
    """

    name: str = Field(
        description="Etiqueta para personas: «Modelo lineal interpretable (…)»."
    )
    task: str = Field(description="Qué hace, en una frase.")
    model_id: str | None = Field(
        default=None,
        description=(
            "Identificador en HuggingFace del modelo que hay detrás. `null` en "
            "el léxico y el lineal, que no son un modelo descargable — y ese "
            "`null` es información, no un hueco: dice que la señal es código "
            "propio y auditable."
        ),
    )
    revision: str | None = Field(
        default=None,
        description=(
            "El commit del Hub de esos pesos, entero (#234): las medidas de la "
            "ficha son de ellos, y es el que se sirve. `null` donde no hay "
            "modelo descargable, y en un modelo puesto por configuración, que no "
            "se fija."
        ),
    )

    type: SignalType
    dimension: Dimension
    limitations: list[str]
    language: Idioma = Field(
        description=(
            "El idioma de los titulares que analiza este modelo (#230), en BCP 47."
        )
    )


class ToolInfo(BaseModel):
    """Una herramienta del catálogo, con su procedencia y sus metadatos."""

    name: str
    description: str | None = Field(
        default=None, description="Docstring de la tool, tal como la lee el LLM."
    )
    input_schema: dict[str, Any] = Field(
        description=(
            "Esquema JSON de los parámetros, CRUDO. No se aplana: perdería las "
            "restricciones (mínimos, máximos, valores por defecto) que la "
            "interfaz necesita para validar el formulario antes de enviar."
        )
    )

    category: str | None = Field(
        default=None,
        description="Qué tipo de trabajo hace: fuente, señal de análisis o utilidad.",
    )
    integration: str | None = Field(
        default=None,
        description=(
            "Paquete del que procede (nyt, guardian, weather, nlp). None si es "
            "del núcleo y no envuelve ninguna fuente externa."
        ),
    )
    server: str = Field(description="Servidor MCP que la expone.")

    model_cards: list[ToolModelCard] = Field(
        description=(
            "Las fichas de una señal de análisis, una por cada idioma que analiza "
            "(#230), empezando por el inglés; vacía para el resto. Hasta #230 era "
            "`model_card`, una sola."
        ),
    )


class CatalogResponse(BaseModel):
    """Catálogo completo: qué servidores se consultaron y qué ofrecen."""

    servers: list[ServerInfo]
    tools: list[ToolInfo]

    @computed_field
    @property
    def degraded(self) -> bool:
        """¿Falta algún servidor por responder?

        Va como campo calculado y no como ``@property`` a secas porque la
        interfaz lo necesita EN EL JSON: una propiedad normal no se serializa,
        y obligaría al frontend a recorrer la lista para deducir lo mismo.
        """
        return any(s.status != ServerStatus.OK for s in self.servers)


# --------------------------------------------------------------------------
# Ejecución de una herramienta — POST /tools/{name}/execute
# --------------------------------------------------------------------------


class ExecuteRequest(BaseModel):
    """Parámetros con los que invocar la herramienta.

    Van en un diccionario libre y no en campos declarados porque **cada
    herramienta tiene los suyos**: la forma correcta la publica su
    ``input_schema`` en el catálogo, y contra ese esquema se validan antes de
    ejecutar.
    """

    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="Argumentos de la herramienta, según su `input_schema`.",
    )


class ExecuteStatus(str, Enum):
    """Cómo acabó la ejecución."""

    OK = "ok"
    ERROR = "error"  # la herramienta se ejecutó y falló


class ExecuteResponse(BaseModel):
    """Resultado de ejecutar una herramienta.

    Que la herramienta falle **no es un error HTTP**: la petición era válida y
    el servidor la atendió: lo que falló es el análisis. Por eso se responde 200
    con ``status`` en ``error``, igual que una señal caída en ``/analyze`` no
    tumba la respuesta. Los códigos de error se reservan para lo que sí es
    culpa de la petición: 404 si la herramienta no existe, 422 si los argumentos
    no encajan en su esquema.
    """

    tool: str
    server: str
    status: ExecuteStatus
    arguments: dict[str, Any] = Field(
        description=(
            "Los argumentos con que se ejecutó, tal como llegaron. El historial "
            "guarda la respuesta, y con ella quedan (R9.2): sin ellos, una "
            "búsqueda de noticias no dice qué se buscó. Lo guardado antes de "
            "#292 no los trae."
        )
    )

    data: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Salida estructurada de la herramienta, tal como la declara su "
            "`output_schema`. Las que devuelven texto o listas llegan envueltas "
            "en `result`, porque el protocolo sólo deja sin envolver los "
            "objetos."
        ),
    )
    detail: str | None = Field(
        default=None, description="Motivo legible cuando `status` es `error`."
    )


# --------------------------------------------------------------------------
# Historial — GET /history
#
# Se guardan ANÁLISIS, no invocaciones de herramienta: un `POST /analyze` es
# UNA entrada, no cinco. La traza de invocaciones ya vive en los logs.
# --------------------------------------------------------------------------


class HistoryKind(
    str, Enum
):  # Añadir str es un MIXIN!!! (Herencia múltiple para obtener funciones como json.dumps, el cual no funciona con Enum puro)
    """Define qué acción produjo la entrada en el historial."""

    ANALYSIS = "analysis"  # Generado por POST /analyze (señales contrastadas)
    TOOL = "tool"  # Generado por POST /tools/{name}/execute (herramienta suelta)


class Origin(str, Enum):
    """Desde dónde se pidió la entrada en el historial. El prototipo distingue chat y formulario."""

    FORM = "form"  # sin usar: el formulario llama a `POST /analyze` y queda como `API`
    CHAT = "chat"  # sin usar: las conversaciones no van al historial (decidido en H5)
    API = "api"  # lo que se escribe hoy, venga del formulario o de una llamada directa


class HistoryEntry(BaseModel):
    """Una entrada del historial.

    Sobre por qué unos campos son enums y otros cadenas sueltas: los enums
    describen lo que se calcula AHORA, y publican en OpenAPI el conjunto cerrado
    de valores para que el cliente pueda generar un tipo unión. Pero esto son
    **datos leídos de disco, que pudo escribir otra versión del código**, y un
    enum sobre eso es una bomba de relojería: el día que cambie un valor, las
    filas antiguas dejan de validar y `GET /history` devuelve un 500 por una
    entrada de hace seis meses.

    De ahí el reparto: `kind` y `origin` son un conjunto minúsculo, estable y
    bajo nuestro control (si cambiara, se migraría a mano) → enum. `verdict`
    procede de ``OverallVerdict``, un vocabulario de dominio que va a CRECER
    conforme se añadan tipos de clickbait → cadena. `status` se queda en cadena
    porque su significado aún difiere entre tipos —en un análisis es «alguna
    señal funcionó», en una herramienta es «no falló»— y eso se replantea al
    llegar el filtrado (#103).
    """

    id: int
    created_at: datetime
    kind: HistoryKind
    origin: Origin

    headline: str | None = Field(
        default=None,
        description=(
            "Titular analizado, o el argumento `headline` de una ejecución "
            "suelta. Nulo si la herramienta no lo lleva."
        ),
    )
    tool: str | None = Field(
        default=None, description="Herramienta invocada. Nulo en análisis completos."
    )
    verdict: str | None = Field(
        default=None, description="Veredicto global. Nulo en ejecuciones sueltas."
    )
    status: str

    payload: dict[str, Any] = Field(
        description=(
            "La respuesta COMPLETA que se devolvió en su momento. Es lo que "
            "permite volver a mostrar el resultado sin reejecutar — que además "
            "de costar ~20 s podría dar otro resultado, porque las señales "
            "remotas no son deterministas."
        )
    )


class RetentionPolicy(BaseModel):
    """Política de retención vigente, para que la interfaz no la cablee.

    Va en la respuesta porque la pantalla la necesita para dos cosas, y las dos
    son de usabilidad, no de adorno:

    1. **Explicar por qué faltan análisis viejos.** La poda es invisible, y eso
       es justo el problema: quien analizó algo hace cuarenta días y no lo
       encuentra no piensa «se habrá podado», piensa que la aplicación ha perdido
       sus datos. Un borrado silencioso se lee como un fallo.
    2. **Acotar el selector de fechas.** Un calendario libre que permita pedir
       «hace seis meses» y devuelva siempre vacío es una mala experiencia.

    Y va aquí en vez de como constantes en Angular para que esos números salgan
    de la configuración REAL: cableados, se desincronizarían el día que cambie
    el `.env` y la pantalla seguiría prometiendo 30 días.
    """

    max_entries: int = Field(description="Entradas conservadas. 0 = sin límite.")
    max_days: int = Field(description="Días conservados. 0 = sin límite.")


class HistoryPage(BaseModel):
    """Una página del historial, en orden cronológico inverso."""

    items: list[HistoryEntry]
    total: int = Field(
        description=(
            "Entradas totales que casan con el filtro, no las de esta página. La "
            "interfaz lo necesita para paginar; sin él sólo puede saber si hay "
            "más pidiendo la siguiente. Ojo con leerlo como «cuántos análisis he "
            "hecho»: con retención activa es «cuántos se conservan»."
        )
    )
    limit: int
    offset: int
    retention: RetentionPolicy


# --------------------------------------------------------------------------
# El asistente — POST /chat, GET /chat/{id} y GET /agent (#189)
#
# Los pasos de la traza, el historial, la disponibilidad y la ficha son los
# tipos del agente y del cliente del modelo, NO copias: la API los publica tal
# cual se producen, así que el contrato no puede separarse de lo que hay detrás.
# Es la dirección de siempre: `api/` importa de ellos, y ellos no saben que se
# les sirve.
# --------------------------------------------------------------------------


# Las herramientas de un turno del historial (#192): nombres como los del
# catálogo, y como mucho tantos como tiene el catálogo entero. Era 12, el de
# #188, y se quedó corto al llegar el catálogo a 14 sin que nada avisara: un
# turno con 13 habría dado un 422 al preguntar lo siguiente. Desde #292 lo vigila
# una prueba contra el catálogo que se sirve (`test_chat.py`).
NOMBRE_DE_HERRAMIENTA = re.compile(r"[A-Za-z0-9_\-]{1,64}")
MAX_HERRAMIENTAS_POR_TURNO = 14


class ChatRequest(BaseModel):
    """Un mensaje al asistente, con el texto de los turnos anteriores.

    El servidor no guarda nada entre turnos: el historial lo manda el cliente,
    y sólo con el texto, sin los resultados de las herramientas (decidido al
    definir H5, por la ventana del modelo).
    """

    message: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ] = Field(description="Lo que se le pregunta al asistente.")
    history: list[Turno] = Field(
        default_factory=list,
        description=(
            "Los turnos anteriores, del más antiguo al más reciente, sólo con su "
            "texto. El rol es `user` o `assistant`: el de sistema lo pone el "
            "servidor, y un cliente no puede colar otro. Los del asistente "
            "pueden llevar en `tools` los nombres de las herramientas que usaron "
            f"(como mucho {MAX_HERRAMIENTAS_POR_TURNO}), sin sus resultados. "
            "Tiene un tope en caracteres, texto y nombres, que da la "
            "configuración; por encima, 422, y hay que quitar los turnos más "
            "antiguos."
        ),
    )

    @model_validator(mode="after")
    def _historial_dentro_de_la_ventana(self) -> "ChatRequest":
        """Un historial que desborde la ventana, Ollama lo recorta en SILENCIO
        y el modelo elige mal sin que nada falle (PR #176): se rechaza antes.

        Los nombres de las herramientas también llegan al modelo (#192), así
        que cuentan; y son NOMBRES, así que por ahí no entra texto libre."""
        for turno in self.history:
            nombres = turno.get("tools") or []
            if nombres and turno["role"] != "assistant":
                raise ValueError("Sólo los turnos del asistente llevan herramientas.")
            if len(nombres) > MAX_HERRAMIENTAS_POR_TURNO:
                raise ValueError(
                    f"Un turno lleva {len(nombres)} herramientas y el tope es "
                    f"{MAX_HERRAMIENTAS_POR_TURNO}."
                )
            if not all(NOMBRE_DE_HERRAMIENTA.fullmatch(nombre) for nombre in nombres):
                raise ValueError(
                    "Una herramienta del historial no tiene forma de nombre."
                )
        caracteres = sum(
            len(turno["content"])
            + sum(len(nombre) for nombre in turno.get("tools") or [])
            for turno in self.history
        )
        tope = settings.chat_max_history_chars
        if caracteres > tope:
            raise ValueError(
                f"El historial tiene {caracteres} caracteres y el tope es {tope}: "
                "quita los turnos más antiguos."
            )
        return self


class ChatAccepted(BaseModel):
    """La conversación, aceptada: con este id se escucha `GET /chat/{id}/events`
    o se sondea `GET /chat/{id}`."""

    id: str = Field(
        description=(
            "Imposible de adivinar a propósito: la aplicación no tiene "
            "autenticación, y quien tiene el id puede leer la conversación."
        )
    )


class ChatStatus(str, Enum):
    """En qué punto está una conversación."""

    QUEUED = "queued"  # esperando a que termine otra: la GPU es una
    RUNNING = "running"
    DONE = "done"  # terminada; cómo, lo dice `result.status`


class ChatOutcome(BaseModel):
    """Cómo acabó una conversación, sin los pasos, que van en `ChatJob.steps`.

    `status` distingue cuatro finales (`agent/traza.py`): `answered`,
    `empty_answer` y `max_rounds` tienen pasos que enseñar aunque no haya texto
    (R6.13); `failed` trae en `detail` una frase que se puede publicar.
    """

    status: EstadoFinal
    answer: str
    detail: str | None = None
    rounds: int
    total_s: float


class PasoHerramientaPublicado(PasoHerramienta):
    """Una herramienta de la traza, tal como la publica la API.

    Es el paso del agente, sin copiarlo, más `signal`: si la herramienta es una
    señal y funcionó, el `SignalResult` que produciría el orquestador con su
    `data`, para que la interfaz la pinte con la misma tarjeta que el análisis
    (#191). La regla del voto se queda en `analysis/`; el agente no la conoce y
    la interfaz no la repite.
    """

    signal: SignalResult | None


# Cada paso es una vuelta del modelo o una herramienta, y `kind` dice cuál: así
# el cliente generado recibe una unión con discriminante en vez de un objeto
# libre.
PasoDeLaTraza = Annotated[
    PasoModelo | PasoHerramientaPublicado, Field(discriminator="kind")
]


class LiveRound(BaseModel):
    """La vuelta del modelo que se está escribiendo AHORA, trozo a trozo.

    Sólo existe mientras el modelo escribe: al cerrarse la vuelta pasa a la
    traza como un paso más, y si acabó pidiendo herramientas su texto no se
    publica, como no se publicaba antes. Del razonamiento se cuenta cuánto
    lleva, nunca qué dice: no está verificado y a veces trae cifras inventadas.
    """

    round: int
    text: str = Field(description="Lo que lleva escrito de la respuesta.")
    thinking_tokens: int = Field(description="Cuántos tokens lleva razonando.")


class ChatJob(BaseModel):
    """Una conversación, tal como está AHORA: se escucha o se sondea mientras
    trabaja.

    La traza es **acumulada**: crece entre sondeo y sondeo, así que cada
    herramienta que acaba se puede enseñar antes de que el modelo haya escrito
    una palabra (§12 de `docs/arquitectura.md`). Las tarjetas salen del `data`
    de cada paso de herramienta, nunca de `result.answer` (R13.4).
    """

    id: str
    status: ChatStatus
    created_at: datetime
    steps: list[PasoDeLaTraza]
    result: ChatOutcome | None = Field(
        default=None, description="`null` mientras `status` no sea `done`."
    )
    live: LiveRound | None = Field(
        default=None,
        description=(
            "La vuelta del modelo en curso, o `null` si no hay ninguna: en cola, "
            "con una herramienta o terminada. Con respuestas grabadas, siempre "
            "`null`: la respuesta llega de golpe."
        ),
    )


class AgentPrompt(BaseModel):
    """El prompt de sistema en uso, versionado y consultable (R13.5)."""

    name: str = Field(description="El fichero de `backend/agent/prompts/`.")
    text: str


class AgentInfo(BaseModel):
    """Todo lo que la interfaz necesita saber del asistente antes de usarlo.

    Si se puede usar ahora y por qué no (R6.14: sin controles que no puedan
    funcionar), qué modelo es y sus límites medidos (R13.7), y qué
    instrucciones recibe (R13.5). No es `describe_models`: ésa la sirve el MCP,
    que no conoce la configuración del agente.

    Y si sus respuestas son grabadas (#265), que la interfaz tiene que decir
    siempre, sin que haya que abrir la ficha.
    """

    availability: Disponibilidad
    model_card: FichaLLM
    recording: InfoGrabacion | None = Field(
        description=(
            "Si las respuestas del asistente son GRABADAS (#265): de qué modelo, "
            "de qué día y sobre qué commit. `null` si es el modelo respondiendo "
            "ahora, o si no hay asistente. La interfaz avisa siempre que no sea "
            "`null`, y lo lee de aquí: nunca del nombre del modelo ni del texto "
            "de `availability`."
        )
    )
    prompt: AgentPrompt
    max_history_chars: int = Field(
        description=(
            "Cuántos caracteres de historial admite `POST /chat`, sumando el "
            "texto de todos los turnos. Va aquí, y no escrito en la interfaz, "
            "para que ésta recorte los turnos más antiguos ANTES de enviar y el "
            "número salga de la configuración real (#191)."
        )
    )
