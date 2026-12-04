"""Tests del cliente del modelo de lenguaje (#187), con Ollama simulado.

Ninguno necesita un Ollama de verdad: `respx` sustituye el transporte. Lo que se
comprueba es lo que este código decide —qué envía, cómo lee y qué publica—, no
el modelo. Contra la A40 se comprueba aparte, con `spikes/llm_disponibilidad.sh`.
"""

import json
import socket
from datetime import date

import httpx
import pytest
import respx
from httpx import Response
from structlog.testing import capture_logs

from backend.config.settings import settings
from backend.integrations.llm import factory
from backend.integrations.llm.grabado import ReproductorGrabado
from backend.integrations.llm.model_card import FICHA
from backend.integrations.llm.ollama import OllamaClient

URL = "http://ollama.prueba:11434"


def _cliente(modelo: str = "qwen3.5:27b") -> OllamaClient:
    return OllamaClient(URL, modelo, num_ctx=8192, keep_alive="10m", timeout=30.0)


HERRAMIENTA = {
    "name": "detect_clickbait_lexical",
    "description": "Pistas léxicas del titular.",
    "parameters": {"type": "object", "properties": {"headline": {"type": "string"}}},
}


def _respuesta_ollama(done_reason: str = "stop", **mensaje) -> dict:
    return {
        "message": {"role": "assistant", "content": "", **mensaje},
        "done_reason": done_reason,
        "prompt_eval_count": 2641,
        "eval_count": 12,
        "load_duration": 8_600_000_000,
        "total_duration": 9_000_000_000,
    }


# ----- Lo que se envía -----


@pytest.mark.asyncio
async def test_el_chat_envia_num_ctx_explicito_y_la_conversacion_traducida():
    mensajes = [
        {"role": "system", "content": "Eres un asistente."},
        {"role": "user", "content": "¿Es clickbait 'You Won't Believe This'?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"name": "detect_clickbait_lexical", "arguments": {"headline": "x"}}
            ],
        },
        {"role": "tool", "tool_name": "detect_clickbait_lexical", "content": "{}"},
    ]
    with respx.mock:
        ruta = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_respuesta_ollama(content="Sí."))
        )
        await _cliente().chat(mensajes, [HERRAMIENTA])

    enviado = json.loads(ruta.calls.last.request.content)
    # `num_ctx` SIEMPRE explícito: el defecto de Ollama depende de la VRAM (#181).
    assert enviado["options"] == {"num_ctx": 8192}
    assert enviado["model"] == "qwen3.5:27b"
    assert enviado["stream"] is False
    assert enviado["think"] is False
    assert enviado["keep_alive"] == "10m"
    assert enviado["tools"] == [
        {
            "type": "function",
            "function": {
                "name": HERRAMIENTA["name"],
                "description": HERRAMIENTA["description"],
                "parameters": HERRAMIENTA["parameters"],
            },
        }
    ]
    asistente, herramienta = enviado["messages"][2], enviado["messages"][3]
    assert asistente["tool_calls"] == [
        {
            "function": {
                "name": "detect_clickbait_lexical",
                "arguments": {"headline": "x"},
            }
        }
    ]
    assert herramienta == {
        "role": "tool",
        "content": "{}",
        "tool_name": "detect_clickbait_lexical",
    }


@pytest.mark.asyncio
async def test_el_muestreo_se_envia_cuando_se_da():
    """#192. Sin darlo no se manda nada y decide el Modelfile (el test de
    arriba), que es como se midieron los guiones de antes. El cero también se
    manda: es un valor, no una ausencia."""
    cliente = OllamaClient(
        URL,
        "qwen3.5:27b",
        num_ctx=8192,
        keep_alive="10m",
        timeout=30.0,
        temperature=0.6,
        presence_penalty=0.0,
    )
    with respx.mock:
        ruta = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_respuesta_ollama(content="Hola."))
        )
        await cliente.chat([{"role": "user", "content": "hola"}], [])

    assert json.loads(ruta.calls.last.request.content)["options"] == {
        "num_ctx": 8192,
        "temperature": 0.6,
        "presence_penalty": 0.0,
    }


@pytest.mark.asyncio
async def test_el_tope_de_salida_se_envia_cuando_se_da():
    """#208. Sin darlo no se manda (el primer test), y el modelo escribe hasta
    terminar o hasta llenar la ventana."""
    cliente = OllamaClient(
        URL,
        "qwen3.5:27b",
        num_ctx=8192,
        keep_alive="10m",
        timeout=30.0,
        num_predict=1500,
    )
    with respx.mock:
        ruta = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_respuesta_ollama(content="Hola."))
        )
        await cliente.chat([{"role": "user", "content": "hola"}], [])

    assert json.loads(ruta.calls.last.request.content)["options"] == {
        "num_ctx": 8192,
        "num_predict": 1500,
    }


@pytest.mark.asyncio
async def test_sin_herramientas_no_se_envia_la_clave_tools():
    with respx.mock:
        ruta = respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_respuesta_ollama(content="Hola."))
        )
        await _cliente().chat([{"role": "user", "content": "hola"}], [])

    assert "tools" not in json.loads(ruta.calls.last.request.content)


# ----- Lo que se lee -----


@pytest.mark.asyncio
async def test_el_chat_lee_las_llamadas_y_las_medidas():
    llamada = {
        "function": {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
    }
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_respuesta_ollama(tool_calls=[llamada]))
        )
        resultado = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert resultado.success
    assert resultado.data == {
        "content": "",
        "tool_calls": [
            {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
        ],
        "metrics": {
            "prompt_tokens": 2641,
            "output_tokens": 12,
            "load_s": 8.6,
            "total_s": 9.0,
        },
        "cortada": False,
    }


@pytest.mark.asyncio
async def test_una_respuesta_parada_por_un_limite_se_marca_cortada():
    """#208. `length` es que el servidor la paró —el tope de salida o la ventana
    llena—, y no que el modelo terminara. Lo decide el agente, no el cliente."""
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            side_effect=[
                Response(200, json=_respuesta_ollama("length", content="Es clickb")),
                Response(200, json=_respuesta_ollama("stop", content="Es clickbait.")),
            ]
        )
        cortada = await _cliente().chat([{"role": "user", "content": "?"}], [])
        entera = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert cortada.unwrap()["cortada"] is True
    assert cortada.unwrap()["content"] == "Es clickb"
    assert entera.unwrap()["cortada"] is False


@pytest.mark.asyncio
async def test_los_argumentos_en_texto_json_tambien_se_leen():
    llamada = {"function": {"name": "f", "arguments": '{"headline": "x"}'}}
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json=_respuesta_ollama(tool_calls=[llamada]))
        )
        resultado = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert resultado.unwrap()["tool_calls"] == [
        {"name": "f", "arguments": {"headline": "x"}}
    ]


@pytest.mark.asyncio
async def test_sin_recuento_de_tokens_no_se_inventa_un_cero():
    datos = _respuesta_ollama(content="ok")
    del datos["prompt_eval_count"]
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(return_value=Response(200, json=datos))
        resultado = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert resultado.unwrap()["metrics"]["prompt_tokens"] is None


# ----- Lo que se publica cuando falla -----


@pytest.mark.asyncio
async def test_un_error_http_no_publica_el_cuerpo_del_servidor():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(404, json={"error": "model 'qwen3.5:27b' not found"})
        )
        resultado = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert not resultado.success
    assert "404" in resultado.error
    assert "model 'qwen3.5:27b'" not in resultado.error


@pytest.mark.asyncio
async def test_un_timeout_se_describe_sin_el_texto_de_la_libreria():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            side_effect=httpx.ReadTimeout("lectura agotada")
        )
        resultado = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert not resultado.success
    assert "tardó demasiado" in resultado.error
    assert "lectura agotada" not in resultado.error


MARCA_DEL_SERVIDOR = "detalle-interno-del-servidor"


@pytest.mark.asyncio
async def test_una_respuesta_inesperada_se_registra_y_no_se_publica():
    """La regla de #185: un fallo que viaja como valor lo sanea quien lo crea."""
    with respx.mock, capture_logs() as registrado:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(200, json={"inesperado": MARCA_DEL_SERVIDOR})
        )
        resultado = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert not resultado.success
    assert MARCA_DEL_SERVIDOR not in resultado.error
    assert "qwen3.5:27b" in resultado.error
    fallo = next(
        linea for linea in registrado if linea["event"] == "llm.respuesta_inesperada"
    )
    assert MARCA_DEL_SERVIDOR in fallo["respuesta"]


# ----- En vivo: con `al_trozo`, `stream: True` -----


def _ndjson(*lineas: dict) -> bytes:
    return "".join(json.dumps(linea) + "\n" for linea in lineas).encode()


def _trozo(content: str = "", thinking: str = "", **mas) -> dict:
    mensaje = {"role": "assistant", "content": content, **mas}
    if thinking:
        mensaje["thinking"] = thinking
    return {"message": mensaje, "done": False}


def _final(done_reason: str = "stop") -> dict:
    """La última línea: sin texto, con las medidas de `_respuesta_ollama`."""
    return {**_respuesta_ollama(done_reason), "done": True}


@pytest.mark.asyncio
async def test_en_vivo_avisa_de_cada_trozo_y_devuelve_lo_mismo_que_entera():
    recibidos: list[tuple[str, str]] = []
    with respx.mock:
        ruta = respx.post(f"{URL}/api/chat").mock(
            side_effect=[
                Response(
                    200,
                    content=_ndjson(
                        _trozo(thinking="Hay que"),
                        _trozo(thinking=" mirarlo."),
                        _trozo("Es "),
                        _trozo("clickbait."),
                        _final(),
                    ),
                ),
                Response(200, json=_respuesta_ollama(content="Es clickbait.")),
            ]
        )
        en_vivo = await _cliente().chat(
            [{"role": "user", "content": "?"}],
            [],
            al_trozo=lambda texto, razonamiento: recibidos.append(
                (texto, razonamiento)
            ),
        )
        entera = await _cliente().chat([{"role": "user", "content": "?"}], [])

    assert json.loads(ruta.calls[0].request.content)["stream"] is True
    assert recibidos == [
        ("", "Hay que"),
        ("", " mirarlo."),
        ("Es ", ""),
        ("clickbait.", ""),
    ]
    assert en_vivo.unwrap() == entera.unwrap()


@pytest.mark.asyncio
async def test_en_vivo_lee_las_llamadas_y_si_la_cortaron():
    llamada = {
        "function": {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
    }
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(
                200,
                content=_ndjson(_trozo(tool_calls=[llamada]), _final("length")),
            )
        )
        resultado = await _cliente().chat(
            [{"role": "user", "content": "?"}], [], al_trozo=lambda *_: None
        )

    respuesta = resultado.unwrap()
    assert respuesta["tool_calls"] == [
        {"name": "detect_clickbait_linear", "arguments": {"headline": "x"}}
    ]
    assert respuesta["cortada"] is True
    assert respuesta["metrics"]["output_tokens"] == 12


@pytest.mark.asyncio
async def test_en_vivo_una_linea_de_error_se_registra_y_no_se_publica():
    with respx.mock, capture_logs() as registrado:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(
                200, content=_ndjson(_trozo("Es"), {"error": MARCA_DEL_SERVIDOR})
            )
        )
        resultado = await _cliente().chat(
            [{"role": "user", "content": "?"}], [], al_trozo=lambda *_: None
        )

    assert not resultado.success
    assert MARCA_DEL_SERVIDOR not in resultado.error
    fallo = next(linea for linea in registrado if linea["event"] == "api.error")
    assert MARCA_DEL_SERVIDOR in fallo["detalle"]


@pytest.mark.asyncio
async def test_en_vivo_un_error_http_no_publica_el_cuerpo_del_servidor():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            return_value=Response(404, json={"error": "model 'qwen3.5:27b' not found"})
        )
        resultado = await _cliente().chat(
            [{"role": "user", "content": "?"}], [], al_trozo=lambda *_: None
        )

    assert not resultado.success
    assert "404" in resultado.error
    assert "model 'qwen3.5:27b'" not in resultado.error


@pytest.mark.asyncio
async def test_en_vivo_un_timeout_se_describe_sin_el_texto_de_la_libreria():
    with respx.mock:
        respx.post(f"{URL}/api/chat").mock(
            side_effect=httpx.ReadTimeout("lectura agotada")
        )
        resultado = await _cliente().chat(
            [{"role": "user", "content": "?"}], [], al_trozo=lambda *_: None
        )

    assert not resultado.success
    assert "tardó demasiado" in resultado.error
    assert "lectura agotada" not in resultado.error


# ----- Disponibilidad: los cuatro estados de R6.14 -----


def _puerto_sin_nadie() -> int:
    """Un puerto local libre: quien se conecte recibirá un rechazo de verdad."""
    with socket.socket() as enchufe:
        enchufe.bind(("127.0.0.1", 0))
        return enchufe.getsockname()[1]


@pytest.mark.asyncio
async def test_una_conexion_rechazada_es_la_sesion_cerrada():
    """Con un puerto REAL sin nadie, no con `respx`: al lanzar un efecto
    simulado, `respx` sustituye su causa por la suya, y lo que se prueba aquí es
    justo la causa. La cadena que da httpx de verdad es `ConnectError →
    ConnectError → OSError → ConnectionRefusedError`."""
    cliente = OllamaClient(
        f"http://127.0.0.1:{_puerto_sin_nadie()}",
        "qwen3.5:27b",
        num_ctx=8192,
        keep_alive="10m",
        timeout=30.0,
    )

    estado = await cliente.disponibilidad()

    assert estado.status == "unreachable"
    assert "bajo demanda" in estado.detail


@pytest.mark.asyncio
async def test_otro_fallo_de_conexion_no_se_hace_pasar_por_sesion_cerrada():
    """Un nombre que no resuelve también es `ConnectError`, pero es un fallo de
    configuración: decir «está apagado» sería mentir."""
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            side_effect=httpx.ConnectError("Name or service not known")
        )
        estado = await _cliente().disponibilidad()

    assert estado.status == "unreachable"
    assert "bajo demanda" not in estado.detail
    assert "Name or service" not in estado.detail


@pytest.mark.asyncio
async def test_sin_el_modelo_descargado():
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            return_value=Response(200, json={"version": "0.34.2"})
        )
        respx.get(f"{URL}/api/tags").mock(
            return_value=Response(200, json={"models": [{"name": "qwen3.5:2b"}]})
        )
        estado = await _cliente().disponibilidad()

    assert estado.status == "model_missing"
    assert "qwen3.5:27b" in estado.detail


@pytest.mark.asyncio
async def test_disponible_con_el_modelo_descargado():
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            return_value=Response(200, json={"version": "0.34.2"})
        )
        respx.get(f"{URL}/api/tags").mock(
            return_value=Response(200, json={"models": [{"name": "qwen3.5:27b"}]})
        )
        estado = await _cliente().disponibilidad()

    assert estado.status == "available"
    assert estado.model == "qwen3.5:27b"


@pytest.mark.asyncio
async def test_un_modelo_sin_etiqueta_es_el_latest():
    with respx.mock:
        respx.get(f"{URL}/api/version").mock(
            return_value=Response(200, json={"version": "0.34.2"})
        )
        respx.get(f"{URL}/api/tags").mock(
            return_value=Response(200, json={"models": [{"name": "qwen3.5:latest"}]})
        )
        estado = await _cliente("qwen3.5").disponibilidad()

    assert estado.status == "available"


# ----- La factoría -----


@pytest.mark.asyncio
async def test_sin_configurar_no_hay_backend(monkeypatch):
    monkeypatch.setattr(settings, "llm_backend", None)

    assert factory.get_llm_backend() is None
    estado = await factory.disponibilidad()
    assert estado.status == "not_configured"


def test_el_backend_se_cachea_por_el_valor_de_la_configuracion(monkeypatch):
    """#119: cambiar un ajuste da otro cliente; repetirlo, el mismo."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_url", URL)
    monkeypatch.setattr(settings, "llm_model", "qwen3.5:27b")
    primero = factory.get_llm_backend()

    assert isinstance(primero, OllamaClient)
    assert primero.model == "qwen3.5:27b"
    assert factory.get_llm_backend() is primero

    monkeypatch.setattr(settings, "llm_model", "qwen3.5:2b")
    otro = factory.get_llm_backend()
    assert isinstance(otro, OllamaClient)
    assert otro is not primero
    assert otro.model == "qwen3.5:2b"


def test_la_factoria_da_siempre_el_muestreo_de_la_configuracion(monkeypatch):
    """#192: el agente lo manda siempre, y cambiarlo da otro cliente (#119)."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_url", URL)
    monkeypatch.setattr(settings, "llm_temperature", 0.6)
    monkeypatch.setattr(settings, "llm_presence_penalty", 0.0)
    primero = factory.get_llm_backend()

    assert isinstance(primero, OllamaClient)
    assert (primero.temperature, primero.presence_penalty) == (0.6, 0.0)

    monkeypatch.setattr(settings, "llm_temperature", 1.0)
    otro = factory.get_llm_backend()
    assert isinstance(otro, OllamaClient)
    assert otro is not primero
    assert otro.temperature == 1.0


def test_la_factoria_da_el_tope_de_la_configuracion(monkeypatch):
    """#208: el tope de salida llega al cliente, y cambiarlo da otro (#119)."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_url", URL)
    monkeypatch.setattr(settings, "llm_num_predict", 1500)
    primero = factory.get_llm_backend()

    assert isinstance(primero, OllamaClient)
    assert primero.num_predict == 1500

    monkeypatch.setattr(settings, "llm_num_predict", None)
    otro = factory.get_llm_backend()
    assert isinstance(otro, OllamaClient)
    assert otro is not primero
    assert otro.num_predict is None


def test_la_ficha_declarada_se_publica_con_su_modelo(monkeypatch):
    # El backend, fijado: con `grabado` la ficha es otra (#265), y sin fijarlo
    # dependería del `.env` de quien ejecute la prueba.
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_model", FICHA["model_id"])

    assert factory.ficha_efectiva() == FICHA


def test_con_otro_modelo_las_medidas_dejan_de_publicarse(monkeypatch):
    """#119: las limitaciones medidas eran de otro modelo."""
    monkeypatch.setattr(settings, "llm_backend", "ollama")
    monkeypatch.setattr(settings, "llm_model", "otro:7b")

    ficha = factory.ficha_efectiva()

    assert ficha["model_id"] == "otro:7b"
    assert ficha["type"] == "opaque"
    assert ficha["task"] == FICHA["task"]
    assert len(ficha["limitations"]) == 1
    assert ficha["limitations"][0].startswith("SIN EVALUAR")


# ----- La factoría, con respuestas grabadas (#265) -----


def test_con_grabado_el_backend_es_el_reproductor_de_su_grabacion(
    grabacion_de_prueba,
):
    backend = factory.get_llm_backend()

    assert isinstance(backend, ReproductorGrabado)
    assert backend.ruta.name == "prueba.json"
    assert factory.get_llm_backend() is backend


def test_con_grabado_solo_otra_grabacion_da_otro_reproductor(
    grabacion_de_prueba, monkeypatch
):
    """De la configuración sólo le importa el nombre: cambiar la URL de Ollama
    no vuelve a leer la grabación."""
    primero = factory.get_llm_backend()

    monkeypatch.setattr(settings, "llm_url", "http://otra.prueba:11434")
    assert factory.get_llm_backend() is primero

    monkeypatch.setattr(settings, "llm_grabacion", "otra")
    assert factory.get_llm_backend() is not primero


@pytest.mark.asyncio
async def test_con_grabado_esta_disponible_y_dice_de_cuando(grabacion_de_prueba):
    estado = await factory.disponibilidad()

    assert estado.status == "available"
    assert estado.model == "qwen3.5:27b"
    assert "13 de noviembre de 2026" in estado.detail


def test_con_grabado_la_ficha_es_la_de_la_grabacion(grabacion_de_prueba, monkeypatch):
    """`llm_model` no se usa: el texto lo escribió el modelo grabado. Con otro
    configurado, la ficha no dice «SIN EVALUAR», que sería de ése."""
    monkeypatch.setattr(settings, "llm_model", "otro:7b")

    ficha = factory.ficha_efectiva()

    assert ficha["model_id"] == "qwen3.5:27b"
    assert ficha["name"] == "Respuestas grabadas de qwen3.5:27b"
    assert ficha["type"] == "opaque"
    assert not any(
        limitacion.startswith("SIN EVALUAR") for limitacion in ficha["limitations"]
    )


def test_con_grabado_se_publica_que_es_una_grabacion(grabacion_de_prueba):
    assert factory.grabacion() == {
        "model": "qwen3.5:27b",
        "recorded_at": date(2026, 11, 13),
        "commit": "abc1234",
    }


@pytest.mark.parametrize("backend", [None, "ollama"])
def test_sin_grabado_no_se_publica_ninguna_grabacion(monkeypatch, backend):
    monkeypatch.setattr(settings, "llm_backend", backend)

    assert factory.grabacion() is None


@pytest.mark.asyncio
async def test_con_grabado_y_sin_su_fichero_no_esta_disponible(
    grabacion_de_prueba, monkeypatch
):
    monkeypatch.setattr(settings, "llm_grabacion", "no-existe")

    estado = await factory.disponibilidad()

    assert estado.status == "model_missing"
    assert factory.grabacion() is None
