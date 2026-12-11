"""La configuración no enseña los secretos (#93).

Un test de #93 falló con un `AttributeError` sobre `settings`, y pytest imprimió
el objeto entero: las tres claves de API, en claro, en la salida. Con
`SecretStr`, su `repr` es '**********' y el valor sólo sale con
`get_secret_value()`, en el punto donde se usa.

Con claves de prueba, nunca las del `.env`: este fichero comprueba que no se
ven, y no puede enseñarlas él si falla.

Y el defecto de `nlp_backend`, que pasó a `local` en #236, y la configuración
del español (#230).
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.config.settings import ModelWithInvocation, Settings

ROOT = Path(__file__).resolve().parents[1]

TEST_KEYS = {
    "guardian_api_key": "clave-guardian-de-prueba",
    "nyt_api_key": "clave-nyt-de-prueba",
    "hf_token": "token-hf-de-prueba",
    "gnews_api_key": "clave-gnews-de-prueba",
    "newsdata_api_key": "clave-newsdata-de-prueba",
}


@pytest.mark.parametrize("render", [repr, str])
def test_the_config_does_not_show_the_keys(render):
    """`repr` es lo que imprime pytest al fallar sobre el objeto, y `str` lo que
    sale de un log o un `print` descuidado."""
    text = render(Settings(**TEST_KEYS))

    for key in TEST_KEYS.values():
        assert key not in text


def test_the_value_is_still_available_where_it_is_used():
    configuration = Settings(**TEST_KEYS)

    for field, key in TEST_KEYS.items():
        assert getattr(configuration, field).get_secret_value() == key


def test_by_default_the_models_run_locally(monkeypatch):
    """Hasta #236 el defecto era `remote`, y la vía remota ya no sirve sin pagar:
    Hugging Face retiró el crédito gratuito el 7 oct 2026, y responde 402 en el
    tono y en el zero-shot (y 400 en la dedicada desde septiembre). En local, lo
    que falla en una instalación sin `torch` dice qué paquete falta (#158).

    Sin `.env` ni variable de entorno: se mide el defecto, no la configuración
    de quien ejecuta los tests."""
    monkeypatch.delenv("NLP_BACKEND", raising=False)

    configuration = Settings(**TEST_KEYS, _env_file=None)

    assert configuration.nlp_backend == "local"


def test_the_spanish_news_keys_are_optional(monkeypatch):
    """#235: que falte una clave de noticias no puede tumbar el análisis, y un
    despliegue cuyo `.env` no las tenga tiene que seguir arrancando. Sin ellas,
    cada herramienta dice qué falta."""
    monkeypatch.delenv("GNEWS_API_KEY", raising=False)
    monkeypatch.delenv("NEWSDATA_API_KEY", raising=False)
    required = {
        field: key
        for field, key in TEST_KEYS.items()
        if field not in ("gnews_api_key", "newsdata_api_key")
    }

    configuration = Settings(**required, _env_file=None)

    assert configuration.gnews_api_key is None
    assert configuration.newsdata_api_key is None


# Las cinco claves, opcionales (#259): ninguna es necesaria para analizar.
KEY_VARIABLES = [field.upper() for field in TEST_KEYS]


def test_no_key_is_required(monkeypatch):
    """#259, con el argumento de #235: que falte una clave no puede tumbar el
    análisis, que no usa ninguna. Antes, sin la línea de Guardian, de NYT o de
    Hugging Face, el proceso no arrancaba; con la línea vacía, sí, así que
    tampoco protegía de una clave sin rellenar."""
    for variable in KEY_VARIABLES:
        monkeypatch.delenv(variable, raising=False)

    configuration = Settings(_env_file=None)

    assert configuration.guardian_api_key is None
    assert configuration.nyt_api_key is None
    assert configuration.hf_token is None
    assert configuration.unconfigured_keys() == KEY_VARIABLES


def test_an_empty_key_counts_as_unconfigured():
    """`.env.example` las trae vacías: copiado tal cual, para el aviso del
    arranque es lo mismo que no tenerlas."""
    configuration = Settings(**{**TEST_KEYS, "nyt_api_key": ""}, _env_file=None)

    assert configuration.unconfigured_keys() == ["NYT_API_KEY"]


def test_the_system_imports_without_any_key(tmp_path):
    """De extremo a extremo: importar la API y el servidor MCP lee las claves en
    varios sitios al definir una clase —los clientes de Guardian y NYT, la vía
    remota de Hugging Face, que `factory.py` importa al cargarse, y las sondas
    de salud—, y con una que faltara caería todo, también lo que no la usa.

    En un proceso aparte, porque aquí ya están importados, y en otra carpeta,
    porque `settings` lee el `.env` de la carpeta de trabajo."""
    environment = {
        variable: value
        for variable, value in os.environ.items()
        if variable not in KEY_VARIABLES
    }
    environment["PYTHONPATH"] = str(ROOT)

    process = subprocess.run(
        [sys.executable, "-c", "import backend.api.app, backend.main"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    assert process.returncode == 0, process.stderr[-1500:]


# La configuración del español (#230): la misma forma que la del inglés.


def test_the_spanish_models_are_read_from_the_environment(monkeypatch):
    monkeypatch.setenv(
        "NLP_MODELS_ES",
        '{"detect_clickbait": {"id": "otro/multilingue",'
        ' "task": "zero-shot-classification"}, "analyze_sentiment": "otro/tono"}',
    )

    models = Settings(**TEST_KEYS, _env_file=None).nlp_models_es

    assert models["detect_clickbait"] == ModelWithInvocation(
        id="otro/multilingue", task="zero-shot-classification"
    )
    assert models["analyze_sentiment"] == "otro/tono"


def test_in_spanish_the_mode_is_also_only_for_dedicated():
    with pytest.raises(ValidationError):
        Settings(
            nlp_models_es={"analyze_sentiment": {"id": "otro/tono"}},
            **TEST_KEYS,
        )


def test_in_spanish_only_the_incoherence_threshold_is_configurable():
    """El léxico no analiza español: un umbral suyo en español sería un ajuste
    que no hace nada, y así falla al arrancar."""
    configuration = Settings(
        nlp_thresholds_es={"detect_clickbait_incoherence": 0.25},
        **TEST_KEYS,
    )
    assert configuration.nlp_thresholds_es == {"detect_clickbait_incoherence": 0.25}

    with pytest.raises(ValidationError):
        Settings(
            nlp_thresholds_es={"detect_clickbait_lexical": 2},
            **TEST_KEYS,
        )
