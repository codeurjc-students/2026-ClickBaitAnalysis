"""Las conversaciones con el asistente, como trabajos en memoria (#189).

`POST /chat` crea un trabajo y devuelve su id al instante; el agente trabaja en
segundo plano y la traza crece paso a paso; `GET /chat/{id}` la lee, y
`GET /chat/{id}/events` la va mandando según cambia (`events`). Es de `api/` y
no de `agent/` porque sin HTTP no existiría: el agente sólo AVISA de cada paso
(`on_step`) y de cada trozo que escribe el modelo (`on_text`), y no sabe quién
escucha (decidido al definir H5).

Lo que no se deduce leyéndolo:

- **Una conversación en ejecución; las demás, en una cola visible.** La GPU es
  una. Si la cola la hiciera Ollama, la espera sería invisible para quien
  sondea y se comería el `llm_timeout` de cada llamada, que cuenta desde que se
  envía: una conversación detrás de otra podría caducar sin haber empezado. Con
  la cola llena se rechaza en vez de aceptar sin límite.
- **En memoria, porque el backend va con un solo worker** desde #125. Con dos,
  el sondeo caería a veces en el proceso que no tiene el trabajo.
- **Se guarda la referencia a cada tarea**: el bucle de eventos sólo guarda una
  débil, y una tarea sin referencias puede desaparecer a mitad.
- **Sólo caducan y se descartan los terminados.** Olvidar uno en marcha dejaría
  a quien sondea con un 404 de algo que sigue ocupando la GPU.
- **El id no se puede adivinar**: la aplicación no tiene autenticación, y quien
  tiene el id lee la conversación. Uno secuencial dejaría leer las de otros.
- **Un fallo imprevisto se registra entero ANTES de publicar la frase** (#89).
- **Cada cambio se avisa con un `asyncio.Event` que se dispara y se cambia por
  otro nuevo**, en vez de limpiarlo: así pueden escuchar varios a la vez, y
  ninguno pierde un cambio que llegó mientras enviaba el anterior.
"""

import asyncio
import secrets
import time
import traceback
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog
from fastapi.sse import ServerSentEvent

from backend.agent import prompts
from backend.agent.agent import AgentConfig, respond
from backend.agent.trace import AgentResult, ModelStep, Step, Turn
from backend.analysis.orchestrator import signal_from
from backend.api.schemas import (
    ChatJob,
    ChatOutcome,
    ChatStatus,
    LiveRound,
    PublishedToolStep,
)
from backend.config.settings import settings
from backend.core.errors import public_message
from backend.integrations.llm.factory import get_llm_backend

log = structlog.get_logger()

# Como mucho un evento `live` cada tanto: cada token es un aviso, y la pantalla
# no necesita repintar cincuenta veces por segundo.
LIVE_INTERVAL_S = 0.1


class QueueFull(Exception):
    """No cabe otra conversación: una en marcha y la cola llena."""


@dataclass
class Job:
    """Una conversación en curso o terminada. La consulta no se publica."""

    id: str
    query: str
    created: datetime
    status: ChatStatus = ChatStatus.QUEUED
    steps: list[Step] = field(default_factory=list)
    result: AgentResult | None = None
    finished_at: float | None = None  # del reloj del almacén, para caducar
    live: LiveRound | None = None  # se sustituye entero: ver `events`
    change: asyncio.Event = field(default_factory=asyncio.Event)

    def warn(self) -> None:
        """Despierta a quien espera el próximo cambio."""
        self.change.set()
        self.change = asyncio.Event()

    def record_step(self, step: Step) -> None:
        """Un paso más de la traza. Si es la vuelta en vivo, ya está cerrada."""
        self.steps.append(step)
        self.live = None
        self.warn()

    def record_chunk(self, round_number: int, text: str, reasoning: str) -> None:
        """Un trozo de la vuelta en curso. Ollama manda el razonamiento de
        token en token, así que cada trozo suyo cuenta uno."""
        before = self.live
        if before is None or before.round != round_number:
            before = LiveRound(round=round_number, text="", thinking_tokens=0)
        self.live = LiveRound(
            round=round_number,
            text=before.text + text,
            thinking_tokens=before.thinking_tokens + (1 if reasoning else 0),
        )
        self.warn()


class Jobs:
    """Las conversaciones del proceso, con su cola, su caducidad y su tope.

    El reloj se INYECTA, como en el limitador de #169, para que las pruebas
    adelanten el tiempo en vez de dormir quince minutos.
    """

    def __init__(
        self,
        *,
        queue_size: int,
        expiry_s: float,
        maximum: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._queue_size = queue_size
        self._expiry_s = expiry_s
        self._maximum = maximum
        self._clock = clock
        self._jobs: dict[str, Job] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._turn = asyncio.Semaphore(1)

    def launch(self, query: str, history: Sequence[Turn], config: AgentConfig) -> Job:
        """Crea el trabajo y lo pone en marcha, o en cola. Lanza `QueueFull`."""
        self._forget_expired()
        pending = sum(job.status != ChatStatus.DONE for job in self._jobs.values())
        if pending >= 1 + self._queue_size:
            raise QueueFull

        job = Job(id=secrets.token_urlsafe(16), query=query, created=datetime.now(UTC))
        self._jobs[job.id] = job
        self._trim()

        task = asyncio.create_task(self._execute(job, history, config))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        log.info("chat.aceptada", trabajo=job.id, en_espera=pending)
        return job

    def read(self, job_id: str) -> Job | None:
        """El trabajo con ese id, o `None` si no existe o ya caducó."""
        self._forget_expired()
        return self._jobs.get(job_id)

    async def _execute(
        self, job: Job, history: Sequence[Turn], config: AgentConfig
    ) -> None:
        async with self._turn:
            job.status = ChatStatus.RUNNING
            job.warn()
            start = time.perf_counter()
            result: AgentResult
            try:
                result = await respond(
                    job.query,
                    history,
                    config,
                    on_step=job.record_step,
                    on_text=job.record_chunk,
                )
            except Exception as exception:
                log.error(
                    "chat.imprevisto",
                    trabajo=job.id,
                    tipo=type(exception).__name__,
                    detalle=str(exception),
                    traza="".join(traceback.format_exception(exception)),
                )
                result = {
                    "status": "failed",
                    "answer": "",
                    "detail": f"El asistente {public_message(exception)}.",
                    "steps": job.steps,
                    "rounds": sum(step["kind"] == "model" for step in job.steps),
                    "total_s": time.perf_counter() - start,
                }
            job.live = None  # una vuelta que falló a medias no se publica
            job.result = result
            job.status = ChatStatus.DONE
            job.finished_at = self._clock()
            job.warn()

    def _forget_expired(self) -> None:
        now = self._clock()
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.finished_at is not None and now - job.finished_at >= self._expiry_s
        ]
        for job_id in expired:
            del self._jobs[job_id]

    def _trim(self) -> None:
        """Por encima del tope, olvida los terminados más antiguos."""
        finished = [
            job_id
            for job_id, job in self._jobs.items()
            if job.status == ChatStatus.DONE
        ]
        leftover = len(self._jobs) - self._maximum
        for job_id in finished[: max(0, leftover)]:
            del self._jobs[job_id]


def configuration() -> AgentConfig | None:
    """La configuración del agente que dicen los ajustes AHORA, o `None` si no
    hay agente. La monta la API: el agente no lee `settings` (#119)."""
    backend = get_llm_backend()
    if backend is None:
        return None
    return AgentConfig(
        backend=backend,
        servers=settings.mcp_servers,
        prompt=prompts.load(settings.llm_prompt),
        discovery_timeout=settings.mcp_timeout,
        execute_timeout=settings.mcp_execute_timeout,
    )


def _publish(step: Step) -> ModelStep | PublishedToolStep:
    """Un paso de la traza, con la tarjeta de su señal si la tiene (#191).

    Se calcula en cada lectura y no al anotar el paso: así el agente no sabe
    nada de tarjetas, y la ficha es la efectiva del momento, como en el
    análisis.
    """
    if step["kind"] == "model":
        return step
    signal = signal_from(step["name"], step["data"]) if step["status"] == "ok" else None
    return {**step, "signal": signal}


def as_response(job: Job) -> ChatJob:
    """Traduce un trabajo al contrato de `GET /chat/{id}`."""
    result = job.result
    return ChatJob(
        id=job.id,
        status=job.status,
        created_at=job.created,
        steps=[_publish(step) for step in job.steps],
        result=None
        if result is None
        else ChatOutcome(
            status=result["status"],
            answer=result["answer"],
            detail=result["detail"],
            rounds=result["rounds"],
            total_s=result["total_s"],
        ),
        live=job.live,
    )


async def events(job: Job) -> AsyncIterator[ServerSentEvent]:
    """La conversación según cambia, para `GET /chat/{id}/events`.

    Un `job` con el `ChatJob` entero al conectar, con cada cambio de estado o
    paso nuevo, y al terminar; tras el último, se acaba. Entre medias, `live`
    con sólo la vuelta en curso: el `ChatJob` lleva el `data` entero de cada
    herramienta, y mandarlo con cada token sería repetirlo cientos de veces.

    `live` se sustituye entero en cada trozo, así que basta comparar por
    identidad para saber si hay algo nuevo que mandar.
    """
    sent: tuple[ChatStatus, int] | None = None
    live: LiveRound | None = None
    while True:
        # Antes de mirar: lo que cambie mientras se envía, despierta la espera.
        change = job.change
        state = (job.status, len(job.steps))
        if state != sent:
            sent, live = state, job.live
            yield ServerSentEvent(event="job", data=as_response(job))
            if job.status == ChatStatus.DONE:
                return
        elif job.live is not None and job.live is not live:
            live = job.live
            yield ServerSentEvent(event="live", data=live)
            await asyncio.sleep(LIVE_INTERVAL_S)
        await change.wait()


_jobs: Jobs | None = None


def get_jobs() -> Jobs:
    """El almacén del proceso, construido en el primer uso con los ajustes de
    entonces, por lo mismo que el limitador: al importar sería una constante."""
    global _jobs
    if _jobs is None:
        _jobs = Jobs(
            queue_size=settings.chat_queue_size,
            expiry_s=settings.chat_job_ttl_s,
            maximum=settings.chat_max_jobs,
        )
    return _jobs


def reset_jobs() -> None:
    """Olvida todas las conversaciones. La usan las pruebas: es estado de módulo."""
    global _jobs
    _jobs = None
