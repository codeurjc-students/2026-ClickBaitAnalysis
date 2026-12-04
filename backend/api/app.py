"""Aplicación REST.

**Segundo punto de entrada del backend**, independiente del servidor MCP de
``backend/main.py``: aquel arranca con ``mcp.run(transport="stdio")`` y sirve a
un cliente MCP; éste arranca con uvicorn y sirve al frontend.

    uvicorn backend.api.app:app --reload

Los dos son **fachadas sobre el mismo núcleo**, no una encima de la otra. Por
eso ``/analyze`` llama a la orquestación importándola, y ``/health`` reutiliza
el mismo ``check_health`` que la tool MCP, en vez de dar un rodeo por el
protocolo: pasar por MCP significaría serializar a JSON *string* y volver a
parsear, para acabar en la misma función.

Se descartaron dos alternativas: montar la API dentro de ``main.py`` compartiendo
el objeto ``mcp`` en memoria
y hacer que la API sea cliente MCP por HTTP desde ya (obliga a cambiar el
transporte a ``streamable-http`` antes de necesitarlo). Esa decisión se afronta
al llegar a ``/tools``, que sí necesita la capa MCP: enumerar las herramientas
conectadas en runtime no se puede hacer importando módulos.
"""

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

import structlog
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.sse import EventSourceResponse, ServerSentEvent

from backend.agent import prompts
from backend.analysis.domain import AnalyzeRequest
from backend.analysis.orchestrator import analyze, precalentar
from backend.api import chat, history
from backend.api.catalog import fetch_catalog
from backend.api.execute import execute_tool
from backend.api.ratelimit import RESPUESTA_429, limitar_peticiones
from backend.api.schemas import (
    AgentInfo,
    AgentPrompt,
    AnalyzeResult,
    CatalogResponse,
    ChatAccepted,
    ChatJob,
    ChatRequest,
    ExecuteRequest,
    ExecuteResponse,
    HistoryEntry,
    HistoryKind,
    HistoryPage,
    Origin,
    RetentionPolicy,
)
from backend.config.settings import settings
from backend.core.health import Salud, check_health
from backend.core.logging import avisar_si_faltan_claves, configure_logging

# Las tres excepciones son vocabulario del MECANISMO, no de la fachada: viven
# donde se lanzan (#137). Importarlas de `api.execute` las haría parecer suyas.
from backend.core.mcp.tools import (
    InvalidArguments,
    ServerUnavailable,
    ToolNotFound,
    ToolTimeout,
)
from backend.integrations.llm.factory import (
    disponibilidad,
    ficha_efectiva,
    grabacion,
)

log = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Configura el logging al arrancar, no al importar.

    Importar el módulo no debe tener efectos secundarios: los tests lo importan
    para construir el cliente y no deberían heredar la configuración global de
    structlog.
    """
    configure_logging()
    log.info(
        "api.start",
        service="clickbait-api",
        nlp_backend=settings.nlp_backend,
        cors_origins=settings.cors_origins,
        preheat_models=settings.preheat_models,
    )
    avisar_si_faltan_claves()

    # Precalentado BLOQUEANTE, a propósito (#125). Hacerlo en segundo plano
    # dejaría a uvicorn aceptando conexiones mientras los modelos cargan: las
    # primeras peticiones seguirían siendo lentas y encima no habría forma
    # limpia de saber cuándo está listo. Bloquear es lo que quiere un
    # orquestador de contenedores — el servicio no está *ready* hasta que lo
    # está — a cambio de un `start_period` generoso en el healthcheck de H4.
    if settings.preheat_models:
        inicio = time.perf_counter()
        tiempos = await precalentar()
        log.info(
            "api.preheat",
            total_s=round(time.perf_counter() - inicio, 1),
            **{k: round(v, 1) for k, v in tiempos.items()},
        )

    yield


app = FastAPI(
    title="ClickBait Analysis API",
    description=(
        "API REST del TFG *Agente inteligente basado en MCP para la detección y "
        "análisis de clickbait en medios digitales*.\n\n"
        "El sistema **no emite un veredicto único de caja negra**: contrasta "
        "varias señales de distinta naturaleza (interpretable, híbrida y opaca) "
        "y las agrupa por lo que miden —forma, engaño y tono—, declarando las "
        "discrepancias en vez de promediarlas."
    ),
    # La del commit que se congela y se publica como `v1.0.0`. Se quedó en
    # «0.3.0-dev» desde #88 (4 ago) hasta la revisión de antes de congelar: la
    # release sólo se publica si lo servido es idéntico al commit congelado,
    # así que cambiarla después ya no habría sido posible.
    version="1.0.0",
    lifespan=lifespan,
    # El 429 del límite de velocidad (#169) se declara UNA vez, aquí, porque el
    # límite es de la aplicación entera: no hay ruta exenta. FastAPI mezcla
    # estas respuestas en todas las operaciones —comprobado— y se suman a las
    # que declare cada una, así que el 404 del historial sigue en su sitio.
    # Repetirlo ruta por ruta era la otra opción, y envejece mal: la primera
    # ruta nueva que alguien añada se lo dejaría, y el contrato mentiría por
    # omisión justo donde se genera el cliente.
    responses=RESPUESTA_429,
)

# El limitador de velocidad (R12.4, #169) se registra ANTES que el de CORS, y
# el orden no es cosmético: en Starlette el último middleware añadido es el de
# FUERA, así que poniendo CORS después queda envolviendo a éste y un 429 sale
# con sus cabeceras. Al revés, el navegador recibiría una respuesta sin
# `Access-Control-Allow-Origin`, la daría por bloqueada y la pantalla diría «no
# se pudo contactar con la API» en vez del límite — el diagnóstico equivocado.
# Hoy todo se sirve del mismo origen a través de Caddy y no se notaría; deja de
# no notarse justo el día que eso cambie.
app.middleware("http")(limitar_peticiones)

# `allow_credentials` concede permiso para que viajen cookies, autenticación
# HTTP y certificados de cliente en peticiones de otro origen (por defecto el
# navegador NO los manda). Queda en False porque aquí no hay ninguna de esas
# cosas: sería conceder un permiso que nadie usa.
#
# Ojo con el malentendido habitual: NO hace falta para tokens `Authorization:
# Bearer`, que son una cabecera corriente cubierta por `allow_headers`. Así que
# probablemente no haya que activarlo ni cuando llegue la autenticación.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
    # `Retry-After` hay que EXPONERLO aparte: `allow_headers` habla de las que
    # el navegador puede mandar, y una cabecera de RESPUESTA no la ve el
    # JavaScript si no se declara aquí. Sin esto, la pantalla sabría que la
    # rechazaron pero no cuánto tiene que esperar.
    expose_headers=["Retry-After"],
)


@app.post("/analyze", response_model=AnalyzeResult, tags=["análisis"])
async def post_analyze(request: AnalyzeRequest) -> AnalyzeResult:
    """Analiza un titular contrastando todas las señales disponibles.

    Devuelve **200 aunque alguna señal falle**: cada una lleva su propio
    `status`, y perder tres análisis correctos porque el cuarto dio timeout
    sería un error. Si el cuerpo de la noticia no se
    envía, la señal de incoherencia queda en `not_applicable` y la dimensión de
    engaño no se puede evaluar.

    Cada análisis queda registrado en el historial. Si esa escritura
    falla, la respuesta se devuelve igual: perder un análisis correcto porque el
    disco esté lleno sería peor que no guardarlo.

    Por eso el análisis viene **envuelto** en `AnalyzeResult`, con el `id` de la
    entrada al lado (#133). El id se calculaba desde #102 y se descartaba una
    línea antes de salir del proceso, así que no había forma de pedir después un
    análisis concreto: `GET /history/{id}` es la otra mitad de ese hueco.

    El `id` puede ser `null` —el registro falla y el análisis sigue siendo
    válido—, así que quien lo consuma tiene que funcionar sin él.
    """
    respuesta = await analyze(request)

    entry_id = await history.record(
        kind=HistoryKind.ANALYSIS,
        origin=Origin.API,
        status="ok" if respuesta.has_any_result else "error",
        payload=respuesta.model_dump(mode="json"),
        headline=respuesta.headline,
        verdict=respuesta.verdict.value,
    )
    return AnalyzeResult(id=entry_id, analysis=respuesta)


@app.get("/tools", response_model=CatalogResponse, tags=["catálogo"])
async def get_tools() -> CatalogResponse:
    """Catálogo de herramientas disponibles, descubierto en el momento.

    No es un menú de lanzamiento: responde **qué compone el sistema y con qué
    límites**. Cada herramienta trae su categoría, de qué integración procede y
    —si es una señal de análisis— su ficha de modelo, con el tipo, la dimensión
    que mide y sus límites conocidos.

    Devuelve **200 aunque un servidor MCP no responda**: sale en `servers` con
    estado `unreachable` y `degraded` queda a `true`, pero las herramientas de
    los demás se sirven igual.
    """
    return await fetch_catalog()


@app.post(
    "/tools/{name}/execute",
    response_model=ExecuteResponse,
    tags=["catálogo"],
    # Los tres finales que NO son 200 se declaran, por el mismo motivo que el
    # 404 del historial: sin esto el contrato publica 200 y 422 y nada más, y
    # quien escribe el cliente los saca de leer este fichero. Aquí duele más que
    # allí porque son tres y significan cosas distintas — y el 504 sobre todo,
    # que no dice que la herramienta fallara sino que se agotó la espera: puede
    # haber terminado bien (medido en #113, acabó a los 151 s con la API ya
    # desistida). La pantalla de Sistema los distingue desde #128.
    responses={
        404: {"description": "No hay ninguna herramienta con ese nombre."},
        503: {
            "description": (
                "El servidor MCP no responde, y la herramienta puede estar en él."
            )
        },
        504: {
            "description": "Se agotó la espera; la herramienta puede haber terminado."
        },
    },
)
async def post_execute(name: str, request: ExecuteRequest) -> ExecuteResponse:
    """Ejecuta una herramienta concreta con los argumentos indicados.

    Para cuando no se quieren las cuatro señales —sólo el sentimiento, por
    ejemplo— o para traer una noticia con la que luego analizar.

    Los argumentos se validan contra el `input_schema` que publica `/tools`
    **antes** de invocar, así que un campo mal escrito devuelve un 422 diciendo
    cuál, en vez de llegar como un fallo de ejecución indistinguible de un
    análisis que salió mal.

    Devuelve **404** si la herramienta no existe, **422** si los argumentos no
    encajan, y **200 con `status` en `error`** si la herramienta se ejecutó y
    falló: eso último no es un error HTTP, porque la petición era correcta.

    Y **504** si el servidor MCP tarda más de `mcp_execute_timeout`. Es una
    categoría aparte del `status: error` a propósito: al agotarse la espera la
    herramienta **puede haber terminado bien** —medido en #113, acabó con éxito a
    los 151 s mientras la API ya había desistido—, así que decir que el análisis
    falló sería falso. Lo que falló es la espera.

    Y **503** si un servidor MCP no responde y la herramienta no estaba en los
    que sí (R1.8, #292). Hasta #292 era un 500 en texto plano: el error de
    conexión llegaba dentro de un `ExceptionGroup` y nadie lo capturaba.
    """
    try:
        respuesta = await execute_tool(name, request.arguments)
    except ToolNotFound:
        raise HTTPException(
            status_code=404, detail=f"No hay ninguna herramienta llamada '{name}'."
        ) from None
    except ServerUnavailable:
        raise HTTPException(
            status_code=503,
            detail=(
                f"El servidor de herramientas no responde: no se pudo ejecutar "
                f"'{name}'. Vuelve a intentarlo en un momento."
            ),
        ) from None
    except InvalidArguments as exc:
        # Con la forma de FastAPI, que es la que publica el contrato
        # (`HTTPValidationError`) y la única que lee `detalleDeValidacion`.
        # Hasta la revisión de antes de congelar salía como cadena, y Sistema
        # enseñaba la frase genérica sin decir qué argumento no encajaba.
        raise HTTPException(
            status_code=422,
            detail=[
                {"loc": ["body", "arguments"], "msg": str(exc), "type": "value_error"}
            ],
        ) from None
    except ToolTimeout:
        raise HTTPException(
            status_code=504,
            detail=(
                f"'{name}' no respondió en {settings.mcp_execute_timeout:.0f} s. "
                "Puede que siga ejecutándose; vuelve a consultarlo en un momento."
            ),
        ) from None

    # Sólo se registra lo que llegó a ejecutarse. Una petición rechazada por 404
    # o 422 no es una ejecución: ensuciaría el historial con intentos fallidos
    # del formulario en vez de con análisis hechos.
    #
    # Las señales de análisis reciben el titular como argumento, así que se saca
    # de ahí: la entrada se ve en la lista con su titular en vez de con un hueco.
    # Las herramientas que no lo llevan (health_check, get_nyt_news) quedan a None.
    titular = request.arguments.get("headline")
    await history.record(
        kind=HistoryKind.TOOL,
        origin=Origin.API,
        status=respuesta.status.value,
        payload=respuesta.model_dump(mode="json"),
        tool=name,
        headline=titular if isinstance(titular, str) else None,
    )
    return respuesta


@app.get("/history", response_model=HistoryPage, tags=["historial"])
async def get_history(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    kind: Annotated[
        HistoryKind | None,
        Query(description="`analysis` o `tool`. Las pestañas de la pantalla."),
    ] = None,
    tool: Annotated[
        str | None,
        Query(
            max_length=100,
            description=(
                "Nombre de la herramienta. Sólo casa con ejecuciones sueltas: un "
                "análisis invoca cinco señales y no tiene *una* herramienta."
            ),
        ),
    ] = None,
    verdict: Annotated[
        str | None,
        Query(
            max_length=50,
            description="Qué CONCLUYÓ el análisis: `deceptive`, `factual`, `ambiguous`…",
        ),
    ] = None,
    status: Annotated[
        str | None,
        Query(
            max_length=50,
            description="Si funcionó la MAQUINARIA: `ok` o `error`. Filtro operativo.",
        ),
    ] = None,
    since: Annotated[
        datetime | None,
        Query(
            description=(
                "Desde esta fecha, inclusive. Ojo: en una cadena de consulta `+` "
                "significa ESPACIO, así que un desfase escrito a pelo "
                "(`...T00:00:00+00:00`) llega roto y devuelve 422. Usa el sufijo "
                "`Z` o codifica el parámetro."
            )
        ),
    ] = None,
    until: Annotated[
        datetime | None, Query(description="Hasta esta fecha, inclusive.")
    ] = None,
) -> HistoryPage:
    """Análisis y ejecuciones anteriores, del más reciente al más antiguo.

    Una entrada por **análisis**, no por herramienta invocada: un `/analyze`
    ejecuta cinco señales y produce una sola línea, con su titular y su
    veredicto. La traza de invocaciones vive en los logs, que es donde sirve.

    Cada entrada trae la respuesta completa en `payload`, así que la interfaz
    puede volver a mostrar el resultado sin reejecutar — que además de tardar
    podría dar otro resultado, porque las señales remotas no son deterministas.

    `limit` y `offset` se validan en la firma en vez de recortarse a mano dentro:
    así los topes salen publicados en el esquema OpenAPI —del que se genera el
    cliente Angular— y pedir de más devuelve un **422** diciendo cuál es el
    máximo, en vez de servir otra cosa en silencio.

    El mínimo de 1 no es cosmético: en SQLite un **LIMIT negativo significa «sin
    límite»**, así que `?limit=-1` no daría error, traería la tabla ENTERA a
    memoria y la serializaría. Es el borde que hay que tapar, no el `?limit=9999`.

    Los filtros se acumulan con AND y el `total` se calcula **ya filtrado**, para
    que la interfaz no pinte «1-3 de 500» sobre una lista de tres.

    Hay dos parámetros donde el criterio hablaba de uno, y no es un descuido:
    `verdict` es **qué concluyó el análisis** y es el que le importa a quien mira
    sus análisis; `status` es **si funcionó la maquinaria** y es operativo. En la
    pantalla sólo el primero merece sitio destacado.

    La respuesta incluye `retention` para que la interfaz pueda explicar por qué
    faltan los análisis viejos y acotar el selector de fechas sin cablear los
    números.
    """
    filas, total = await history.query(
        limit,
        offset,
        kind=kind,
        tool=tool,
        verdict=verdict,
        status=status,
        since=since,
        until=until,
    )
    return HistoryPage(
        items=[HistoryEntry(**fila) for fila in filas],
        total=total,
        limit=limit,
        offset=offset,
        retention=RetentionPolicy(
            max_entries=settings.history_max_entries,
            max_days=settings.history_max_days,
        ),
    )


@app.get(
    "/history/{entry_id}",
    response_model=HistoryEntry,
    tags=["historial"],
    # El 404 se DECLARA, no sólo se lanza. Sin esto el contrato publica 200 y
    # 422 y nada más, así que el cliente generado no sabe que ese código existe
    # y quien escribe la pantalla lo descubre leyendo este fichero — que es
    # exactamente lo que #133 quitó de en medio para las respuestas.
    #
    # Y aquí no es un caso de borde: la RETENCIÓN poda entradas, así que un
    # enlace guardado a un análisis acaba dando 404 por funcionamiento normal.
    responses={404: {"description": "No hay ninguna entrada con ese id."}},
)
async def get_history_entry(entry_id: int) -> HistoryEntry:
    """Una entrada del historial por su id, con su respuesta completa.

    Es la puerta de lectura que le faltaba al historial: lo guardado desde #102
    no es un resumen sino la respuesta entera, pero sólo se podía pedir una
    página con filtros. Con esto, un análisis concreto se puede **recuperar sin
    reejecutar** — que además de costar ~20 s podría dar otro resultado, porque
    las señales remotas no son deterministas.

    Habilita volver a un resultado desde el historial (#129) y una futura ruta
    `/analisis/:id` en la SPA, que #127 dejó preparada: su bloque de resultados
    recibe el análisis como entrada, así que esa pantalla sólo tendría que
    resolverlo desde aquí y alimentar al mismo componente.

    **404 si no existe**, y la traducción se hace aquí y no en `history.py`: para
    el almacén «no está» es una respuesta legítima y devuelve `None`, porque es
    el único que puede servir también a la fachada MCP, donde no hay códigos de
    estado. Un id no entero da **422** antes de llegar a la base, por la firma.
    """
    fila = await history.get(entry_id)
    if fila is None:
        raise HTTPException(
            status_code=404, detail=f"No hay ninguna entrada con id {entry_id}."
        )
    return HistoryEntry(**fila)


@app.get("/health", tags=["operación"])
async def get_health() -> Salud:
    """Estado de las integraciones externas.

    Sondea cada API con una petición ligera y agrega: `ok` si todas responden,
    `degraded` si alguna falla, `down` si ninguna. Es el mismo sondeo que expone
    la tool MCP `health_check`.
    """
    return await check_health()


@app.post(
    "/chat",
    status_code=202,
    response_model=ChatAccepted,
    tags=["asistente"],
    responses={
        503: {
            "description": (
                "No hay asistente ahora —sin configurar, apagado o sin el "
                "modelo—, o está atendiendo otras conversaciones y no caben más "
                "en espera. `detail` dice cuál, con una frase que se puede "
                "enseñar tal cual."
            )
        }
    },
)
async def post_chat(request: ChatRequest) -> ChatAccepted:
    """Pregunta al asistente. Responde **al instante** con un id, y la
    conversación sigue en segundo plano: se escucha con `GET /chat/{id}/events`,
    o se sondea con `GET /chat/{id}`.

    No es una petición bloqueante (decidido en H1, §12 de
    `docs/arquitectura.md`): un bucle con el 27B tarda 13–36 s, más ~36 s si
    Ollama arranca en frío.

    **Antes de aceptar, pregunta si hay asistente**, y si no, responde 503 con
    el motivo en vez de aceptar una conversación que va a fallar. Cuesta poco:
    que no haya nadie escuchando se sabe en 0,2 ms (#181).

    **Una conversación a la vez**, porque la GPU es una: las siguientes esperan
    su turno en `queued`, y con la cola llena también es 503. No se guarda en
    el historial, que es de `/analyze` (decidido al definir H5).
    """
    config = chat.configuracion()
    estado = await disponibilidad()
    if config is None or estado.status != "available":
        raise HTTPException(status_code=503, detail=estado.detail)

    try:
        trabajo = chat.obtener_trabajos().lanzar(
            request.message, request.history, config
        )
    except chat.ColaLlena:
        raise HTTPException(
            status_code=503,
            detail=(
                "El asistente está atendiendo otras conversaciones y no caben más "
                "en espera. Vuelve a intentarlo en un momento."
            ),
        ) from None
    return ChatAccepted(id=trabajo.id)


# Declarado por lo mismo que el del historial: aquí el 404 es funcionamiento
# NORMAL, porque las conversaciones terminadas caducan.
CONVERSACION_404: dict[int | str, dict[str, str]] = {
    404: {"description": "No hay ninguna conversación con ese id, o caducó."}
}


def _conversacion(job_id: str) -> chat.Trabajo:
    """La conversación de la ruta, o 404. Es una dependencia para que la ruta
    de eventos responda 404 ANTES de abrir el stream, no a mitad."""
    trabajo = chat.obtener_trabajos().leer(job_id)
    if trabajo is None:
        raise HTTPException(
            status_code=404,
            detail="No hay ninguna conversación con ese id; puede que haya caducado.",
        )
    return trabajo


@app.get(
    "/chat/{job_id}",
    response_model=ChatJob,
    tags=["asistente"],
    responses=CONVERSACION_404,
)
async def get_chat(trabajo: Annotated[chat.Trabajo, Depends(_conversacion)]) -> ChatJob:
    """Una conversación tal como está ahora: su estado, la traza hasta este
    momento y, al terminar, cómo acabó.

    La traza crece entre sondeo y sondeo, así que cada herramienta que acaba se
    puede enseñar antes de que el modelo escriba nada. Las tarjetas se pintan
    con el `data` de cada paso de herramienta, nunca con la respuesta del
    modelo (R13.4).

    Una conversación terminada se guarda un rato y después **caduca** (404):
    vive en memoria, no en el historial.
    """
    return chat.como_respuesta(trabajo)


@app.get(
    "/chat/{job_id}/events",
    response_class=EventSourceResponse,
    tags=["asistente"],
    responses=CONVERSACION_404,
)
async def get_chat_events(
    trabajo: Annotated[chat.Trabajo, Depends(_conversacion)],
) -> AsyncIterator[ServerSentEvent]:
    """La misma conversación, **en vivo**: se manda según cambia, sin sondear.

    Dos eventos. `job` trae el `ChatJob` entero, igual que `GET /chat/{id}`: al
    conectar, al cambiar de estado, con cada paso nuevo y al terminar; tras el
    `job` con `done`, el stream se cierra. `live` trae sólo el `LiveRound` de la
    vuelta que el modelo está escribiendo, como mucho uno cada 100 ms. Cada 15 s
    sin novedades llega un comentario `: ping`, para que nada corte la conexión
    durante un razonamiento largo.

    Con respuestas grabadas no hay `live`: la respuesta llega de golpe, con el
    último `job`. Quien no pueda escuchar puede sondear `GET /chat/{id}`: los
    datos son los mismos.
    """
    async for evento in chat.eventos(trabajo):
        yield evento


@app.get("/agent", response_model=AgentInfo, tags=["asistente"])
async def get_agent() -> AgentInfo:
    """Si el asistente se puede usar ahora, qué modelo es y qué instrucciones
    recibe.

    - `availability`: uno de los cuatro estados, con una frase que explica por
      qué no, si no se puede (R6.14: la interfaz no debe ofrecer controles que
      no puedan funcionar). Se pregunta en el momento, sin caché: un servidor
      apagado se detecta en 0,2 ms (#181).
    - `model_card`: la ficha del modelo, con sus límites medidos (R13.7). Si se
      configuró otro modelo, se publica ése y sin las medidas, que eran de otro.
      Con respuestas grabadas, la de la grabación.
    - `recording`: si las respuestas son grabadas (#265), de qué modelo, de qué
      día y sobre qué commit; `null` si no. La interfaz lo avisa siempre.
    - `prompt`: el prompt de sistema en uso, entero (R13.5).
    - `max_history_chars`: el tope del historial de `POST /chat`, para que la
      interfaz recorte antes de enviar en vez de recibir un 422 (#191).
    """
    return AgentInfo(
        availability=await disponibilidad(),
        model_card=ficha_efectiva(),
        recording=grabacion(),
        prompt=AgentPrompt(
            name=settings.llm_prompt, text=prompts.cargar(settings.llm_prompt)
        ),
        max_history_chars=settings.chat_max_history_chars,
    )
