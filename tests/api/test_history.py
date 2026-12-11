"""Tests del historial.

Dos bloques, porque responden preguntas distintas:

- **El almacén** (`backend.api.history`), llamando a sus funciones: si los datos
  sobreviven, si salen en orden y si un fallo de escritura se queda donde debe.
- **El endpoint** (`GET /history`), por HTTP: si la decisión de fondo —«una
  entrada por análisis, no una por herramienta invocada»— se sostiene de verdad.

Los tests del almacén usan `asyncio.run()` en vez del marcador de pytest-asyncio
porque `pytest.ini` no declara `asyncio_mode = auto`: la alternativa sería
marcar cada uno a mano para ganar lo mismo.

La base de datos de cada test es un fichero nuevo bajo `tmp_path`, gracias al
fixture `_isolated_history` de `tests/conftest.py`. Ningún test hereda entradas
de otro ni deja rastro en `var/`.
"""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.analysis.domain import (
    AnalyzeResponse,
    Dimension,
    DimensionVerdict,
    OverallVerdict,
    SignalResult,
    SignalStatus,
    SignalType,
)
from backend.api import app as app_mod
from backend.api import history
from backend.api.app import app
from backend.api.schemas import (
    ExecuteResponse,
    ExecuteStatus,
    HistoryKind,
    Origin,
)
from backend.config.settings import settings
from backend.core.mcp.tools import ToolNotFound

client = TestClient(app)


def _save(**changes) -> int | None:
    """`record` con los obligatorios ya puestos, para no repetirlos en cada test."""
    arguments = {
        "kind": HistoryKind.ANALYSIS,
        "origin": Origin.API,
        "status": "ok",
        "payload": {"verdict": "factual"},
        **changes,
    }
    return asyncio.run(history.record(**arguments))


def _read(limit=20, offset=0):
    return asyncio.run(history.query(limit, offset))


# ---------------------------------------------------------------- el almacén


def test_saves_and_retrieves():
    identifier = _save(headline="Un titular", verdict="factual")
    assert identifier == 1  # primera fila, AUTOINCREMENT empieza en 1

    rows, total = _read()
    assert total == 1
    assert rows[0]["headline"] == "Un titular"
    assert rows[0]["verdict"] == "factual"
    assert rows[0]["kind"] == "analysis"


def test_the_payload_comes_back_as_a_dict():
    """La garantía de aislamiento: entra un diccionario, sale un diccionario.

    Si saliera como cadena, quien llame tendría que hacer `json.loads` — es decir,
    tendría que saber que aquí dentro se guarda serializado. Con Postgres y una
    columna `jsonb` ese `json.loads` de fuera reventaría.
    """
    _save(payload={"verdict": "deceptive", "signals": [{"name": "lexical"}]})

    rows, _ = _read()
    assert rows[0]["payload"] == {
        "verdict": "deceptive",
        "signals": [{"name": "lexical"}],
    }


def test_creates_the_directory_if_missing(tmp_path, monkeypatch):
    """Recién clonado el repo, `var/` no existe: está en .gitignore."""
    destination = tmp_path / "no" / "existe" / "todavia" / "history.db"
    monkeypatch.setattr(settings, "history_db", str(destination))

    assert _save() == 1
    assert destination.exists()


def test_a_relative_path_is_anchored_to_the_repo_root(monkeypatch):
    """Sin esto, arrancar uvicorn desde otro directorio crearía una segunda base
    de datos vacía, y el síntoma sería «se ha borrado el historial»."""
    monkeypatch.setattr(settings, "history_db", "var/history.db")

    path = history._db_path()
    assert path.is_absolute()
    assert path == history._ROOT / "var" / "history.db"


def test_an_absolute_path_is_respected(monkeypatch, tmp_path):
    """Es lo que se configurará en el contenedor con HISTORY_DB=/var/lib/..."""
    destination = tmp_path / "en" / "otro" / "sitio.db"
    monkeypatch.setattr(settings, "history_db", str(destination))

    assert history._db_path() == destination


def test_entries_come_out_newest_to_oldest():
    for headline in ("primero", "segundo", "tercero"):
        _save(headline=headline)

    rows, _ = _read()
    assert [f["headline"] for f in rows] == ["tercero", "segundo", "primero"]


def test_pagination_returns_the_full_total():
    for i in range(5):
        _save(headline=f"titular {i}")

    rows, total = _read(limit=2, offset=2)
    assert len(rows) == 2
    # El total es de TODAS las entradas, no de la página: es lo que la interfaz
    # necesita para pintar «3-4 de 5».
    assert total == 5
    assert [f["headline"] for f in rows] == ["titular 2", "titular 1"]


def test_a_write_failure_does_not_propagate(monkeypatch):
    """El análisis ya se hizo y es correcto: perderlo porque el disco esté lleno
    sería peor que no guardarlo. Devuelve None y deja el motivo en el log."""

    def blows_up(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(history, "_save", blows_up)

    assert _save() is None


def test_connect_closes_the_connection_on_exit():
    """El `with` de sqlite3 gestiona la TRANSACCIÓN, no el cierre.

    Sin el `close()` explícito, cerrarla queda en manos del recolector: medido,
    20 000 escrituras dejaban hasta 163 descriptores abiertos hasta el siguiente
    `gc.collect()`. Operar sobre una conexión ya cerrada lanza ProgrammingError.
    """
    with history._connect() as connection:
        connection.execute("SELECT 1")

    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_an_exception_rolls_back_the_write():
    """La otra mitad del gestor de contexto: rollback si algo revienta dentro.

    Y prueba de paso que el orden es el correcto — confirmar ANTES de cerrar. Si
    fuera al revés, cerrar con una transacción pendiente la desharía siempre.
    """
    with pytest.raises(RuntimeError):
        with history._connect() as connection:
            connection.execute(
                history._INSERT,
                (
                    "2026-01-01T00:00:00+00:00",
                    "analysis",
                    "api",
                    "x",
                    None,
                    None,
                    "ok",
                    "{}",
                ),
            )
            raise RuntimeError("boom")

    _, total = _read()
    assert total == 0


# ---------------------------------------------------------------- la retención


def _seed(how_many, days=0):
    """Escribe filas saltándose la poda, para preparar un estado de partida."""
    stamp = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    with history._connect() as connection:
        connection.executemany(
            history._INSERT,
            [
                (stamp, "analysis", "api", f"t{i}", None, "factual", "ok", "{}")
                for i in range(how_many)
            ],
        )


def test_pruning_by_count_deletes_nothing_if_nothing_is_left_over(monkeypatch):
    """Desde ABAJO: con menos filas que el techo no sobra nada, así que no se
    toca ni una. Es la mitad de corrección del criterio — una poda que borra por
    debajo del límite destruye datos que la política dice conservar."""
    monkeypatch.setattr(settings, "history_max_entries", 1000)
    monkeypatch.setattr(settings, "history_max_days", 0)
    _seed(500)

    _save()

    _, total = _read()
    assert total == 501


def test_pruning_by_count_trims_to_the_ceiling(monkeypatch):
    """Desde ARRIBA, y en UNA sola escritura.

    Es el escenario del despliegue, no un caso teórico: el historial lleva
    creciendo sin techo desde que se añadió la persistencia, así que al activar
    la retención lo primero que se encuentra es una tabla por encima del límite.
    Que la poda reduzca —y no sólo mantenga— es lo que evita una migración.
    """
    monkeypatch.setattr(settings, "history_max_entries", 100)
    monkeypatch.setattr(settings, "history_max_days", 0)
    _seed(3000)

    _save(headline="el que dispara la poda")

    rows, total = _read(limit=1)
    assert total == 100
    assert rows[0]["headline"] == "el que dispara la poda"


def test_pruning_by_age_respects_recent_entries(monkeypatch):
    monkeypatch.setattr(settings, "history_max_entries", 0)
    monkeypatch.setattr(settings, "history_max_days", 30)
    _seed(10, days=60)  # caducadas
    _seed(5, days=2)  # dentro del plazo

    _save()

    _, total = _read()
    assert total == 6  # las 5 recientes + la que acaba de entrar


def test_zero_disables_retention(monkeypatch):
    """En desarrollo interesa no perder las pruebas propias entre sesiones."""
    monkeypatch.setattr(settings, "history_max_entries", 0)
    monkeypatch.setattr(settings, "history_max_days", 0)
    _seed(50, days=900)

    _save()

    _, total = _read()
    assert total == 51


def test_the_date_index_exists():
    """Sin él, `created_at < ?` recorre la tabla entera: 2374 µs contra 0,99 µs
    sobre 1000 filas, y la diferencia crece con el tamaño."""
    with history._connect() as connection:
        indices = {
            row["name"]
            for row in connection.execute("PRAGMA index_list(history)").fetchall()
        }

    assert "idx_history_created_at" in indices


# ---------------------------------------------------------------- el endpoint


def _analysis_response(headline="Un titular"):
    return AnalyzeResponse(
        headline=headline,
        content=None,
        language="en",
        signals=[
            SignalResult(
                name="detect_clickbait_lexical",
                label="Léxico por reglas",
                status=SignalStatus.OK,
                dimension=Dimension.FORM,
                type=SignalType.INTERPRETABLE,
                is_clickbait=True,
                data={"score": 2},
            )
        ],
        dimensions=[
            DimensionVerdict(
                dimension=Dimension.FORM,
                is_clickbait=True,
                contributing=["detect_clickbait_lexical"],
            )
        ],
        verdict=OverallVerdict.STYLISTIC_CLICKBAIT,
    )


@pytest.fixture
def analysis(monkeypatch):
    async def fake_analyze(request):
        return _analysis_response(request.headline)

    monkeypatch.setattr(app_mod, "analyze", fake_analyze)


@pytest.fixture
def execution(monkeypatch):
    async def fake_execute(name, arguments):
        # Los argumentos, como los pone la fachada desde #292 (R9.2).
        return ExecuteResponse(
            tool=name,
            server="http://127.0.0.1:8765/mcp",
            status=ExecuteStatus.OK,
            arguments=arguments,
            data={"score": 2},
        )

    monkeypatch.setattr(app_mod, "execute_tool", fake_execute)


def test_empty_history():
    body = client.get("/history").json()

    assert body["items"] == []
    assert body["total"] == 0
    assert body["limit"] == 20


def test_an_analyze_leaves_ONE_entry_and_not_one_per_signal(analysis):
    """La decisión de fondo del historial.

    Un `/analyze` invoca cinco herramientas. Guardarlas sueltas daría una lista
    de `detect_clickbait_lexical` repetido en vez del titular que el usuario
    analizó. La traza por invocación ya vive en los logs, que es su sitio.
    """
    client.post("/analyze", json={"headline": "Un titular"})

    body = client.get("/history").json()
    assert body["total"] == 1
    assert body["items"][0]["kind"] == "analysis"
    assert body["items"][0]["headline"] == "Un titular"
    assert body["items"][0]["verdict"] == "stylistic_clickbait"


def test_the_entry_stores_the_full_response(analysis):
    """Es lo que permite volver a mostrar el resultado sin reejecutar — que
    además de costar ~20 s podría dar otro resultado."""
    client.post("/analyze", json={"headline": "Un titular"})

    payload = client.get("/history").json()["items"][0]["payload"]
    assert payload["verdict"] == "stylistic_clickbait"
    assert payload["signals"][0]["name"] == "detect_clickbait_lexical"
    assert payload["signals"][0]["data"] == {"score": 2}


def test_the_entry_stores_the_analysis_language(monkeypatch):
    """La pantalla del historial lee de aquí el `lang` de cada titular (#229):
    el idioma con el que el análisis decidió qué señales ejecutar, sin
    recalcularlo."""

    async def analyze_in_spanish(request):
        response = _analysis_response(request.headline)
        return response.model_copy(update={"language": "es"})

    monkeypatch.setattr(app_mod, "analyze", analyze_in_spanish)
    client.post("/analyze", json={"headline": "No vas a creer lo que hizo"})

    payload = client.get("/history").json()["items"][0]["payload"]
    assert payload["language"] == "es"


def test_a_standalone_execution_stores_its_headline(execution):
    """Las señales reciben el titular como argumento: sacarlo de ahí hace que la
    entrada se vea en la lista con su titular en vez de con un hueco."""
    client.post(
        "/tools/detect_clickbait_lexical/execute",
        json={"arguments": {"headline": "Otro titular"}},
    )

    entry = client.get("/history").json()["items"][0]
    assert entry["kind"] == "tool"
    assert entry["tool"] == "detect_clickbait_lexical"
    assert entry["headline"] == "Otro titular"


def test_a_tool_without_headline_leaves_it_empty(execution):
    client.post("/tools/health_check/execute", json={"arguments": {}})

    entry = client.get("/history").json()["items"][0]
    assert entry["tool"] == "health_check"
    assert entry["headline"] is None


def test_a_standalone_execution_stores_its_arguments(execution):
    """R9.2 (#292): el historial guarda la respuesta, y la respuesta lleva los
    argumentos. Hasta entonces sólo quedaba el titular, si lo había: una
    búsqueda de noticias no decía qué se buscó."""
    arguments = {"topic": "climate", "days": 3}
    client.post("/tools/get_nyt_news/execute", json={"arguments": arguments})

    identifier = client.get("/history").json()["items"][0]["id"]
    entry = client.get(f"/history/{identifier}").json()

    assert entry["payload"]["arguments"] == arguments


def test_an_execution_stored_without_arguments_is_still_readable():
    """Lo guardado antes de #292 no los trae, y el historial guarda respuestas
    de versiones antiguas: el `payload` sigue siendo un diccionario libre, y una
    entrada sin `arguments` se devuelve tal cual, sin rellenarla ni rechazarla."""
    identifier = _save(
        kind=HistoryKind.TOOL,
        tool="get_nyt_news",
        payload={
            "tool": "get_nyt_news",
            "server": "tfg-mcp-server",
            "status": "ok",
            "data": {"result": []},
            "detail": None,
        },
    )

    response = client.get(f"/history/{identifier}")

    assert response.status_code == 200
    assert "arguments" not in response.json()["payload"]


def test_a_rejected_request_is_not_recorded(monkeypatch):
    """Un 404 no es una ejecución: ensuciaría el historial con intentos fallidos
    del formulario en vez de con análisis hechos."""

    async def does_not_exist(name, arguments):
        raise ToolNotFound(name)

    monkeypatch.setattr(app_mod, "execute_tool", does_not_exist)

    assert (
        client.post("/tools/inventada/execute", json={"arguments": {}}).status_code
        == 404
    )
    assert client.get("/history").json()["total"] == 0


def test_the_page_respects_limit_and_offset(analysis):
    for i in range(5):
        client.post("/analyze", json={"headline": f"titular {i}"})

    body = client.get("/history?limit=2&offset=1").json()
    assert body["total"] == 5
    assert body["limit"] == 2
    assert body["offset"] == 1
    assert [i["headline"] for i in body["items"]] == ["titular 3", "titular 2"]


@pytest.mark.parametrize("limit", [0, -1, 101])
def test_limit_out_of_range_is_422(limit):
    """El tope se valida en la firma, así que sale publicado en OpenAPI y pedir
    de más devuelve 422 en vez de servir otra cosa en silencio.

    El mínimo de 1 no es cosmético: en SQLite un LIMIT NEGATIVO significa «sin
    límite», así que `?limit=-1` traería la tabla entera a memoria.
    """
    assert client.get(f"/history?limit={limit}").status_code == 422


def test_negative_offset_is_422():
    assert client.get("/history?offset=-1").status_code == 422


def test_the_caps_appear_in_the_openapi_schema():
    """Lo que justifica validar en la firma en vez de recortar a mano: el cliente
    Angular se genera de aquí, y un tope no publicado se descubre a sorpresas."""
    schema = client.get("/openapi.json").json()
    params = {
        p["name"]: p["schema"] for p in schema["paths"]["/history"]["get"]["parameters"]
    }

    assert params["limit"]["maximum"] == 100
    assert params["limit"]["minimum"] == 1
    assert params["offset"]["minimum"] == 0


def test_an_entry_is_retrieved_by_its_id(analysis):
    """La puerta que le faltaba al historial (#133).

    Lo guardado desde #102 es la respuesta COMPLETA, no un resumen, así que
    recuperar un análisis no obliga a reejecutarlo — que además de costar ~20 s
    podría dar otro resultado, porque las señales remotas no son deterministas.
    """
    created = client.post("/analyze", json={"headline": "Un titular"}).json()

    entry = client.get(f"/history/{created['id']}").json()

    assert entry["id"] == created["id"]
    assert entry["headline"] == "Un titular"
    assert entry["payload"] == created["analysis"]


def test_an_unknown_id_gives_404():
    """404 y no lista vacía: preguntar por UNA entrada concreta que no está es
    un caso distinto de filtrar y no encontrar nada."""
    assert client.get("/history/999999").status_code == 404


def test_the_contract_declares_that_404():
    """Que lo lance no basta: tiene que estar PUBLICADO (#129).

    El cliente de Angular se genera del contrato, así que un código que sólo
    vive en el `raise` obliga a leer `app.py` para saber que existe. Y este en
    concreto no es raro: la retención poda entradas, de modo que un enlace
    guardado a un análisis termina dando 404 por funcionamiento normal.
    """
    responses = client.get("/openapi.json").json()["paths"]["/history/{entry_id}"][
        "get"
    ]["responses"]

    assert "404" in responses
    assert "entrada" in responses["404"]["description"]


def test_a_non_integer_id_gives_422():
    """Lo para la firma, antes de tocar la base de datos."""
    assert client.get("/history/no-soy-un-id").status_code == 422


# ---------------------------------------------------------------- los filtros


def _populate():
    """Un historial variado: análisis con tres veredictos y dos herramientas."""
    _save(headline="engañoso", verdict="deceptive", status="ok")
    _save(headline="factual", verdict="factual", status="ok")
    _save(headline="roto", verdict="no_data", status="error")
    _save(kind=HistoryKind.TOOL, tool="analyze_sentiment", status="ok")
    _save(kind=HistoryKind.TOOL, tool="health_check", status="error")


def test_filter_by_kind():
    """La pestaña «Análisis» / «Herramientas» de la pantalla."""
    _populate()

    body = client.get("/history?kind=analysis").json()
    assert body["total"] == 3
    assert {i["kind"] for i in body["items"]} == {"analysis"}


def test_filter_by_tool_only_reaches_standalone_executions():
    """El desajuste de R9.4, resuelto: un análisis invocó CINCO herramientas, así
    que no hay una por la que filtrarlo y su columna `tool` es nula. La pantalla
    lo hace evidente enseñando el desplegable sólo dentro de «Herramientas»."""
    _populate()

    body = client.get("/history?tool=analyze_sentiment").json()
    assert body["total"] == 1
    assert body["items"][0]["kind"] == "tool"


def test_filter_by_verdict():
    """Lo que CONCLUYÓ: es el filtro que quiere quien mira sus análisis."""
    _populate()

    body = client.get("/history?verdict=deceptive").json()
    assert body["total"] == 1
    assert body["items"][0]["headline"] == "engañoso"


def test_filter_by_status_is_the_operational_one():
    """Si funcionó la MAQUINARIA. Cruza los dos tipos de entrada, y por eso no
    podía ser el mismo parámetro que el veredicto."""
    _populate()

    body = client.get("/history?status=error").json()
    assert body["total"] == 2
    assert {i["kind"] for i in body["items"]} == {"analysis", "tool"}


def test_filters_stack():
    _populate()

    body = client.get("/history?kind=analysis&status=ok").json()
    assert body["total"] == 2
    assert {i["verdict"] for i in body["items"]} == {"deceptive", "factual"}


def test_the_total_is_already_filtered():
    """Sin esto la interfaz pintaría «1-1 de 5» sobre una lista de uno."""
    _populate()

    body = client.get("/history?verdict=factual").json()
    assert body["total"] == 1
    assert len(body["items"]) == 1


def test_filter_by_dates():
    _seed(4, days=60)
    _save(headline="de hoy")

    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    body = client.get("/history", params={"since": since}).json()

    assert body["total"] == 1
    assert body["items"][0]["headline"] == "de hoy"


def test_dates_are_normalized_to_utc():
    """`created_at` se compara entre CADENAS, y eso sólo ordena bien si todas
    llevan el mismo huso: `10:00+02:00` es alfabéticamente menor que `09:00+00:00`
    aunque sea el mismo instante. Sin normalizar, el filtro fallaría en silencio."""
    _save(headline="de hoy")

    # El MISMO instante expresado en dos husos distintos: mismo resultado.
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    en_utc = an_hour_ago.isoformat()
    in_another_timezone = an_hour_ago.astimezone(
        timezone(timedelta(hours=5))
    ).isoformat()

    assert client.get("/history", params={"since": en_utc}).json()["total"] == 1
    assert (
        client.get("/history", params={"since": in_another_timezone}).json()["total"]
        == 1
    )


def test_the_utc_offset_must_be_encoded_in_the_url():
    """Documenta una trampa que no es de la API pero cuesta una tarde.

    En una cadena de consulta, `+` significa ESPACIO. Así que un desfase escrito
    a pelo (`...09:00:00+00:00`) llega como `...09:00:00 00:00` y no parsea. No
    afecta a un cliente que codifique sus parámetros —Angular lo hace— pero sí a
    quien teclee la URL. La forma con sufijo `Z` no tiene ese problema.
    """
    _save()

    raw = "/history?since=2020-01-01T00:00:00+00:00"
    assert client.get(raw).status_code == 422

    assert client.get("/history?since=2020-01-01T00:00:00Z").status_code == 200
    assert (
        client.get(
            "/history", params={"since": "2020-01-01T00:00:00+00:00"}
        ).status_code
        == 200
    )


def test_a_corrupt_payload_fails_saying_which_row():
    """Ninguna ruta del código puede producirlo: `_save` es el único sitio que
    escribe `payload` y siempre con `json.dumps`. Sólo salta editando la base a
    mano — y entonces conviene que diga CUÁL, porque un JSONDecodeError pelado no
    identifica la entrada entre mil."""
    _save()
    with history._connect() as connection:
        connection.execute("UPDATE history SET payload = 'esto no es json'")

    with pytest.raises(ValueError, match="entrada 1"):
        _read()


def test_writes_and_filters_use_the_same_date_format():
    """La comparación de `created_at` es entre CADENAS, así que sólo reproduce el
    orden cronológico si todo se escribe igual. Que pase por `_stamp` es lo que
    lo garantiza sin depender de que tres sitios se acuerden."""
    _save()

    rows, _ = _read()
    saved = rows[0]["created_at"]

    assert saved.endswith("+00:00")  # nunca sufijo `Z`: ordena distinto
    assert saved == history._stamp(datetime.fromisoformat(saved))


def test_a_made_up_kind_is_422():
    """Al tiparlo como enum, FastAPI lo valida y publica los valores admitidos."""
    assert client.get("/history?kind=inventado").status_code == 422


def test_the_response_declares_the_retention_policy(monkeypatch):
    """La pantalla la necesita para explicar por qué faltan los análisis viejos
    —un borrado silencioso se lee como un fallo— y para acotar el selector de
    fechas. Va en la respuesta para que salga de la configuración real."""
    monkeypatch.setattr(settings, "history_max_entries", 250)
    monkeypatch.setattr(settings, "history_max_days", 7)

    retention = client.get("/history").json()["retention"]
    assert retention == {"max_entries": 250, "max_days": 7}
