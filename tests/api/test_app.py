"""Tests de la capa HTTP (R4).

Aquí NO se prueba la orquestación —eso es `test_analyze.py`— sino lo que añade
FastAPI encima: validación de entrada, delegación, CORS y OpenAPI. Por eso se
sustituyen `analyze` y `check_health` en el namespace de `app`: las rutas los
resuelven como globales del módulo en cada llamada.
"""

import json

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
from backend.api.app import app
from backend.api.export_openapi import DESTINATION, contract
from backend.config.settings import settings

client = TestClient(app)


def _response(headline="Un titular", content=None):
    return AnalyzeResponse(
        headline=headline,
        content=content,
        language="en",
        signals=[
            SignalResult(
                name="detect_clickbait_lexical",
                label="Léxico por reglas",
                status=SignalStatus.OK,
                dimension=Dimension.FORM,
                type=SignalType.INTERPRETABLE,
                is_clickbait=True,
                data={"score": 2, "is_clickbait": True},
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
    """Sustituye la orquestación y captura con qué se la llamó."""
    received = {}

    async def fake_analyze(request):
        received["request"] = request
        return _response(request.headline, request.content)

    monkeypatch.setattr(app_mod, "analyze", fake_analyze)
    return received


# ----- POST /analyze -----


def test_analyze_returns_the_full_response(analysis):
    response = client.post("/analyze", json={"headline": "Un titular"})

    assert response.status_code == 200
    # El análisis viaja ENVUELTO desde #133: el sobre lleva el id del historial
    # al lado, así que lo que antes era la raíz ahora cuelga de `analysis`.
    body = response.json()["analysis"]
    assert body["verdict"] == "stylistic_clickbait"
    assert body["signals"][0]["name"] == "detect_clickbait_lexical"
    # La etiqueta para personas viaja junto al nombre de máquina (#133): sin
    # ella la interfaz mantenía su propio diccionario sin vigilancia.
    assert body["signals"][0]["label"] == "Léxico por reglas"
    # El JSON crudo de la herramienta viaja sin aplanar: alimenta las tarjetas
    # de explicabilidad.
    assert body["signals"][0]["data"] == {"score": 2, "is_clickbait": True}


def test_analyze_passes_the_body_to_the_orchestration(analysis):
    client.post("/analyze", json={"headline": "Un titular", "content": "El cuerpo"})
    assert analysis["request"].content == "El cuerpo"


def test_a_body_that_only_says_none_arrives_as_absence(analysis):
    """#197, por la fachada REST: la misma `AnalyzeRequest` que usa la
    herramienta, así que se corta en un sitio para las dos."""
    client.post("/analyze", json={"headline": "Un titular", "content": "None"})
    assert analysis["request"].content is None


def test_without_content_the_request_is_valid(analysis):
    # El cuerpo es opcional: sin él sólo se pierde la dimensión de engaño.
    assert client.post("/analyze", json={"headline": "Un titular"}).status_code == 200
    assert analysis["request"].content is None


@pytest.mark.parametrize("blank", [" ", "", "\t\n"])
def test_blank_headline_is_422(blank, analysis):
    # 422 y no un 200 con `no_data`: la petición es inválida, no es que el
    # análisis no haya dado resultado.
    assert client.post("/analyze", json={"headline": blank}).status_code == 422


def test_missing_headline_is_422(analysis):
    assert client.post("/analyze", json={}).status_code == 422


def test_the_headline_arrives_normalized(analysis):
    client.post("/analyze", json={"headline": "  Un titular  "})
    assert analysis["request"].headline == "Un titular"


def test_the_analysis_arrives_with_the_id_of_its_entry(analysis):
    """El id se calculaba desde #102 y se tiraba antes de salir del proceso.

    Sin él no había forma de volver a un análisis concreto, aunque estuviera
    guardado entero: `GET /history` sólo sabe devolver páginas con filtros.
    """
    body = client.post("/analyze", json={"headline": "Un titular"}).json()

    assert isinstance(body["id"], int)
    # Y el id sirve de verdad: apunta a la entrada que se acaba de escribir.
    entry = client.get(f"/history/{body['id']}").json()
    assert entry["headline"] == "Un titular"


def test_if_recording_fails_the_analysis_is_still_returned(analysis, monkeypatch):
    """Ésta es la razón de que `id` sea opcional, y no un detalle de estilo.

    `record()` devuelve None cuando no puede guardar, porque perder un análisis
    correcto por un disco lleno sería peor que no guardarlo. Si la respuesta
    exigiera el id, ese fallo silencioso pasaría a ser un 500.
    """

    async def does_not_save(**kwargs):
        return None

    monkeypatch.setattr(app_mod.history, "record", does_not_save)

    response = client.post("/analyze", json={"headline": "Un titular"})

    assert response.status_code == 200
    body = response.json()
    assert body["id"] is None
    assert body["analysis"]["verdict"] == "stylistic_clickbait"


# ----- GET /health -----


def test_health_exposes_the_aggregate_status(monkeypatch):
    async def fake_check():
        return {
            "status": "degraded",
            "timestamp": "2026-08-04T00:00:00+00:00",
            "integrations": {"nyt": {"reachable": False, "error": "boom"}},
        }

    monkeypatch.setattr(app_mod, "check_health", fake_check)

    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


# ----- CORS (R4.7) y OpenAPI (R4.8) -----


def test_cors_allows_the_configured_origin():
    source = settings.cors_origins[0]
    response = client.options(
        "/analyze",
        headers={"Origin": source, "Access-Control-Request-Method": "POST"},
    )
    assert response.headers["access-control-allow-origin"] == source


def test_cors_rejects_an_undeclared_origin():
    response = client.options(
        "/analyze",
        headers={
            "Origin": "http://origen-no-declarado.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in response.headers


def test_openapi_documents_the_routes_and_the_contract():
    schema = client.get("/openapi.json").json()

    assert set(schema["paths"]) == {
        "/analyze",
        "/tools",
        "/tools/{name}/execute",
        "/history",
        "/history/{entry_id}",
        "/health",
        "/chat",
        "/chat/{job_id}",
        "/chat/{job_id}/events",
        "/agent",
    }
    # Las descripciones de los Field llegan al esquema: son lo que ve quien
    # consume /docs y lo que hereda el cliente TypeScript generado.
    properties = schema["components"]["schemas"]["SignalResult"]["properties"]
    assert "herramienta MCP" in properties["name"]["description"]


def test_the_committed_contract_is_up_to_date():
    """`frontend/openapi.json` debe ser el que produce el código de hoy (#126).

    De ese fichero se genera el cliente TypeScript, y una copia rancia NO se
    manifiesta como un fallo: el frontend compila igual contra una forma que ya
    no existe, y el dato llega `undefined` al navegador.

    Se comprueba aquí, y no sólo en el CI, para que salte antes de empujar —en el
    mismo `pytest` que ya se corre—. Cierra el PRIMER eslabón, que el JSON
    refleja los modelos; el segundo, que el `.d.ts` sale de ese JSON, lo cierra
    el job de frontend, que es el que tiene Node.
    """
    # `pytest.fail` y no `assert ... == ...` a propósito: la comparación de dos
    # JSON de 36 kB imprime cientos de líneas de diff que no sirven de nada,
    # porque esto no se arregla editando el fichero sino regenerándolo. Lo útil
    # es la instrucción, no la diferencia.
    if (
        not DESTINATION.exists()
        or DESTINATION.read_text(encoding="utf-8") != contract()
    ):
        pytest.fail(
            "`frontend/openapi.json` no coincide con el contrato que produce el "
            "código actual. Se arregla regenerando: "
            "`python -m backend.api.export_openapi`, luego `npm run gen:api` "
            "dentro de `frontend/`, y se commitean las dos salidas."
        )


def test_no_contract_reference_is_left_dangling():
    """Todo `$ref` del documento apunta a un esquema que existe.

    Lo vigila porque #133 empezó a publicar las formas del `data` a mano, y
    Pydantic genera los tipos anidados en un `$defs` LOCAL: copiarlos sin más
    dejaría `LexicalOutput.matches` apuntando a `#/$defs/Pista`, que en un
    documento OpenAPI no resuelve.

    Y el fallo no se vería. `openapi-typescript` no revienta con una referencia
    rota: genera `unknown`, el frontend compila, y el tipo simplemente deja de
    comprobar nada — que es la forma exacta de fallo que el contrato generado
    existe para evitar.
    """
    document = json.loads(contract())
    schemas = document["components"]["schemas"]
    prefix = "#/components/schemas/"

    def references(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref":
                    yield value
                else:
                    yield from references(value)
        elif isinstance(node, list):
            for element in node:
                yield from references(element)

    broken = [
        ref
        for ref in references(document)
        if not ref.startswith(prefix) or ref[len(prefix) :] not in schemas
    ]
    assert not broken, f"Referencias que no resuelven: {sorted(set(broken))}"


def test_the_data_shapes_are_published_as_schemas():
    """El `data` sigue sin tipo, pero sus formas conocidas ya no se copian a mano.

    Antes de #133 vivían dos veces —`outputs.py` en Python y cuatro interfaces
    escritas a mano en `datos.ts`— sin ningún vínculo entre ellas.
    """
    schemas = json.loads(contract())["components"]["schemas"]

    for name in ("Label", "LexicalOutput", "LinearOutput", "IncoherenceOutput"):
        assert name in schemas

    # El umbral viaja con el resultado de la señal híbrida: sin él, `incoherent`
    # es un veredicto que hay que creerse.
    assert "threshold" in schemas["IncoherenceOutput"]["properties"]


# ----- Precalentado (#125) -----


def test_by_default_there_is_no_preheating(monkeypatch):
    """El defecto es lo que protege a los otros 193 tests de volverse lentos.

    Precalentar cuesta ~102 s medidos. Si el defecto fuera `True`, cada
    `TestClient(app)` de la suite cargaría tres modelos, y eso no se nota como
    un fallo: se nota como que los tests «van lentos» y nadie sabe por qué.
    """
    calls = []
    monkeypatch.setattr(app_mod, "preheat", lambda: calls.append(1))

    assert settings.preheat_models is False
    with TestClient(app):
        pass
    assert calls == []


def test_with_the_flag_on_it_preheats_before_serving(monkeypatch, analysis):
    """Y que ocurre DENTRO del lifespan, no en la primera petición.

    Es la diferencia entre trasladar la espera a uvicorn —que es el objetivo— y
    dejarla donde estaba.
    """
    order = []

    async def fake_preheat():
        order.append("precalienta")
        return {"detect_clickbait_incoherence": 1.23}

    monkeypatch.setattr(settings, "preheat_models", True)
    monkeypatch.setattr(app_mod, "preheat", fake_preheat)

    with TestClient(app) as client:
        order.append("sirve")
        client.post("/analyze", json={"headline": "Un titular"})

    assert order == ["precalienta", "sirve"]
