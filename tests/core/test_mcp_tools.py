"""Pruebas de `_read` (`core/mcp/tools.py`): qué se publica de un fallo (#301).

Todo resultado de una herramienta pasa por `_read` camino de la API y del
agente, así que es ahí donde se decide qué texto de un fallo puede salir (R12.7).
Los textos no se escriben a mano: los produce un FastMCP de verdad, en memoria,
porque lo que se prueba es la forma que les da la librería, y una forma escrita
a mano seguiría pasando aunque la librería cambiara la suya.
"""

from typing import NotRequired, TypedDict

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult
from structlog.testing import capture_logs

from backend.core.mcp.tools import _read

SERVER = "servidor-de-prueba"


class Output(TypedDict):
    text: str


class WithOptional(TypedDict):
    text: str
    note: NotRequired[str]


def _server() -> FastMCP:
    """Un servidor con una herramienta que falla bien y dos cuya salida no
    cumple su propio esquema, cada una de una manera."""
    mcp = FastMCP(SERVER)

    @mcp.tool()
    def broken() -> Output:
        """Falla con una frase ya redactada para publicarse."""
        raise ToolError("La herramienta de prueba ha fallado a propósito.")

    @mcp.tool()
    def output_that_does_not_fit() -> Output:
        """Devuelve una lista donde su modelo de salida pide un texto."""
        return {"text": ["no", "es", "text"]}  # pyright: ignore[reportReturnType]

    @mcp.tool()
    def output_without_its_optional() -> WithOptional:
        """Omite un campo `NotRequired`, que FastMCP escribe como `null` (#230)."""
        return {"text": "hola"}

    return mcp


async def _call(name: str) -> CallToolResult:
    """Lo que recibe el cliente MCP, tal cual, antes de pasar por `_read`."""
    async with create_connected_server_and_client_session(_server()) as session:
        return await session.call_tool(name, {})


@pytest.mark.asyncio
async def test_a_tool_sentence_comes_out_without_the_prefix():
    """Lo que sí se publica: la frase de un `ToolError`, que la herramienta
    redacta para eso (#89), sin el «Error executing tool …» de FastMCP (#191).
    Vigila que el arreglo de #301 no se pase de largo."""
    invocation = _read(await _call("broken"), "broken", SERVER)

    assert invocation.result.error == "La herramienta de prueba ha fallado a propósito."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "original"),
    [
        # Con el prefijo de FastMCP: Pydantic rechaza la salida con su modelo.
        ("output_that_does_not_fit", "1 validation error for Output"),
        # Sin el prefijo: lo genera el servidor de bajo nivel, con `jsonschema`,
        # después de que la herramienta haya terminado.
        ("output_without_its_optional", "Output validation error: None is not of type"),
        # Sin el prefijo, y de antes de llamar a nada.
        ("no_existe", "Unknown tool: no_existe"),
    ],
    ids=["output-per-pydantic", "output-per-jsonschema", "missing-tool"],
)
async def test_what_the_tool_did_not_write_is_not_published(name, original):
    """Hasta #301, `_read` sólo quitaba el prefijo, y estos textos salían por
    `/tools/{name}/execute` y hacia el agente. Ahora sale la frase pública, y
    el original queda en el registro."""
    result = await _call(name)

    with capture_logs() as logged:
        invocation = _read(result, name, SERVER)

    assert invocation.result.success is False
    published = invocation.result.error
    assert published is not None
    assert original not in published
    assert "validation error" not in published
    assert "no previsto" in published
    (failure,) = [line for line in logged if line["event"] == "tool.execute.failed"]
    assert original in failure["motivo"]


def test_a_failure_without_text_does_not_make_up_a_reason():
    """Un fallo sin contenido de texto salía como «Error desconocido», una frase
    que no decía dónde mirar. Ahora es la misma que cualquier otro fallo que
    no redactó la herramienta."""
    invocation = _read(CallToolResult(content=[], isError=True), "muda", SERVER)

    assert invocation.result.error is not None
    assert "no previsto" in invocation.result.error
