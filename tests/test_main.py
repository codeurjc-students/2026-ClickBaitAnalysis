"""Tests del arranque del servidor MCP (R1.6).

`mcp.run()` bloquea el proceso, así que en todos estos tests se sustituye por un
doble que sólo anota con qué se le llamó.
"""

import asyncio
import threading
import types

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from backend import main as main_mod
from backend.config.settings import Settings, settings

_KEYS = {"guardian_api_key": "x", "nyt_api_key": "x", "hf_token": "x"}

# El Host DEBE llevar puerto: la protección anti DNS-rebinding de FastMCP acepta
# `127.0.0.1:*`, y ASGITransport enviaría `Host: 127.0.0.1` pelado, que no casa
# y se rechaza con 421. Se deja la protección activa en vez de desactivarla.
_BASE = "http://127.0.0.1:8765"


@pytest.fixture
def run_spy(monkeypatch):
    """Sustituye `mcp.run` y devuelve un dict con los argumentos recibidos."""
    received = {}
    monkeypatch.setattr(
        main_mod.mcp, "run", lambda transport: received.update(transport=transport)
    )
    monkeypatch.setattr(main_mod.mcp.settings, "host", "sin-tocar")
    monkeypatch.setattr(main_mod.mcp.settings, "port", 0)
    # `configure_network` puede quitarle la protección al singleton: se restaura
    # para que no llegue cambiada a otros tests.
    monkeypatch.setattr(
        main_mod.mcp.settings,
        "transport_security",
        main_mod.mcp.settings.transport_security,
    )
    # Desde #267 `main()` precalienta si el ajuste lo pide, y el ajuste sale del
    # `.env` de quien ejecute la suite: apagado aquí, ningún test de arranque
    # carga un modelo de verdad. Los que lo prueban lo encienden a propósito.
    monkeypatch.setattr(settings, "preheat_models", False)
    return received


def test_the_default_transport_is_stdio():
    assert Settings.model_fields["mcp_transport"].default == "stdio"


def test_main_starts_with_the_configured_transport(monkeypatch, run_spy):
    monkeypatch.setattr(settings, "mcp_transport", "streamable-http")

    main_mod.main()

    assert run_spy["transport"] == "streamable-http"


def test_main_propagates_host_and_port_to_the_server(monkeypatch, run_spy):
    monkeypatch.setattr(settings, "mcp_host", "0.0.0.0")
    monkeypatch.setattr(settings, "mcp_port", 9999)

    main_mod.main()

    assert main_mod.mcp.settings.host == "0.0.0.0"
    assert main_mod.mcp.settings.port == 9999


# ----- El precalentado (#267) -----


@pytest.fixture
def order(monkeypatch, run_spy):
    """Sustituye `preheat` y `mcp.run` por dobles que anotan en qué orden
    ocurre cada cosa. Ninguno carga nada.

    El precalentado falso no termina hasta que el servidor empieza a servir:
    si `main` lo esperara antes de servir, se quedaría esperando. El tope de
    2 s evita que la prueba se cuelgue y deja el fallo a la vista.
    """
    calls = []
    serving = threading.Event()
    finished = threading.Event()

    async def fake_preheat():
        await asyncio.to_thread(serving.wait, 2)
        calls.append("termina de precalentar")
        finished.set()
        return {"detect_clickbait_incoherence": 1.23}

    def fake_run(transport):
        calls.append("sirve")
        serving.set()

    # `raising=False`: contra el código de antes de #267, `main` no tenía
    # `preheat`, y la prueba tiene que fallar por lo que comprueba, no
    # por no poder sustituirlo.
    monkeypatch.setattr(main_mod, "preheat", fake_preheat, raising=False)
    monkeypatch.setattr(main_mod.mcp, "run", fake_run)
    return types.SimpleNamespace(calls=calls, finished=finished)


def test_without_the_setting_the_mcp_server_does_not_preheat(order):
    """El apagado es lo que mantiene rápidos la suite y el desarrollo: cargar
    los modelos cuesta de 24 a 52 s (#126)."""
    main_mod.main()

    assert order.calls == ["sirve"]


def test_with_the_setting_the_mcp_server_serves_without_waiting_for_preheating(
    monkeypatch, order
):
    """El fallo de #267: desde Claude Desktop, el primer análisis cargaba los
    modelos dentro de la llamada y agotaba el tiempo de espera del cliente.

    Y precalentar ANTES de servir, que fue lo primero que se probó, alargaba el
    saludo hasta 85 s: el chat de Desktop espera 120 s, pero sus sesiones de
    Code y Cowork lo dan por caído a los 60 (medido con
    `spikes/claude_desktop_registro.py`). Así que se sirve en cuanto se puede,
    y los modelos se cargan a la vez, en otro hilo.
    """
    monkeypatch.setattr(settings, "preheat_models", True)

    main_mod.main()

    assert order.finished.wait(2)
    assert order.calls == ["sirve", "termina de precalentar"]


# ----- La protección contra DNS rebinding (#164) -----

_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "prueba", "version": "0"},
    },
}
_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


async def _start_session_as(server, address: str) -> int:
    """Manda un `initialize` en memoria, con la cabecera `Host` de `address`.

    Es la misma petición que se midió en la VM. La app se construye DESPUÉS de
    configurar la red: FastMCP lee la protección al construirla.
    """
    app = server.streamable_http_app()
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=address) as http_client,
    ):
        response = await http_client.post("/mcp", json=_INIT, headers=_MCP_HEADERS)
    return response.status_code


@pytest.mark.asyncio
async def test_listening_on_the_network_it_accepts_the_service_name(mcp_server):
    """El fallo de #164. Dentro de compose la API llama al MCP como
    `http://mcp:8765`, y con la protección que FastMCP activa al construirse la
    respuesta era `421 Invalid Host header`: cambiar el host a `0.0.0.0` después
    no la recalculaba."""
    main_mod.configure_network(mcp_server, "0.0.0.0", 8765)

    assert await _start_session_as(mcp_server, "http://mcp:8765") == 200


@pytest.mark.asyncio
async def test_listening_locally_the_protection_stays(mcp_server):
    """La otra mitad: en desarrollo el servidor escucha en local y la protección
    sigue activa. Si la librería cambiara su regla, esto avisa."""
    main_mod.configure_network(mcp_server, "127.0.0.1", 8765)

    assert await _start_session_as(mcp_server, "http://mcp:8765") == 421


def test_an_unknown_transport_is_rejected_at_startup():
    # La validación ocurre al construir Settings, no al llamar a mcp.run(): así
    # una configuración mal escrita falla en el arranque y no a mitad de uso.
    with pytest.raises(ValidationError):
        Settings(mcp_transport="websocket", **_KEYS)


@pytest.mark.parametrize("transport", ["stdio", "streamable-http"])
# Prueba con uno, luego con otro
def test_both_transports_are_valid(transport):
    assert Settings(mcp_transport=transport, **_KEYS).mcp_transport == transport


@pytest.mark.asyncio
async def test_the_server_really_serves_over_http(mcp_server):
    """El servidor responde el protocolo MCP completo por HTTP.

    Los tests de arriba espían `mcp.run`, así que comprueban el CABLEADO pero no
    que el servidor sirva. Éste sí: habla el protocolo real —handshake,
    `list_tools`, `call_tool`— contra la app ASGI **en el mismo proceso**.

    Sin puerto ni subproceso: al cliente MCP se le pasa un `httpx.AsyncClient`
    montado sobre `ASGITransport`, así que las peticiones entran directas en la
    app sin tocar la red.
    """
    # Servidor recién construido, no el singleton de main: su gestor de
    # sesiones sólo puede arrancar una vez por instancia (ver conftest).
    app = mcp_server.streamable_http_app()
    transport = httpx.ASGITransport(app=app)

    # El gestor de sesiones de FastMCP arranca en el lifespan de la app, y
    # ASGITransport no lo ejecuta: hay que entrar a mano o toda petición falla.
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=_BASE) as http_client,
        streamable_http_client(f"{_BASE}/mcp", http_client=http_client) as (
            read,
            write,
            _,
        ),
        # Basicamente, gestión de tubería bidireccional, necesario con streamable porque MCP necesita stream continuo
    ):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            assert {t.name for t in tools.tools} >= {
                "detect_clickbait_lexical",
                "health_check",
            }
            lexical = next(
                t for t in tools.tools if t.name == "detect_clickbait_lexical"
            )
            assert lexical.description
            assert "headline" in lexical.inputSchema["properties"]

            # Y ejecutar de verdad, no sólo enumerar. Se elige una tool
            # local y determinista: no toca red ni carga modelos.
            result = await session.call_tool(
                "detect_clickbait_lexical",
                {"headline": "10 Things You Won't Believe"},
            )
            assert '"is_clickbait": true' in result.content[0].text
