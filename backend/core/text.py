"""La ausencia escrita como texto, tratada como ausencia (#197).

Un modelo de lenguaje que rellena un parámetro opcional puede escribir su
ausencia en vez de omitirlo. El agente llamó a `analyze_headline` con
`content="None"` —la cadena, que es como Python escribe «nada»—, la herramienta
lo tomó como el cuerpo de la noticia, y la incoherencia comparó el titular con
esa palabra y dio un veredicto falso de engaño (A40, 2026-09-26).

`OptionalText` es un `str | None` que convierte en `None` lo que no es texto:
vacío, en blanco, o SÓLO «None» o «null» —las dos formas de escribir la
ausencia, la de Python y la de JSON—, sin distinguir mayúsculas. Todo lo demás
pasa intacto: «None of Us Knew» es un titular. No se añaden más palabras («N/A»,
«undefined») sin haberlas visto llegar.

Es un `BeforeValidator`: corrige lo que llega sin cambiar lo que se pide, así
que el esquema sigue siendo «texto o nada» en el contrato REST y en lo que lee
el modelo. Sirve igual en un modelo de Pydantic que en la firma de una
herramienta MCP, porque FastMCP la valida con Pydantic. Vive en `core/` porque
lo usan `analysis/` e `integrations/`, y no sabe nada del clickbait.

`reason_if_empty` es lo contrario: un texto obligatorio que no llegó (R3.5,
#292). Lo usan las herramientas que no tenían quien lo rechazara.
"""

from typing import Annotated

from pydantic import BeforeValidator

_ABSENCE = {"", "none", "null"}


def is_absent(value: object) -> bool:
    """Si un valor es la ausencia de texto, aunque llegue escrito como texto."""
    return value is None or (
        isinstance(value, str) and value.strip().casefold() in _ABSENCE
    )


def _text_or_nothing(value: object) -> object:
    return None if is_absent(value) else value


OptionalText = Annotated[str | None, BeforeValidator(_text_or_nothing)]


def reason_if_empty(text: str, subject: str) -> str | None:
    """La frase de un texto obligatorio vacío o en blanco; None si hay texto.

    `subject` es lo que falta («El titular», «El texto»), y la frase es la que ya
    daban el léxico, el lineal y la dedicada desde su detector: «El titular está
    vacío o no es válido». Las tres siguen con la suya. Esto es para las que no
    tenían quien lo rechazara: el tono clasificaba la cadena vacía, la
    incoherencia medía un titular vacío, y `analyze_headline` publicaba el error
    de Pydantic (#292).

    Devuelve la frase y no lanza, como `reason_if_not_analyzed` de la
    factoría: quien llama decide cómo publicarla, y aquí no se sabe de MCP.
    """
    return None if text.strip() else f"{subject} está vacío o no es válido"
