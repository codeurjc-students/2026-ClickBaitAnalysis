"""Contratos del `compose.yaml` que ningún otro test ve (#164).

El CI no levanta contenedores, así que un error de configuración del despliegue
sólo aparece desplegando. Estos dos ya costaron algo, y se fijan leyendo el
fichero.

PyYAML está declarada en `requirements.in` porque este fichero la importa
(#278). Hasta entonces llegaba de rebote, como dependencia de `fastmcp` y de
`huggingface-hub`, y quitar `fastmcp` dependía de que la otra la siguiera
trayendo.
"""

from pathlib import Path, PurePosixPath

import yaml

from backend.config.settings import Settings

COMPOSE = Path(__file__).resolve().parents[1] / "compose.yaml"
COMPOSE_LOCAL = COMPOSE.with_name("compose.local.yaml")
COMPOSE_RECORDED = COMPOSE.with_name("compose.recorded.yaml")


def _compose() -> dict:
    # `safe_load` resuelve las anclas y los `<<:`, así que se lee lo mismo que
    # lee compose, no lo que está escrito en cada servicio.
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def _services() -> dict:
    return _compose()["services"]


class Replaced(list):
    """Una lista marcada con `!override`: compose la pone EN LUGAR de la de
    `compose.yaml`, en vez de sumarla."""


class _ComposeLoader(yaml.SafeLoader):
    """`safe_load` rechaza las etiquetas propias de compose; éste lee
    `!override` y la conserva como `Replaced`, para poder exigirla."""


def _replaced(loader: yaml.SafeLoader, node: yaml.Node) -> Replaced:
    # Hoy sólo se usa en listas. Sobre un diccionario, mejor fallar que adivinar.
    if not isinstance(node, yaml.SequenceNode):
        raise TypeError("`!override` sólo se lee aquí sobre una lista")
    return Replaced(loader.construct_sequence(node))


_ComposeLoader.add_constructor("!override", _replaced)


def _local_services() -> dict:
    text = COMPOSE_LOCAL.read_text(encoding="utf-8")
    return yaml.load(text, Loader=_ComposeLoader)["services"]


def _environment_names(service: dict) -> set[str]:
    """Las variables de un servicio, escritas como diccionario o como lista."""
    environment = service.get("environment", {})
    if isinstance(environment, dict):
        return set(environment)
    return {variable.split("=", 1)[0] for variable in environment}


def test_every_backend_process_runs_the_signals_locally():
    """El fallo de #164. Los DOS procesos del backend ejecutan señales NLP —la
    API desde `/analyze` y el MCP desde sus herramientas—, y `NLP_BACKEND`
    estaba sólo en la API: el MCP arrancaba con `remote` y `detect_clickbait`
    daba el 400 de #156 desde la pantalla de Sistema."""
    backend_vars = {
        name: service
        for name, service in _services().items()
        if service.get("image") == "clickbait-backend"
    }

    assert set(backend_vars) == {"api", "mcp"}
    for name, service in backend_vars.items():
        assert service["environment"].get("NLP_BACKEND") == "local", name


def test_every_backend_process_preheats_its_models():
    """Los dos cargan modelos, y los dos los cargan al arrancar. La API lo hacía
    desde #125; el MCP, que es por donde llama el agente, no: su primer análisis
    tras un despliegue cargaba los modelos dentro de la llamada (14 nov 2026).
    El MCP precalienta mientras ya atiende (#267), así que el healthcheck no
    espera a la carga."""
    backend_vars = {
        name: service
        for name, service in _services().items()
        if service.get("image") == "clickbait-backend"
    }

    assert set(backend_vars) == {"api", "mcp"}
    for name, service in backend_vars.items():
        assert service["environment"].get("PREHEAT_MODELS") == "true", name


def test_the_backend_image_is_built_by_a_single_service():
    """El fallo de #251. Con `api` y `mcp` construyendo los dos
    `clickbait-backend`, en una instalación nueva de Docker (29.1, Compose
    2.40) las dos exportaciones compiten por el nombre en frío y la segunda
    falla con «already exists»: `up --build` fallaba la primera vez que alguien
    levantaba el sistema. La construye `api`, y el resto la usa sin buscarla
    en Docker Hub, donde no existe."""
    backend_vars = {
        name: service
        for name, service in _services().items()
        if service.get("image") == "clickbait-backend"
    }

    assert [name for name, service in backend_vars.items() if "build" in service] == [
        "api"
    ]
    for name, service in backend_vars.items():
        if name != "api":
            assert service.get("pull_policy") == "never", name


def test_the_api_publishes_no_port():
    """La condición que sostiene el límite por cliente de #169.

    Detrás de Caddy, quién es el cliente sale de `X-Forwarded-For`, y esa
    cabecera sólo es creíble porque a la API no se llega si no es por el proxy,
    que la sobrescribe con la dirección real. Publicar el 8000 —aunque fuera
    sólo en `127.0.0.1`, como se hizo para probar en #163— devolvería a
    cualquiera la posibilidad de declararse quien quiera y estrenar cupo en
    cada petición.
    """
    assert "ports" not in _services()["api"]


def test_the_mcp_publishes_no_port():
    """Lo que afirma el §10 de `docs/arquitectura.md`, que aquí sólo se
    comprobaba para la API.

    El servidor MCP no tiene autenticación: quien llegara a su puerto ejecutaría
    las herramientas y gastaría las cuotas de las APIs de noticias sin pasar por
    el límite de #169, que vive en la API. Sólo se llega a él desde la red de
    compose.
    """
    assert "ports" not in _services()["mcp"]


def test_the_api_trusts_the_proxy_headers():
    """Sin esto uvicorn IGNORA `X-Forwarded-For` —sólo se fía de `127.0.0.1`—
    y todas las peticiones parecen venir del contenedor de Caddy: el límite de
    #169 pasaría a ser uno solo, compartido por todo internet."""
    assert "--forwarded-allow-ips" in _services()["api"]["command"]


def test_the_api_service_is_called_api():
    """Contrato con `docker/Caddyfile`, que reenvía a `api:8000` (#163): dentro
    de compose, el nombre del servicio es su dirección."""
    assert "api" in _services()


def test_the_api_reaches_the_agent_tunnel():
    """Contrato con el túnel inverso de #181, que escucha en 172.17.0.1:11434
    del host (`deployment/machine1/70-tunel.conf`).

    Para un contenedor, `127.0.0.1` es él mismo: el host se alcanza como
    `host.docker.internal`, y ese nombre sólo existe con `host-gateway`. Sin él,
    el agente daría «no pudo contactar» con la sesión abierta y el túnel bien.
    """
    api = _services()["api"]

    assert "host.docker.internal:host-gateway" in api.get("extra_hosts", [])
    assert api["environment"]["LLM_BACKEND"] == "ollama"
    assert api["environment"]["LLM_URL"].startswith("http://host.docker.internal:")


def test_the_history_lives_in_its_volume():
    """R7.6: lo que sostiene que el historial sobreviva a un despliegue.

    `up --build` RECREA el contenedor, y recrear pierde lo que no esté en un
    volumen (#163: el historial volvió a `total: 0`). Cualquiera de estas cosas
    se rompe sin un error: el despliegue arranca igual, con el historial vacío.

    Comprueba la configuración, no que los datos sobrevivan: eso se midió en
    #164, con `down` y `up --build`, y el CI no levanta contenedores.
    """
    compose = _compose()
    api = compose["services"]["api"]

    assert "historial:/app/var" in api.get("volumes", [])
    assert "historial" in compose.get("volumes", {})

    # Sin nombre fijo, compose lo saca de la carpeta: en un clon con otro nombre
    # el volumen sería otro, y el historial parecería borrado (#164).
    assert compose.get("name") == "clickbait"

    # Una ruta relativa se ancla en la raíz del repositorio, que en la imagen es
    # `/app`. Se lee el valor POR DEFECTO de la clase: el de `settings` lo cambia
    # `_isolated_history` en cada prueba.
    default_path = Settings.model_fields["history_db"].default
    assert PurePosixPath("/app", default_path).is_relative_to("/app/var")
    assert "HISTORY_DB" not in _environment_names(api)


# La variante para otra máquina (#251). Se SUMA a `compose.yaml` con `-f`, así
# que puede deshacer en silencio lo que vigilan las pruebas de arriba.


def test_the_local_variant_does_not_publish_the_api():
    """`test_the_api_publishes_no_port`, para la variante: unos `ports`
    suyos se sumarían a los de `compose.yaml`, y la API quedaría publicada."""
    assert "ports" not in _local_services().get("api", {})


def test_the_local_variant_does_not_publish_the_mcp():
    """`test_the_mcp_publishes_no_port`, para la variante, por el mismo
    motivo que la prueba de arriba."""
    assert "ports" not in _local_services().get("mcp", {})


def test_the_local_variant_does_not_change_where_the_signals_run():
    """El fallo de #164, otra vez posible: un `NLP_BACKEND` aquí manda sobre el
    de `compose.yaml`, servicio a servicio."""
    for name, service in _local_services().items():
        assert "NLP_BACKEND" not in _environment_names(service), name


def test_the_local_variant_replaces_the_ports_and_the_certificate():
    """Sin `!override`, compose SUMA los puertos: quedarían los de `compose.yaml`
    en todas las interfaces más los de `127.0.0.1`. Y mezcla los volúmenes por
    su ruta en el contenedor, así que el certificado de la máquina 1 se seguiría
    montando aunque aquí no se nombre. Medido con `docker compose config` al
    escribir la variante."""
    web = _local_services()["web"]

    assert isinstance(web["ports"], Replaced)
    assert all(port.startswith("127.0.0.1:") for port in web["ports"])
    assert isinstance(web["volumes"], Replaced)
    assert all("/certificados" not in volume for volume in web["volumes"])


# La variante con respuestas grabadas (#265), el plan B de la defensa. También
# se SUMA con `-f`, y además en la máquina 1, sobre el despliegue de verdad.


def _recorded_services() -> dict:
    return yaml.safe_load(COMPOSE_RECORDED.read_text(encoding="utf-8"))["services"]


def test_the_recorded_variant_only_changes_who_writes_the_assistant_text():
    """Lo único que cambia es el backend del asistente. Con ella delante, el
    despliegue tiene que seguir siendo el que vigilan las pruebas de arriba: la
    API sin puertos, las señales en local, el historial en su volumen. Exigir
    que no traiga nada más es lo que lo garantiza, sin repetirlas."""
    assert _recorded_services() == {"api": {"environment": {"LLM_BACKEND": "grabado"}}}


def test_the_recorded_variant_asks_for_a_backend_that_exists():
    """Un valor que los ajustes no aceptan no falla aquí, sino al arrancar: la
    API no levantaría, y con ella se caería también el análisis, en mitad de la
    defensa."""
    value = _recorded_services()["api"]["environment"]["LLM_BACKEND"]

    assert Settings(llm_backend=value).llm_backend == value
