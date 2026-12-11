"""Limitación de velocidad de las peticiones ENTRANTES (R12.4, #169).

**No confundir con el limitador de `core/base_api.py`.** Aquél acota las
llamadas que este sistema HACE a Guardian y a NYT, y su remedio es esperar:
nadie sale perjudicado, sólo se va más despacio. Esto acota lo que el sistema
RECIBE, y el remedio es rechazar — el que espera es el cliente.

**Por qué aquí y no en Caddy.** El módulo `caddy-ratelimit` obligaría a
construir la imagen de Caddy con `xcaddy` en vez de usar la oficial, y sobre
todo no se podría probar en el CI: el criterio de #169 pide una prueba que lo
fije. Aquí se prueba con el `TestClient` que ya existe, y el presupuesto puede
depender de la ruta, que es lo que hace falta — no cuesta lo mismo `/analyze`,
que ocupa la CPU durante segundos, que `GET /history`, que lee SQLite.

**Ventana deslizante, no cubo de fichas.** Guardando las marcas de tiempo de
las peticiones recientes, el `Retry-After` sale exacto —cuándo cae la más
vieja— y el límite se explica solo: «diez en cualquier minuto». Un cubo de
fichas gasta menos memoria, pero su respuesta a «¿cuánto espero?» es una
aproximación y su comportamiento en ráfaga cuesta más de contar.

**El estado vive en memoria del proceso**, que vale porque el backend está
atado a UN SOLO worker desde #125: cada proceso carga sus propios modelos. Con
varios workers los contadores divergirían y el límite efectivo sería el
declarado multiplicado por el número de procesos.
"""

import math
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import structlog
from fastapi import Request, Response
from fastapi.responses import JSONResponse

from backend.config.settings import settings

log = structlog.get_logger()

# Los tres grupos, por lo que cuesta atender una petición.
EXPENSIVE = "caras"
POLLING = "sondeo"
REST = "resto"

# El 429 para el contrato. Se DECLARA, no sólo se lanza: si no sale en el
# OpenAPI, el cliente Angular que se genera de él no sabe que ese código existe,
# y quien escribe la pantalla lo descubre leyendo este fichero.
#
# Se aplica UNA vez, en el constructor de `FastAPI`, y no ruta por ruta: el
# límite es de la aplicación entera y no hay ninguna exenta, así que declararlo
# seis veces sólo abría la puerta a que la séptima se olvidara.
RESPONSE_429: dict[int | str, dict[str, str]] = {
    429: {
        "description": (
            "Se superó el límite de peticiones. La cabecera `Retry-After` dice "
            "cuántos segundos esperar."
        )
    }
}


@dataclass(frozen=True)
class Budget:
    """Cuántas peticiones caben en cuánto tiempo."""

    requests: int
    window_s: float


class RateLimiter:
    """Lleva la cuenta por (cliente, grupo) y dice si cabe una petición más.

    El reloj se INYECTA para que las pruebas puedan adelantar el tiempo en vez
    de dormir: una suite que duerme un minuto para comprobar que la ventana se
    vacía deja de ejecutarse en cada cambio, que es como no tenerla.
    """

    def __init__(
        self,
        budgets: Mapping[str, Budget],
        clock: Callable[[], float] = time.monotonic,
        prune_from: int = 1000,
    ) -> None:
        self._budgets = dict(budgets)
        self._clock = clock
        self._prune_from = prune_from
        self._stamps: dict[tuple[str, str], deque[float]] = {}

    @property
    def tracked(self) -> int:
        """Cuántos pares (cliente, grupo) se están vigilando ahora mismo.

        Es lo que la poda tiene que mantener acotado, y lo único que se puede
        mirar desde fuera para comprobar que lo hace.
        """
        return len(self._stamps)

    def consume(self, client: str, group: str) -> float | None:
        """Anota la petición y devuelve `None`; o los segundos que faltan.

        Devolver `None` cuando pasa y un número cuando no, en vez de un par
        `(bool, float)`, deja el caso normal en una sola comprobación para quien
        llama — y el número sólo existe cuando significa algo.
        """
        budget = self._budgets[group]
        now = self._clock()
        stamps = self._stamps.setdefault((client, group), deque())

        expire_before = now - budget.window_s
        while stamps and stamps[0] <= expire_before:
            stamps.popleft()

        if len(stamps) >= budget.requests:
            return stamps[0] + budget.window_s - now

        stamps.append(now)
        self._prune(now)
        return None

    def _prune(self, now: float) -> None:
        """Olvida a los clientes que ya no tienen ninguna marca viva.

        Sin esto el diccionario crece con cada IP que pase por delante, y una
        aplicación expuesta a internet ve muchas. Sólo se recorre cuando hay
        bastantes claves, así que el coste queda amortizado.
        """
        if len(self._stamps) < self._prune_from:
            return

        forgettable = [
            key
            for key, stamps in self._stamps.items()
            if not stamps or stamps[-1] <= now - self._budgets[key[1]].window_s
        ]
        for key in forgettable:
            del self._stamps[key]


def current_budgets() -> dict[str, Budget]:
    """Los presupuestos que dice la configuración AHORA.

    Se leen al construir el limitador y no al importar el módulo, por lo mismo
    que la factoría de #119: una constante de módulo aquí sería un ajuste que no
    hace nada, y no falla — engaña.
    """
    window = settings.rate_limit_window_s
    return {
        EXPENSIVE: Budget(settings.rate_limit_analyze, window),
        POLLING: Budget(settings.rate_limit_health, window),
        REST: Budget(settings.rate_limit_default, window),
    }


_limiter: RateLimiter | None = None


def get_limiter() -> RateLimiter:
    """El limitador del proceso, construido en el primer uso."""
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(current_budgets())
    return _limiter


def reset_limiter() -> None:
    """Olvida los contadores y los presupuestos.

    La usan las pruebas: sin esto, lo que consume un test se lo encuentra el
    siguiente, y un presupuesto cambiado con `monkeypatch` no tendría efecto
    porque el limitador ya estaría construido con el anterior.
    """
    global _limiter
    _limiter = None


def without_mount_prefix(path: str, root: str) -> str:
    """La ruta como la declara la aplicación, sin el prefijo donde está montada.

    Hace falta porque **un middleware corre antes del enrutado**, y ahí la ruta
    todavía puede traer el prefijo de montaje. Caddy quita `/api` con
    `handle_path`, pero uvicorn arranca con `--root-path /api` y —medido en la
    máquina 1 con uvicorn 0.41.0— **lo devuelve al `scope`**: la aplicación
    recibe `path="/api/health"` con `root_path="/api"`. Starlette se lo quita
    después, al enrutar; aquí todavía no.

    Es la regla del enrutado de Starlette, escrita a mano para no depender de
    una función privada suya, y con un tornillo más apretado: el prefijo se
    quita sólo si termina donde acaba un segmento. Un `startswith` pelado
    convertiría `/apidocumentos` en `documentos` con la raíz en `/api`.
    """
    if root and (path == root or path.startswith(root + "/")):
        return path[len(root) :] or "/"
    return path


def group_of(method: str, path: str) -> str | None:
    """A qué presupuesto pertenece una petición; `None` si está exenta.

    **`OPTIONS` queda exento**, y no es un detalle menor: es la comprobación
    previa de CORS, la hace el navegador solo y no cuesta nada. Si gastara
    presupuesto, un 429 ahí no llegaría a la pantalla como un límite —el
    navegador lo traduce a un fallo de CORS— y la interfaz diría que no hay API
    al otro lado, que es justo el diagnóstico equivocado.

    La ruta se compara con la que declara la aplicación, así que quien llame
    tiene que haberle quitado antes el prefijo de montaje: ver
    `without_mount_prefix`.
    """
    if method == "OPTIONS":
        return None

    # `POST /chat` también es cara: cada conversación ocupa la GPU compartida
    # hasta un minuto (#189). Sondearla (`GET /chat/{id}`) sólo lee memoria.
    tool_execution = path.startswith("/tools/") and path.endswith("/execute")
    if method == "POST" and (path in ("/analyze", "/chat") or tool_execution):
        return EXPENSIVE

    if path == "/health":
        return POLLING

    return REST


async def limit_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Middleware: cuenta la petición y la rechaza con 429 si pasa del cupo.

    El cliente es `request.client.host`. Detrás de Caddy eso sería la IP del
    PROXY —y un límite por proxy castigaría a todos a la vez—, así que uvicorn
    arranca con `--forwarded-allow-ips` y Caddy sobrescribe `X-Forwarded-For`
    con la dirección real. Lo que sostiene que esa cabecera sea creíble es que
    la API no se publica: si algún día se publicara su puerto, falsificarla
    volvería a ser trivial. Lo vigila `tests/test_compose.py`.
    """
    if not settings.rate_limit_enabled:
        return await call_next(request)

    path = without_mount_prefix(request.url.path, request.scope.get("root_path", ""))
    group = group_of(request.method, path)
    if group is None:
        return await call_next(request)

    client = request.client.host if request.client else "desconocido"
    wait = get_limiter().consume(client, group)
    if wait is None:
        return await call_next(request)

    # Al alza y nunca menos de 1: un `Retry-After: 0` invita a reintentar de
    # inmediato, que es justo lo que se acaba de rechazar.
    seconds = max(1, math.ceil(wait))
    log.warning(
        "api.limite",
        cliente=client,
        grupo=group,
        metodo=request.method,
        ruta=path,
        espera_s=seconds,
    )
    return JSONResponse(
        status_code=429,
        content={
            "detail": f"Demasiadas peticiones. Vuelve a intentarlo en {seconds} s."
        },
        headers={"Retry-After": str(seconds)},
    )
