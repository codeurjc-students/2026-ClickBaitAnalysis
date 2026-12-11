import json

import structlog
from pydantic import SecretStr
from structlog.testing import capture_logs

from backend.config.settings import settings
from backend.core.logging import configure_logging, warn_if_keys_missing


def test_logger_emits_structured_output_with_kwargs(monkeypatch, capsys):
    # monkeypatch = modificar cosas temporalmente durante un test
    # capsys = Captura lo que se escribe a sys.stdout y sys.stderr y se lee con readouterr()
    monkeypatch.setattr("backend.config.settings.settings.log_format", "json")
    configure_logging()

    log = structlog.get_logger()
    log.info("test", key="value")

    captured = capsys.readouterr()
    payload = json.loads(captured.err)

    assert payload["event"] == "test"
    assert payload["key"] == "value"
    assert payload["level"] == "info"
    assert "timestamp" in payload


def _with_keys(monkeypatch, **keys: SecretStr | None) -> None:
    """Las cinco claves con un valor de prueba, salvo las que se pasan."""
    for field in (
        "guardian_api_key",
        "nyt_api_key",
        "hf_token",
        "gnews_api_key",
        "newsdata_api_key",
    ):
        monkeypatch.setattr(
            settings, field, keys.get(field, SecretStr("clave-de-prueba-259"))
        )


def test_startup_warns_about_missing_keys(monkeypatch):
    """#259: sin claves el proceso arranca, que es lo que se quería, pero quien
    despliega tiene que verlo en el registro: es lo que hacía visible fallar al
    arrancar. Una vacía cuenta como ausente, que es como llega de un
    `.env.example` copiado tal cual. El valor de una clave nunca sale."""
    _with_keys(monkeypatch, guardian_api_key=None, nyt_api_key=SecretStr(""))

    with capture_logs() as record:
        warn_if_keys_missing()

    assert record == [
        {
            "event": "configuracion.claves_sin_configurar",
            "log_level": "warning",
            "claves": ["GUARDIAN_API_KEY", "NYT_API_KEY"],
        }
    ]


def test_with_all_keys_it_does_not_warn(monkeypatch):
    _with_keys(monkeypatch)

    with capture_logs() as record:
        warn_if_keys_missing()

    assert record == []
