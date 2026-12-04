# Arquitectura

> **Documento vivo.** Refleja el estado de **`v1.0.0`**, el código congelado el
> 21 de noviembre de 2026 en `79f029e`. Revisado entero en #173; §7, §10 y §12 otra vez en #193, al cerrar
> H5; y el 11 de octubre de 2026, para `v0.8`: §3, §6, §7, §10 y §12 llevan un
> diagrama **«Hoy, en `v0.8`»** —delante en las cuatro primeras, y al final en
> §12, que va en orden cronológico—, y los de antes se conservan. El 12 de
> octubre, §8 sumó el diagrama de capas del cliente, que pide la plantilla de la
> memoria (#251). El 10 de noviembre, §10 cambió el certificado autofirmado
> por el de HARICA (#213). Y el 22 de noviembre, para `v1.0`: §4, §10 y §12
> llevan un diagrama «Hoy, en `v1.0`», y §1, §3, §6 y §7, una nota. Y el 3 de
> diciembre, para `v1.1`, §12 lleva «Hoy, en `v1.1`»: el asistente en vivo, lo
> único que cambia. Para los requisitos,
> ver [`requisitos.md`](requisitos.md); para dónde vive cada cosa y con qué
> criterio, [`estructura.md`](estructura.md).
>
> **Lo punteado es el plano de H5, y se conserva.** Los elementos con borde o
> flecha discontinuos son el diseño declarado el 2026-09-23, después de rehacer
> el spike del agente en la A40 y antes de construirlo. Al cerrar el hito (#193)
> no se corrigieron: junto a cada uno hay otro con lo construido, en trazo
> continuo, y **en naranja lo que se desvió del plano**. Lo que salió distinto
> es tan informativo como lo que salió igual. Todo lo demás describe el sistema
> de hoy.
>
> **En verde, lo que el diagrama anterior de la sección no tenía.** Los «Hoy, en
> `v0.8`» marcan así lo que cambió desde el anterior —el de `v0.6` en §7, §10 y
> §12, y el del 4 de septiembre de 2026 en §3 y §6—, con la regla de #193: el
> anterior no se toca si quedó desfasado por un cambio posterior, y se corrige
> sólo si ya estaba mal al dibujarse. Los «Hoy, en `v1.0`», igual: lo que no
> tenía el de `v0.8`, o, en §4, el del 5 de septiembre de 2026. Y el «Hoy, en
> `v1.1`» de §12, lo que no tenía el de `v1.0`.
>
> **Formato.** Los diagramas de flujo van en **Mermaid**: GitHub los renderiza,
> viven junto al texto y se revisan en el diff de una pull request. Los dos SVG
> de **draw.io** son el UML de la Fase A y se conservan como material de la
> memoria. El criterio para elegir: si un diagrama necesita control fino de la
> disposición, o va en draw.io, o está diciendo dos cosas y hay que partirlo.
>
> Dos trampas al escribir Mermaid, encontradas al hacer estos diagramas:
> **`#` inicia un código de entidad** y se traga lo que venga detrás (escribir
> «issue 133», no «#133»), y **`;` termina la sentencia**, así que parte una
> etiqueta en dos y deja el diagrama sin renderizar.

## Visión general

El sistema es **un núcleo servido por dos fachadas**.

El **núcleo** —`analysis/`, `integrations/`, `core/`— sabe qué es el clickbait y
cómo se analiza un titular, y no sabe quién lo llama. Encima hay dos formas de
consumirlo:

- **El servidor MCP** (`backend/main.py`, FastMCP), que expone las herramientas a
  un cliente MCP: Claude Desktop y, desde H5, el agente de R13. El transporte es
  configurable (`stdio` o `streamable-http`).
- **La API REST** (`backend/api/`, FastAPI), que sirve a la SPA de Angular.

No es una encima de la otra: son **dos fachadas sobre el mismo núcleo**. Esa
decisión explica la asimetría del primer diagrama, que es lo que más se malinterpreta.

Desde H4 las dos fachadas y la web corren en **tres contenedores** en la máquina 1
([§10](#10--despliegue)), abiertos a internet sólo a través de Caddy
([§11](#11--el-camino-de-una-petición-en-despliegue)). Desde H5 hay un tercer
consumidor, **el agente** ([§12](#12--el-agente-conversacional-el-plano-y-lo-construido)),
que corre dentro del proceso de la API: habla con el núcleo **por MCP, como
cliente**, y con un modelo de lenguaje servido en la máquina 2, que se enciende
bajo demanda.

## 1 · Las dos fachadas: qué cruza la frontera MCP

```mermaid
flowchart LR
    subgraph directo["Importan el núcleo"]
        AN["POST /analyze"]
        HE["GET /health"]
    end
    subgraph protocolo["Pasan por el protocolo MCP"]
        TO["GET /tools"]
        EX["POST /tools/.../execute"]
    end

    MCP["Servidor MCP<br/>backend/main.py"]
    NUC["Núcleo<br/>analysis · integrations · core"]
    EXT["APIs externas<br/>NYT · Guardian · HuggingFace"]

    directo --> NUC
    protocolo --> MCP
    MCP --> NUC
    NUC --> EXT
```

*(Desde #235 las APIs externas son también GNews y NewsData.io. Y Hugging
Face sólo se llama por la vía remota, que desde #236 es de pago y ha dejado de
ser el defecto: producción analiza en local y sin red. El diagrama, del 4 de
septiembre de 2026, se deja como se dibujó.)*

*(Desde #267, Claude Desktop puede usar el mismo servidor MCP, por stdio y en
la máquina de quien lo usa, sin pasar por la API: es un consumidor más del
protocolo, como el agente. Se instala con la guía de
[`ejecucion.md`](ejecucion.md#desde-claude-desktop).)*

**`/analyze` y `/health` importan el núcleo.** Dar el rodeo por el protocolo
significaría serializar a JSON, volver a parsear y acabar **en la misma
función**. `/health` reutiliza el mismo `check_health` que la tool MCP, así que
las dos no pueden divergir.

**`/tools` y `/execute` sí necesitan el protocolo**, y no por elegancia: enumerar
las herramientas conectadas en tiempo de ejecución no se puede hacer importando
módulos. Es lo que exige R5.8.

La consecuencia a tener presente en H4: si algún día el NLP se separa en su
propio contenedor, `/analyze` deja de poder importar y hay que reescribirlo sobre
MCP. Es el único cambio de lógica base que ya sabemos que existe.

## 2 · Quién toca el historial

```mermaid
flowchart LR
    AN["POST /analyze"] -->|"escribe: un análisis"| DB[("SQLite<br/>var/history.db")]
    EX["POST /tools/.../execute"] -->|"escribe: una herramienta"| DB
    HI["GET /history"] -->|"lee, filtra y pagina"| DB
```

Se guardan **análisis, no invocaciones**: un `POST /analyze` es UNA entrada, no
cinco. La traza de invocaciones ya vive en los logs.

## 3 · Secuencia de `POST /analyze`

### Hoy, en `v0.8`

*(Sigue valiendo en `v1.0`: comprobado el 22 de noviembre de 2026 sobre `79f029e`. Desde `v0.8.0`, el orquestador sólo cambió en cómo registra el precalentado (#305).)*

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA
    participant API as FastAPI
    participant ORQ as orchestrator
    participant FAC as nlp/factory
    participant S as Señales
    participant H as Historial

    SPA->>API: POST /analyze (headline, content?)
    API->>ORQ: analyze(request)
    rect rgba(43, 138, 62, 0.15)
        ORQ->>ORQ: detecta el idioma del titular<br/>y el del cuerpo, si lo hay
    end
    loop por cada señal, en _run_signals
        rect rgba(43, 138, 62, 0.15)
            ORQ->>FAC: ¿analiza el idioma del titular?
            FAC-->>ORQ: si no, el motivo · not_applicable
        end
        ORQ->>ORQ: si necesita cuerpo y no lo hay<br/>· not_applicable
        rect rgba(43, 138, 62, 0.15)
            ORQ->>FAC: si lo lee, ¿compara un cuerpo<br/>en ese idioma?
            FAC-->>ORQ: si no, el motivo · not_applicable
        end
    end
    ORQ->>S: gather(..., return_exceptions=True)
    rect rgba(43, 138, 62, 0.15)
        Note over ORQ,S: cada señal, con el modelo<br/>y el umbral de su idioma
    end
    S-->>ORQ: resultados Y excepciones, en orden de entrada
    ORQ->>ORQ: agrupa por dimensión
    rect rgba(43, 138, 62, 0.15)
        ORQ->>ORQ: el engaño desempata una forma dividida<br/>y, contra una forma unánime en no, ambiguous
        ORQ-->>API: AnalyzeResponse, con language
    end
    API->>H: record(payload completo)
    rect rgba(43, 138, 62, 0.15)
        H-->>API: el id, o null<br/>si la escritura falla
        API-->>SPA: AnalyzeResult,<br/>con el id y el análisis
    end
    Note over SPA,API: 200 aunque alguna señal falle
```

**Lo primero es el idioma** (#229, #230). `analyze()` detecta el del titular
y, si hay cuerpo, el del cuerpo, con `core/idioma.py`, que cuenta palabras
funcionales; y la puerta está en `_run_signals`, señal a señal: una señal que
no analiza el idioma del titular queda en `not_applicable` con el motivo que da
la factoría, y la incoherencia, además, si el cuerpo está en un idioma que no
compara. Las que pasan se ejecutan con el modelo y el umbral de ese idioma. Un
titular que no está en inglés ni en español sale como `und`: las cinco señales
en `not_applicable` y el veredicto, `no_data`.

**Los motivos son de dos clases** (#233): una decisión —el léxico no se aplica
en español, porque sus listas son inglesas— y una medida —la incoherencia en
español no cumplió su regla—. La primera cierra también la configuración; la
segunda sólo pone la frase, y un modelo configurado en `NLP_MODELS_ES` se sigue
ejecutando, como experimento.

**`return_exceptions=True` es lo que aísla los fallos.** En vez de propagar la
primera excepción, `gather` la devuelve dentro de la lista, en la posición que le
toca; ahí se traduce a una señal en estado `error` y la respuesta sigue siendo un
200 con lo que sí se pudo calcular. Perder tres análisis correctos porque el
cuarto dio timeout sería el error de verdad.

**El orden se conserva.** `gather` devuelve en orden de entrada, no de
finalización, así que la interfaz pinta las tarjetas siempre igual.

**El veredicto no sale de contar señales**, sino de agrupar por dimensión y
aplicar una jerarquía explícita: el engaño desempata una forma dividida, pero no
contradice a una forma unánime, y entonces el veredicto es `ambiguous`. Hasta
#124 el engaño mandaba siempre, con este argumento: un titular sobrio cuyo cuerpo
no cumple lo prometido tiene tres señales diciendo «no» y una diciendo «sí», y la
correcta es la cuarta. Medido en Webis-17, ése era justo el caso en que la cuarta
menos acierta (13 %, frente al 68 % con la forma dividida). *(El diagrama del 4
de septiembre, debajo, de antes de #124, sigue diciendo que «el engaño manda
sobre la forma»: se deja como se dibujó, por la regla de los diagramas
desfasados.)*

### Como se dibujó (4 sep 2026)

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA
    participant API as FastAPI
    participant ORQ as orchestrator.analyze
    participant S as Señales
    participant H as Historial

    SPA->>API: POST /analyze (headline, content?)
    API->>ORQ: analyze(request)
    ORQ->>ORQ: aparta las que necesitan cuerpo si no hay
    ORQ->>S: gather(..., return_exceptions=True)
    S-->>ORQ: resultados Y excepciones, en orden de entrada
    ORQ->>ORQ: agrupa por dimensión · el engaño manda sobre la forma
    ORQ-->>API: AnalyzeResponse
    API->>H: record(payload completo)
    H-->>API: id — que hoy se descarta (issue 133)
    API-->>SPA: 200 aunque alguna señal falle
```

*Desfasado, y se deja como se dibujó: el engaño ya no manda siempre
(#124), el id ya no se descarta —se devuelve desde #133, del día siguiente—, y
le falta el idioma de `v0.8`.*

## 4 · Secuencia de `POST /tools/.../execute`

### Hoy, en `v1.0`

```mermaid
sequenceDiagram
    autonumber
    participant C as Cliente
    participant API as FastAPI
    participant TR as api/execute · traduce
    participant EX as core/mcp/tools · mecanismo
    participant M as Servidor MCP
    participant H as Historial

    C->>API: POST a la ruta de ejecución
    API->>TR: execute_tool(nombre, argumentos)
    TR->>EX: execute_tool(nombre, argumentos, servers, timeout)

    loop por cada servidor de mcp_servers
        EX->>M: handshake y list_tools
        alt no responde
            rect rgba(43, 138, 62, 0.15)
                M--xEX: error de conexión
                Note over EX,M: se anota y se sigue con el siguiente
            end
        else no tiene la herramienta
            M-->>EX: no está, pasa al siguiente
        else la tiene
            EX->>EX: valida los argumentos contra su inputSchema
            EX->>M: call_tool(nombre, argumentos)
            M-->>EX: CallToolResult
            rect rgba(43, 138, 62, 0.15)
                EX->>EX: de un fallo, sólo la frase<br/>que redactó la herramienta
            end
        end
    end

    Note over EX,M: todo va dentro de un asyncio.timeout<br/>que acota la operación ENTERA, no sólo call_tool

    EX-->>TR: Invocation, o ToolNotFound / ServerUnavailable /<br/>InvalidArguments / ToolTimeout
    TR-->>API: ExecuteResponse con status ok o error,<br/>y sus argumentos
    rect rgba(43, 138, 62, 0.15)
        API->>H: guarda la respuesta entera,<br/>con los argumentos
    end
    API-->>C: 200, o 404 / 503 / 422 / 504 según la excepción
```

*En verde, lo que no tenía el del 5 de septiembre de 2026. Un servidor MCP que
no responde ya no corta la búsqueda: se anota y se sigue, y si la herramienta
no estaba en los que respondieron, sale `ServerUnavailable` y la API da un 503
(R1.8, #292); hasta entonces era un 500 en texto plano. La respuesta lleva los
argumentos con que se ejecutó, y el historial la guarda entera (R9.2, #292). Y
del texto de un fallo sólo se publica la frase que redactó la herramienta; lo
demás, como el error de Pydantic que FastMCP genera fuera de ella, sale como
«no previsto», y entero sólo en el registro (R12.7, #292 y #301). El 422 tiene
la forma de FastAPI, la que publica el contrato, desde #305.*

**El mecanismo y su traducción están separados** desde la issue 137. `core/mcp/tools.py`
localiza, valida e invoca sin saber que existe HTTP; `api/execute.py` convierte lo
que devuelve en un código de estado. El motivo no es estética: el agente de R13
necesita ese mecanismo y no puede importar de una fachada sin que falle
`tests/test_arquitectura.py`.

Esa frontera explica la última pareja de flechas. Lo que sube del mecanismo son
**excepciones o un resultado**, no códigos: una excepción interrumpe, un
resultado fallido es una respuesta. Por eso el 200 con `status: error` viaja
dentro de `Invocation` y los otros cuatro no.

**La validación ocurre antes de invocar** (R4.5). Si se dejara a MCP, un argumento
mal escrito llegaría como fallo de ejecución y sería indistinguible de un análisis
que salió mal; validando aquí, la API responde 422 diciendo qué campo falla.

**Cinco salidas, cinco significados distintos.** El 200 con `status: error`
dice «la herramienta se ejecutó y falló»: la petición era correcta. El 504 es su
propia categoría porque **la herramienta pudo terminar bien al otro lado** — lo
que falló es la espera, y decir «el análisis falló» sería mentir. Y el 503
dice que un servidor no respondió y la herramienta podía estar en él: no se
sabe si existe, así que no es un 404.

**Hay dos timeouts y hacen falta los dos.** El de `httpx` mide inactividad entre
bytes; el `asyncio.timeout` acota la duración. Hasta el arreglo de la issue 113,
sólo estaba el primero y una herramienta lenta **no fallaba, se colgaba**.

### Como se dibujó (5 sep 2026)

*(Lo que ha quedado viejo: un servidor que no respondía cortaba la búsqueda y
daba un 500; la respuesta no llevaba sus argumentos; y el texto de un fallo
salía tal cual llegaba.)*

```mermaid
sequenceDiagram
    autonumber
    participant C as Cliente
    participant API as FastAPI
    participant TR as api/execute · traduce
    participant EX as core/mcp/tools · mecanismo
    participant M as Servidor MCP

    C->>API: POST a la ruta de ejecución
    API->>TR: execute_tool(nombre, argumentos)
    TR->>EX: execute_tool(nombre, argumentos, servers, timeout)

    loop por cada servidor de mcp_servers
        EX->>M: handshake y list_tools
        alt no tiene la herramienta
            M-->>EX: no está, pasa al siguiente
        else la tiene
            EX->>EX: valida los argumentos contra su inputSchema
            EX->>M: call_tool(nombre, argumentos)
            M-->>EX: CallToolResult
        end
    end

    Note over EX,M: todo va dentro de un asyncio.timeout<br/>que acota la operación ENTERA, no sólo call_tool

    EX-->>TR: Invocation, o ToolNotFound / InvalidArguments / ToolTimeout
    TR-->>API: ExecuteResponse con status ok o error
    API-->>C: 200, o 404 / 422 / 504 según la excepción
```

## 5 · El historial: escritura y lectura

```mermaid
flowchart TD
    subgraph W["Escritura — record()"]
        W1["INSERT en history"] --> W2["poda por cantidad"] --> W3["poda por antigüedad"] --> W4["un solo commit, un solo fsync"]
    end

    subgraph R["Lectura — query()"]
        R1["arma el WHERE con los filtros"] --> R2["COUNT con el MISMO WHERE"] --> R3["SELECT columnas nombradas<br/>ORDER BY id DESC, LIMIT y OFFSET"] --> R4["deserializa el payload"]
    end
```

**La poda va dentro de la transacción del `INSERT`**, y eso es lo que la hace
prácticamente gratis: una escritura ya paga un `fsync`, y las dos sentencias de
poda viajan en ese mismo commit. Se descartaron las alternativas: podar de forma
programada exige un proceso vivo, y podar al leer convierte una consulta en una
operación destructiva.

**El `COUNT` lleva el mismo `WHERE` que la consulta.** Con filtros aplicados, el
total tiene que ser el de lo filtrado, o la interfaz pintaría «1-3 de 500» sobre
una lista de tres.

**Las columnas se nombran en vez de usar `SELECT *`.** No es repetición inútil:
como la capa de arriba construye el modelo con `HistoryEntry(**fila)`, con el
asterisco sería la forma de la tabla la que decidiría la del contrato — y
renombrar una columna dejaría su campo a `None` sin un solo error.

## 6 · El dominio del análisis

### Hoy, en `v0.8`

*(Sigue valiendo en `v1.0`: comprobado el 22 de noviembre de 2026 sobre `79f029e`. `AnalyzeResponse` y `SignalResult` no han cambiado; lo nuevo del contrato está fuera del análisis: `arguments` en `ExecuteResponse` (§4) y `recording` en `AgentInfo` (§12).)*

```mermaid
classDiagram
    direction TB

    class AnalyzeResponse {
        +headline: str
        +content: str
        +language: en · es · und
        +signals: SignalResult
        +dimensions: DimensionVerdict
        +verdict: OverallVerdict
    }

    class SignalResult {
        +name: str
        +label: str
        +status: SignalStatus
        +dimension: Dimension
        +type: SignalType
        +is_clickbait: bool
        +data: dict
        +detail: str
    }

    class DimensionVerdict {
        +dimension: Dimension
        +is_clickbait: bool
        +contributing: str
    }

    class FichaModelo {
        +signal: str
        +language: en · es
        +model_id: str
        +revision: str
        +name: str
        +task: str
        +type: str
        +dimension: str
        +limitations: str
        +backend: str
    }

    AnalyzeResponse "1" *-- "5" SignalResult
    AnalyzeResponse "1" *-- "0..2" DimensionVerdict
    SignalResult ..> FichaModelo : de la ficha de su idioma

    note for AnalyzeResponse "Otro idioma: und, todas en not_applicable<br/>y verdict no_data."
    note for FichaModelo "Una por señal e idioma. revision: el commit<br/>de los pesos en el Hub, nulo en el léxico y el lineal."
    note for DimensionVerdict "is_clickbait nulo es DISCREPANCIA entre señales.<br/>El tono no vota: nunca tiene dimensión."
```

*Nuevo respecto al del 4 de septiembre, debajo: el idioma del titular en
`AnalyzeResponse` (#229), el `label` de cada señal (#133), y en la ficha el
idioma (#230), la revisión de los pesos (#234), la tarea y la vía. Hay una
ficha por señal e idioma: la tarjeta de una señal se rotula con la del idioma
del titular, y la de una que no lo analiza, con la inglesa. Un diagrama de
clases no colorea campos sueltos, así que aquí no hay verde.*

**Las señales son una lista de objetos con la misma forma**, no un objeto con un
campo por señal. Así la interfaz itera y pinta tarjetas sin conocerlas de
antemano: añadir una quinta señal no obliga a tocar Angular.

**El estado va por señal, no global.** Un único `status` cubre dos situaciones que
desde la respuesta son la misma —esa señal no tiene resultado pero las demás sí—:
que no se pueda aplicar (`not_applicable`: falta el cuerpo o, desde `v0.8`, la
señal no analiza ese idioma) y que la ejecución falle (`error`).

**`is_clickbait` nulo en una dimensión es el resultado**, no un hueco: significa
que dos señales fiables no coincidieron. No se promedia ni se resuelve por mayoría.

**`data` no tiene tipo, y es deliberado**: es el JSON crudo de la herramienta, sin
aplanar, porque es lo que alimenta las tarjetas de explicabilidad. El precio lo
paga quien lo consume, que tiene que declarar por su cuenta qué espera — y de ahí
salieron los tres huecos de contrato de la issue 133.

### Como se dibujó (4 sep 2026)

```mermaid
classDiagram
    direction LR

    class AnalyzeResponse {
        +headline: str
        +content: str
        +signals: SignalResult
        +dimensions: DimensionVerdict
        +verdict: OverallVerdict
    }

    class SignalResult {
        +name: str
        +status: SignalStatus
        +dimension: Dimension
        +type: SignalType
        +is_clickbait: bool
        +data: dict
        +detail: str
    }

    class DimensionVerdict {
        +dimension: Dimension
        +is_clickbait: bool
        +contributing: str
    }

    class FichaModelo {
        +signal: str
        +model_id: str
        +name: str
        +type: str
        +dimension: str
        +limitations: str
    }

    AnalyzeResponse "1" *-- "5" SignalResult
    AnalyzeResponse "1" *-- "0..2" DimensionVerdict
    SignalResult ..> FichaModelo : dimension y type se leen de la ficha

    note for SignalResult "data es un diccionario LIBRE. Ningun tipo lo vigila, y de ahi salen los tres huecos de la issue 133."
    note for DimensionVerdict "is_clickbait nulo significa DISCREPANCIA entre senales. Es el resultado, no un hueco."
```

*Corregido el 11 de octubre de 2026 en lo único que estaba mal al
dibujarse: decía de 0 a 3 dimensiones con veredicto, y el tono ya no votaba
entonces (`verdict=lambda d: None` en el orquestador de ese día). Lo demás
queda desfasado y se deja: le falta `label`, que llegó al día siguiente con
#133, y el idioma y la revisión de `v0.8`.*

## 7 · Capas y dirección de dependencias

### Hoy, en `v0.8`

*(Sigue valiendo en `v1.0`: comprobado el 22 de noviembre de 2026 sobre `79f029e`. `spikes/imports_entre_capas.py` da los mismos 21 pares de capas que sobre `v0.8.0`, ninguno sin camino en el dibujo. Lo nuevo vive dentro de capas que ya estaban: `grabado.py` en `integrations/llm/` y el prompt `06-dato` en `agent/prompts/`.)*

```mermaid
flowchart TD
    FACH["Fachadas<br/>api/ · main.py<br/>saben que sirven a alguien"]
    AGT["agent/<br/>el bucle, la traza y los prompts<br/>conoce el dominio sólo por el prompt"]
    ANA["analysis/<br/>domain · orchestrator<br/>qué es el clickbait"]
    INT["integrations/<br/>nlp · nyt · guardian<br/>gnews · newsdata · weather"]
    LLM["integrations/llm/<br/>interfaz · Ollama · factoría · ficha"]
    CORE["core/<br/>BaseAPI · ToolResult · mcp<br/>errores · idioma · logging"]
    CONF["config/<br/>settings"]
    EVAL["evaluation/<br/>entrenar y medir, no se sirve"]

    FACH --> ANA --> INT --> CORE --> CONF
    FACH -->|"api/ monta Configuracion y lo lanza"| AGT
    FACH -->|"api/ pide el backend y la ficha a la factoría"| LLM
    AGT -->|"cliente MCP y errores"| CORE
    AGT -->|"sólo la interfaz, base.py"| LLM
    LLM --> CORE
    LLM -->|"sólo factory.py"| CONF
    CORE -->|"sólo health.py, con tool_meta de metadata.py"| INT
    EVAL -->|"eval_veredicto y eval_ta1c<br/>pasan los corpus por el análisis"| ANA

    classDef nuevo stroke:#2b8a3e,stroke-width:3px
    class INT,CORE nuevo
    linkStyle 11 stroke:#2b8a3e,stroke-width:3px
```

*En verde, lo que el de `v0.6` no tenía: dos integraciones, `gnews/` y
`newsdata/` (#235), con el patrón de siempre, `tool.py` y `client.py`;
`core/idioma.py`, el detector de idioma (#229), que importan `analysis/`,
`integrations/nlp/` y `api/`; y la flecha de `evaluation/`, que ahora va a
`analysis/`: `eval_veredicto` (#124) y `eval_ta1c` (#229) pasan los corpus por
el análisis entero. Su camino cubre también lo que `evaluation/` importa de
`integrations/`, `core/` y `config/`, así que la flecha a `integrations/` del
de `v0.6` sobra. Con ella, cada import real entre capas sigue cubierto por un
camino del dibujo (comprobado con `spikes/imports_entre_capas.py` el 11 de
octubre de 2026).*

### En `v0.6` (30 sep 2026)

```mermaid
flowchart TD
    FACH["Fachadas<br/>api/ · main.py<br/>saben que sirven a alguien"]
    AGT["agent/<br/>el bucle, la traza y los prompts<br/>conoce el dominio sólo por el prompt"]
    ANA["analysis/<br/>domain · orchestrator<br/>qué es el clickbait"]
    INT["integrations/<br/>nlp · nyt · guardian · weather"]
    LLM["integrations/llm/<br/>interfaz · Ollama · factoría · ficha"]
    CORE["core/<br/>BaseAPI · ToolResult · mcp · errores · logging"]
    CONF["config/<br/>settings"]
    EVAL["evaluation/<br/>entrenar y medir, no se sirve"]

    FACH --> ANA --> INT --> CORE --> CONF
    FACH -->|"api/ monta Configuracion y lo lanza"| AGT
    FACH -->|"api/ pide el backend y la ficha a la factoría"| LLM
    AGT -->|"cliente MCP y errores"| CORE
    AGT -->|"sólo la interfaz, base.py"| LLM
    LLM --> CORE
    LLM -->|"sólo factory.py"| CONF
    CORE -->|"sólo health.py, con tool_meta de metadata.py"| INT
    EVAL --> INT

    linkStyle 5 stroke:#d9822b,stroke-width:3px
```

*En naranja, lo que el plano de debajo no tenía. Y falta una flecha que él sí
dibujaba: la del agente a `analysis/`.*

*Las dos últimas flechas tampoco estaban en el plano, pero no son de H5: ya
existían cuando se dibujó, y salieron al recorrer los imports de `backend/` en
#193. `evaluation/` son los guiones de entrenar y medir, que no se sirven. Y la
única flecha hacia arriba es la de `core/` a `integrations/`: `core/health.py`
se registra como herramienta MCP y declara su categoría con `tool_meta`, de
`integrations/metadata.py`, desde #99. Es la tensión 3 de
[`estructura.md`](estructura.md): `metadata.py` no envuelve nada, y encajaría
mejor en `core/`. Con ellas, cada import real entre capas
queda cubierto por un camino del dibujo.*

### El plano del 23 sep 2026

```mermaid
flowchart TD
    FACH["Fachadas<br/>api/ · main.py<br/>saben que sirven a alguien"]
    AGT["agent/<br/>el bucle y el prompt<br/>conoce el dominio"]
    ANA["analysis/<br/>domain · orchestrator<br/>qué es el clickbait"]
    INT["integrations/<br/>nlp · nyt · guardian · weather"]
    LLM["integrations/llm/<br/>cliente de Ollama"]
    CORE["core/<br/>BaseAPI · ToolResult · mcp · logging"]
    CONF["config/<br/>settings"]

    FACH --> ANA --> INT --> CORE --> CONF
    FACH -.-> AGT
    AGT -.-> ANA
    AGT -.->|"cliente MCP"| CORE
    AGT -.-> LLM
    LLM -.-> CORE

    classDef plan stroke-dasharray: 5 5
    class AGT,LLM plan
```

**Lo punteado es H5.** `agent/` va de primer nivel, hermano de `analysis/`,
porque **conoce el dominio** —el prompt codifica qué es cada señal— y por eso no
puede ir en `core/`; y no envuelve nada externo, así que tampoco es una
integración. El cliente de Ollama sí lo es, y por eso va a `integrations/llm/`,
con cliente y factoría como `nlp/`.

**Qué cambió al construirlo** (#193). Los dos sitios se mantuvieron; cambiaron
dos flechas:

- **El agente no importa `analysis/`.** Conoce el dominio sólo por el prompt,
  que dice qué es cada señal, y lo que necesita del análisis lo pide por MCP,
  como cualquier otra herramienta. La flecha a `analysis/` es de la API: al
  publicar la traza, le pone a cada paso de señal su `SignalResult` con
  `senal_de` (issue 191), porque calcularlo en la pantalla habría sido una
  segunda copia de la regla de voto.
- **Quien cablea el agente es la API**, en `api/chat.py`: monta la
  `Configuracion` con los ajustes y pide el backend a la factoría de
  `integrations/llm/`, que usan también `POST /chat` y `GET /agent` para saber
  si el modelo está y publicar su ficha (issue 189). El agente sólo ve la
  interfaz, `LLMBackend`: ni sabe qué servidor hay detrás ni lee la
  configuración —está en la regla de abajo con **ningún** módulo exceptuado—.

### Las reglas que no se dibujan

La regla que el agente tiene que respetar es la primera de abajo: **habla con las
herramientas por MCP, importando `core/mcp/`, nunca a través de `api/`**. No hace
falta tocar el test para que lo vigile: su lista es de excepciones, y `agent/`
no está en ella.

Las flechas son la **dirección permitida**, no cada import concreto. La regla que
sostiene el diseño es la inversa, y no se dibuja porque no existe:

- **Ninguna capa del núcleo importa de las fachadas.** Verificado sobre **todo
  `backend/` salvo `api/` y `main.py`**: 52 módulos, cero coincidencias de
  `backend.api`. La lista se invirtió en la issue 137 —antes enumeraba
  `analysis`, `integrations` y `core`—, porque enumerar deja fuera en silencio a
  cualquier paquete nuevo, y `backend/agent/` llega con R13 siendo justo el caso
  donde reutilizar `api/` tienta.
- **Los detectores no conocen la configuración.** `lexical`, `linear`,
  `incoherence` y `dedicated` no importan `settings`; sólo lo hacen `remote.py`
  (`client.py` hasta la issue 108), que necesita el token, y `factory.py`, cuyo
  trabajo es leer configuración. Eso
  es lo que permite probarlos sin montar nada, y lo que hay que preservar al
  parametrizar sus umbrales.

**Las dos las sostiene [`tests/test_arquitectura.py`](../tests/test_arquitectura.py).**
Parsea el árbol de cada módulo —no hace `grep`, así que un import comentado no lo
hace fallar— y recorre también los imports dentro de funciones, que es por donde
se esquivaría la regla sin querer. Al fallar nombra el fichero y el import
culpables.

Se comprobó **rompiendo las dos reglas a propósito** y verificando que fallan: un
test de arquitectura que pasa, pero que nadie ha visto fallar, no demuestra nada.

**Las dos reglas listan excepciones, no incluidos**, y por el mismo motivo: lo
nuevo queda cubierto sin tocar nada, y sacarlo obliga a editar la lista a mano —
que es la decisión consciente que se quiere forzar. Vale para meter `settings` en
un módulo de la capa NLP al parametrizar los umbrales (issue 93), y para añadir
un paquete que no debería hablar con las fachadas. *(En la issue 93 no hizo
falta: los detectores reciben el umbral de `factory.py`, como el modelo desde la
119, y la lista quedó igual.)*

La primera lleva además un `assert modulos` delante del recorrido: si la
travesía del árbol se rompiera, la prueba se convertiría en un `assert not []`
que pasa siempre.

## 8 · El frontend: sus capas y de dónde salen sus tipos

### Las capas del cliente

*Añadido el 12 de octubre de 2026 (#251): lo pide la plantilla de la memoria, y
hasta entonces esta sección sólo contaba de dónde salen los tipos.*

```mermaid
flowchart TD
    CAS["Cáscara · la raíz de app/<br/>App: cabecera y navegación<br/>app.routes: una ruta por pantalla, perezosa"]

    subgraph PAN["Pantallas · una carpeta por ruta"]
        %% Explícito a propósito: sin él, Mermaid 11.12 las apila en columna
        %% y hasta la 11.9 las pone en fila. Con él, en fila en todas.
        direction TB
        ANA["analisis/<br/>AnalisisPage"]
        ASI["asistente/<br/>AsistentePage<br/>conversacion"]
        HIS["historial/<br/>HistorialPage"]
        SIS["sistema/<br/>SistemaPage<br/>EsquemaForm · campos"]
    end

    subgraph COM["Compartido · sin ruta"]
        SEN["senales/<br/>ResultadoAnalisis · SenalCard<br/>TitularResaltado<br/>guardianes: datos · formas"]
        SAL["salud/<br/>IndicadorSalud"]
    end

    API["api/ · lo único que habla con el backend<br/>servicios: Analyze · History · Chat · Tools · Health<br/>models · schema.d.ts · errores"]
    BACK["API REST"]

    CAS -->|"loadComponent"| PAN
    CAS -->|"monta el indicador"| SAL
    CAS -->|"ChatService: ¿hay asistente?"| API
    PAN -->|"pinta, lee y nombra con"| SEN
    PAN -->|"servicios y tipos"| API
    SEN -->|"sólo tipos"| API
    SAL -->|"HealthService"| API
    API -.->|"HTTP, /api"| BACK
```

Cada caja es una carpeta de `frontend/src/app/` con sus clases y ficheros
principales. **Cada flecha continua es un import**: `A → B` quiere decir que A
usa piezas de B, así que marca de quién depende cada capa y no el camino de los
datos, que van al revés. Son la dirección permitida, como en §7. **La
discontinua es la única que no es un import**: la llamada por red a la API. Lo
que hace cada capa:

- **La cáscara** es lo que no pertenece a ninguna pantalla: la cabecera con la
  navegación, que pregunta una vez a `GET /agent` para enseñar la pestaña del
  asistente sólo si está configurado, y las rutas. Cada pantalla se descarga al
  visitarla (`loadComponent`), así que su flecha es un import perezoso.
- **Las pantallas**, una carpeta por ruta, con su componente, su estado en
  `signal()` —el proyecto es *zoneless*— y sus mensajes de error. `/analizar` y
  `/analisis/:id` son la misma ([§9](#9--volver-a-un-análisis-guardado)).
  **Ninguna importa de otra**, y por eso no hay flechas dentro de su caja.
- **Lo compartido** existe para que se cumpla eso. `senales/` pinta, lee y
  nombra un resultado del dominio para más de una pantalla (#190, #191), y
  `salud/` es el indicador de la cabecera (#147), que monta la cáscara. Ninguna
  de las dos tiene ruta.
- **`api/`** es lo único que habla con el backend: un servicio por familia de
  rutas, los tipos generados del contrato y lo que se lee del cuerpo de un error
  HTTP. No conoce el dominio. Llega a la API por `/api`, que en desarrollo
  reenvía `proxy.conf.json` y en despliegue Caddy
  ([§11](#11--el-camino-de-una-petición-en-despliegue)). De dónde salen sus
  tipos, en el diagrama de abajo.

Cada import entre carpetas queda cubierto por un camino del dibujo, y ninguna
flecha sobra: 16 pares de carpetas, todos con camino, y ninguna pantalla que
importe de otra (`spikes/imports_cliente.py`, 12 de octubre de 2026). Qué va en
cada carpeta, y con qué criterio, en [`estructura.md`](estructura.md).

### De dónde salen sus tipos

Es la única cadena del sistema que **cruza dos lenguajes y un paso de
compilación**, así que no se ve entera en ningún fichero.

```mermaid
flowchart LR
    subgraph py["Backend · Python"]
        SCH["schemas.py<br/>(Pydantic)"] --> OA["/openapi.json"]
    end

    OA -->|"npm run gen:api"| SD["schema.d.ts<br/>generado y COMMITEADO"]

    subgraph ts["Frontend · TypeScript"]
        SD --> MOD["models.ts"]
        MOD -->|"de paths: lo que cruza la red"| SRV["servicios<br/>analyze · tools · history"]
        MOD -->|"de components: las piezas"| PZ["piezas<br/>SignalResult · ToolInfo"]
        SRV --> PAN["pantallas"]
        PZ --> PAN
        PAN --> GU["guardianes<br/>datos · formas · campos"]
    end
```

Cuatro cosas que el dibujo hace visibles:

- **`schema.d.ts` se genera y se commitea.** Podría regenerarse al construir,
  pero entonces un cambio de contrato no aparecería en ningún diff. Commiteado,
  la PR que cambia el backend enseña qué tipos cambian en el frontend.
- **El CI lo regenera y falla si difiere.** Es lo único que impide que el
  frontend compile contra un contrato viejo, y saltó de verdad al cambiar
  `ToolModelCard` en #128.
- **La bifurcación de `models.ts` no es de estilo.** Lo que cruza la red se toma
  de `paths`, porque `http.post<T>()` no comprueba nada: es una afirmación, y
  eligiendo `T` a mano de `components` la afirmación deja de estar atada a la
  ruta. Pasó en #133 —el backend empezó a devolver un sobre y el frontend siguió
  compilando— y por eso la regla es dura. Las piezas de dentro sí vienen de
  `components`: son formas con nombre propio que se pasan a un componente.
- **Los guardianes son la frontera de lo no tipado.** El `data` de una señal, el
  `payload` del historial y el `input_schema` de una herramienta son
  diccionarios libres en el contrato **a propósito**, para que quepa lo que aún
  no existe. Cada uno pasa por una función que comprueba y devuelve `null` si no
  encaja, y lo que no encaja **se enseña en crudo** en vez de desaparecer.

## 9 · Volver a un análisis guardado

`/analizar` y `/analisis/:id` son **la misma pantalla**. Lo único distinto es de
dónde sale el resultado, y eso lo dejó preparado #127 al hacer que el bloque de
resultados recibiera el análisis como estado en vez de calcularlo.

```mermaid
sequenceDiagram
    autonumber
    participant HI as Historial
    participant RO as Router
    participant PA as AnalisisPage
    participant API as Backend_API
    participant GU as comoAnalisis

    HI->>RO: /analisis/29
    RO->>PA: id como input()
    PA->>API: GET /history/29
    API-->>PA: HistoryEntry con su payload
    PA->>GU: comoAnalisis(payload)

    alt tiene forma de analisis
        GU-->>PA: AnalisisGuardado
        PA->>PA: pinta la MISMA vista
    else no la tiene
        GU-->>PA: null
        PA->>PA: lo dice, y el crudo queda en el historial
    end
```

Tres decisiones que el diagrama no puede enseñar solo:

- **El id llega como `input()`**, enlazado por `withComponentInputBinding()`. La
  carga va en un `effect` y no en el constructor porque ir de `/analisis/28` a
  `/analisis/29` **reutiliza el componente**: un `snapshot` leído al construir no
  se enteraría del cambio.
- **`comoAnalisis` devuelve tipos más anchos que el contrato**, y es deliberado.
  `required` describe lo que el backend produce HOY; el historial guarda lo de
  ayer. Hay filas sin `label` —anterior a #133— y con el veredicto en castellano
  —anterior a #134—. `AnalyzeResponse` es asignable a `AnalisisGuardado` y al
  revés no: esa asimetría es la que permite una sola vista para los dos orígenes.
- **El 404 de `GET /history/{id}` es normal, no excepcional.** La retención poda
  entradas, así que un enlace guardado deja de existir por funcionamiento
  corriente; por eso el código está declarado en el contrato desde #129 y la
  pantalla lo explica con esas palabras en vez de decir «no se pudo cargar».

## 10 · Despliegue

### Hoy, en `v1.0`

```mermaid
flowchart TB
    NAV["Navegador"]
    EXT["APIs de noticias<br/>NYT · Guardian · GNews · NewsData.io · weather.gov"]
    PER["Una persona<br/>abre la sesión de GPU"]

    subgraph M1["Máquina 1 · la aplicación · 15 GiB, sin GPU"]
        subgraph PUB["Publicado: 80, 443 y 443/udp"]
            WEB["web · Caddy 2.11.9<br/>la SPA en /srv · TLS · tope de 1 MB"]
        end
        subgraph RED["Red interna de compose · nada publicado"]
            API["api · uvicorn :8000<br/>--root-path /api · limitador<br/>5 señales y 5 modelos en local · 1,7 GiB"]
            MCP["mcp · FastMCP :8765<br/>streamable-http<br/>precalienta los modelos"]
            AGT["agente · backend/agent/<br/>dentro del proceso de la API<br/>o, con compose.grabado.yaml,<br/>con respuestas grabadas"]
        end
        TUN["172.17.0.1:11434<br/>boca del túnel<br/>escucha el usuario tunel"]
        CERT[("/etc/clickbait/tls<br/>certificado de HARICA<br/>a mano, hasta el 28 may 2027")]
        HIST[("volumen historial<br/>/app/var/history.db")]
    end

    subgraph M2["Máquina 2 · A40 de 46 GB · compartida · bajo demanda"]
        GS["gpu-sesion<br/>2 h como mucho<br/>lo suelta todo al salir"]
        OLL["Ollama 0.34.2<br/>qwen3.5:27b · num_ctx 16.384"]
    end

    NAV -->|HTTPS| WEB
    WEB -->|"/api/* sin el prefijo"| API
    API -->|"/tools y execute"| MCP
    API -->|"/health: NYT, Guardian y weather.gov"| EXT
    MCP -->|"herramientas de noticias, también en español"| EXT
    API --- HIST
    WEB --- CERT
    API -->|"POST /chat<br/>1 en marcha, 2 en cola"| AGT
    AGT -->|"descubrimiento y llamadas"| MCP
    AGT -->|"el chat, por host.docker.internal:11434"| TUN
    TUN -->|"túnel SSH inverso"| OLL
    PER --> GS
    GS -->|"arranca"| OLL
    GS -->|"abre el túnel hacia la 1"| TUN
    API -->|"GET /agent y POST /chat<br/>preguntan si el modelo está"| TUN

    classDef nuevo stroke:#2b8a3e,stroke-width:3px
    class WEB,MCP,AGT nuevo
```

*En verde, lo que el de `v0.8` no tenía. Caddy es la 2.11.9 (#260 y #280). El
servidor MCP precalienta sus modelos al arrancar, en un hilo y mientras ya
atiende (#267, #295): en la máquina 1, 17,6 s, a la vez que la API (17,0 s).
Y el plan B de la demostración (#265): con `compose.grabado.yaml`, el agente
de la API reproduce las respuestas que grabó el 27B, que van dentro de la
imagen, y no llama al modelo; las herramientas se ejecutan de verdad. Pasar a
ese modo, o volver, recrea sólo la API, en 13 o 14 s. La imagen ocupa 5,99 GB
y cada proceso del backend, unos 1,7 GiB residentes (medido al desplegar
`79f029e` el 21 de noviembre de 2026, `spikes/congelacion/despliegue.txt`).*

### En `v0.8` (11 oct 2026)

```mermaid
flowchart TB
    NAV["Navegador"]
    EXT["APIs de noticias<br/>NYT · Guardian · GNews · NewsData.io · weather.gov"]
    PER["Una persona<br/>abre la sesión de GPU"]

    subgraph M1["Máquina 1 · la aplicación · 15 GiB, sin GPU"]
        subgraph PUB["Publicado: 80, 443 y 443/udp"]
            WEB["web · Caddy 2.11.4<br/>la SPA en /srv · TLS · tope de 1 MB"]
        end
        subgraph RED["Red interna de compose · nada publicado"]
            API["api · uvicorn :8000<br/>--root-path /api · limitador<br/>5 señales y 5 modelos en local · 1,8 GiB"]
            MCP["mcp · FastMCP :8765<br/>streamable-http · los mismos modelos, al primer uso"]
            AGT["agente · backend/agent/<br/>dentro del proceso de la API"]
        end
        TUN["172.17.0.1:11434<br/>boca del túnel<br/>escucha el usuario tunel"]
        CERT[("/etc/clickbait/tls<br/>certificado de HARICA<br/>a mano, hasta el 28 may 2027")]
        HIST[("volumen historial<br/>/app/var/history.db")]
    end

    subgraph M2["Máquina 2 · A40 de 46 GB · compartida · bajo demanda"]
        GS["gpu-sesion<br/>2 h como mucho<br/>lo suelta todo al salir"]
        OLL["Ollama 0.34.2<br/>qwen3.5:27b · num_ctx 16.384"]
    end

    NAV -->|HTTPS| WEB
    WEB -->|"/api/* sin el prefijo"| API
    API -->|"/tools y execute"| MCP
    API -->|"/health: NYT, Guardian y weather.gov"| EXT
    MCP -->|"herramientas de noticias, también en español"| EXT
    API --- HIST
    WEB --- CERT
    API -->|"POST /chat<br/>1 en marcha, 2 en cola"| AGT
    AGT -->|"descubrimiento y llamadas"| MCP
    AGT -->|"el chat, por host.docker.internal:11434"| TUN
    TUN -->|"túnel SSH inverso"| OLL
    PER --> GS
    GS -->|"arranca"| OLL
    GS -->|"abre el túnel hacia la 1"| TUN
    API -->|"GET /agent y POST /chat<br/>preguntan si el modelo está"| TUN

    classDef nuevo stroke:#2b8a3e,stroke-width:3px
    class EXT,API,MCP,CERT nuevo
    linkStyle 3,4 stroke:#2b8a3e,stroke-width:3px
```

*En verde, lo que el de `v0.6` no tenía. GNews y NewsData.io, que llama el
MCP con las noticias en español (#235) y que `/health` no sondea: con la caché
de 30 s y dos procesos, gastaría las 100 peticiones diarias de GNews. Y los
modelos: cinco en local, dos más que en `v0.6` —la dedicada en español, BETO
afinado con TA1C (#242), y el tono en español (#233)—, horneados en la imagen
en la revisión que fija su ficha (#234). Cada proceso del backend ocupa unos
1,8 GiB residentes, casi todo páginas de los pesos, que se pueden compartir; la
imagen, 6,02 GB (medido el 10 de octubre de 2026 con
`spikes/memoria_maquina1.sh`). Y el certificado, de HARICA desde el 10 de
noviembre de 2026 (#213): no lo trajo ninguna versión, porque vive en la
máquina, en las mismas rutas que el autofirmado.*

### En `v0.6` (30 sep 2026)

```mermaid
flowchart TB
    NAV["Navegador"]
    EXT["APIs de noticias<br/>NYT · Guardian · weather.gov"]
    PER["Una persona<br/>abre la sesión de GPU"]

    subgraph M1["Máquina 1 · la aplicación · 15 GiB, sin GPU"]
        subgraph PUB["Publicado: 80, 443 y 443/udp"]
            WEB["web · Caddy 2.11.4<br/>la SPA en /srv · TLS · tope de 1 MB"]
        end
        subgraph RED["Red interna de compose · nada publicado"]
            API["api · uvicorn :8000<br/>--root-path /api · limitador<br/>5 señales, 3 modelos en local"]
            MCP["mcp · FastMCP :8765<br/>streamable-http"]
            AGT["agente · backend/agent/<br/>dentro del proceso de la API"]
        end
        TUN["172.17.0.1:11434<br/>boca del túnel<br/>escucha el usuario tunel"]
        CERT[("/etc/clickbait/tls<br/>certificado autofirmado")]
        HIST[("volumen historial<br/>/app/var/history.db")]
    end

    subgraph M2["Máquina 2 · A40 de 46 GB · compartida · bajo demanda"]
        GS["gpu-sesion<br/>2 h como mucho<br/>lo suelta todo al salir"]
        OLL["Ollama 0.34.2<br/>qwen3.5:27b · num_ctx 16.384"]
    end

    NAV -->|HTTPS| WEB
    WEB -->|"/api/* sin el prefijo"| API
    API -->|"/tools y execute"| MCP
    API -->|"/health"| EXT
    MCP -->|"herramientas de noticias"| EXT
    API --- HIST
    WEB --- CERT
    API -->|"POST /chat<br/>1 en marcha, 2 en cola"| AGT
    AGT -->|"descubrimiento y llamadas"| MCP
    AGT -->|"el chat, por host.docker.internal:11434"| TUN
    TUN -->|"túnel SSH inverso"| OLL
    PER --> GS
    GS -->|"arranca"| OLL
    GS -->|"abre el túnel hacia la 1"| TUN
    API -->|"GET /agent y POST /chat<br/>preguntan si el modelo está"| TUN

    classDef desvio stroke:#d9822b,stroke-width:3px
    class PER,GS,TUN desvio
    linkStyle 7,9,10,11,12,13,14 stroke:#d9822b,stroke-width:3px
```

*En naranja, lo que el plano de debajo no tenía o dejaba sin decidir. (El
certificado de éste y del plano es todavía el autofirmado de #165: se dejan
como se dibujaron, por la regla de los diagramas desfasados.)*

### El plano del 23 sep 2026

```mermaid
flowchart TB
    NAV["Navegador"]
    EXT["APIs de noticias<br/>NYT · Guardian · weather.gov"]

    subgraph M1["Máquina 1 · la aplicación · 15 GiB, sin GPU"]
        subgraph PUB["Publicado: 80, 443 y 443/udp"]
            WEB["web · Caddy 2.11.4<br/>la SPA en /srv · TLS · tope de 1 MB"]
        end
        subgraph RED["Red interna de compose · nada publicado"]
            API["api · uvicorn :8000<br/>--root-path /api · limitador<br/>5 señales, 3 modelos en local"]
            MCP["mcp · FastMCP :8765<br/>streamable-http"]
            AGT["agente · backend/agent/<br/>dentro del proceso de la API"]
        end
        CERT[("/etc/clickbait/tls<br/>certificado autofirmado")]
        HIST[("volumen historial<br/>/app/var/history.db")]
    end

    subgraph M2["Máquina 2 · A40 de 46 GB · compartida · bajo demanda"]
        OLL["Ollama 0.34.2<br/>qwen3.5:27b"]
    end

    NAV -->|HTTPS| WEB
    WEB -->|"/api/* sin el prefijo"| API
    API -->|"/tools y execute"| MCP
    API -->|"/health"| EXT
    MCP -->|"herramientas de noticias"| EXT
    API --- HIST
    WEB --- CERT
    API -.->|"POST /chat"| AGT
    AGT -.->|"descubrimiento y llamadas"| MCP
    AGT -.->|"cómo llega: sin decidir"| OLL

    classDef plan stroke-dasharray: 5 5
    class AGT,OLL plan
    style M2 stroke-dasharray: 5 5
```

**Lo punteado es H5**, y el despliegue tiene que seguir funcionando **sin ello**:
la máquina 2 se apaga cuando no se usa, así que el análisis no puede depender del
agente. Si no hay agente, la interfaz no ofrece el chat (R6.14).

**Qué cambió al construirlo** (#193): cómo llega la API a la A40, quién enciende
Ollama y dónde espera una conversación cuando la GPU está ocupada. Los tres
están en naranja arriba, y el porqué de cada uno, en los tres últimos párrafos
de la sección.

### Por qué está así

**Tres contenedores y dos imágenes.** `api` y `mcp` son **la misma imagen** con
otro comando (issue 162): los modelos van horneados en ella y el proceso arranca
con `HF_HUB_OFFLINE=1`, así que analizar un titular **no necesita red**. Lo único
que sale a internet son las APIs de noticias —y `/health`, que las sondea con una
caché de 30 s—.

**Sólo se publica Caddy.** `api` y `mcp` no tienen ningún puerto publicado, y no
es un detalle de limpieza: es lo que hace creíble la cabecera con la IP del
cliente, y con ella el límite de velocidad ([§11](#11--el-camino-de-una-petición-en-despliegue)).
Lo vigila `tests/test_compose.py`.

**El certificado vive fuera de la imagen y del repositorio**, en la máquina, y
Caddy lo lee de un directorio montado. Desde el 10 de noviembre de 2026 lo
emite HARICA, la única autoridad que autoriza el registro CAA de `urjc.es`, y a
mano (issue 213): no se renueva solo, lo tramita la universidad y caduca el
2027-05-28. Renovarlo es cambiar los ficheros y `caddy reload --force`: sin
`--force`, Caddy ve la misma configuración y sigue sirviendo el viejo sin
avisar. Hasta entonces fue un autofirmado, en las mismas rutas (issue 165).

**Sin `depends_on`, a propósito.** Con la API caída, la web sigue sirviendo la
aplicación y el indicador de salud explica el 502; con el MCP caído, se degradan
la pantalla de Sistema y el asistente, que llama por él a las herramientas, y el
análisis sigue, porque `/analyze` no pasa por él. Ningún servicio necesita a otro
para arrancar, y por eso R7.4 —«en el orden correcto»— se cumple sin orden:
`up --wait` los deja sanos a los tres.

**La máquina 1 no guarda ninguna llave de la 2.** La máquina 2 sólo acepta el
puerto 22, así que el único camino es SSH, y el túnel lo abre ella, hacia la 1,
como un usuario `tunel` que sólo puede escuchar en `172.17.0.1:11434` (issue
181). Esa dirección es la del puente de Docker: el contenedor de la API no
alcanza el `127.0.0.1` del host, y sí `host.docker.internal`, que `extra_hosts`
resuelve ahí. El túnel añade ~2 ms por petición, frente a los segundos de una
vuelta del modelo.

**Ollama no está nunca encendido sin una persona delante.** Lo arranca
`gpu-sesion` (en `despliegue/maquina2/`), que abre también el túnel y lo suelta
todo al salir —con 2 h como mucho, para el caso de una conexión que se corta sin
avisar—. La API sólo **detecta** si el modelo está: sin sesión, `GET /agent`
dice que el asistente está apagado y por qué, y la pantalla lo explica en vez de
ofrecer un formulario que fallaría (R6.14). El análisis no se entera.

**La cola es de la API, no de Ollama** (issue 189): una conversación en marcha,
dos esperando a la vista (`queued`), y un 503 con la cola llena. En Ollama la
espera sería invisible y se comería el `llm_timeout` de cada llamada, que cuenta
desde que se envía.

## 11 · El camino de una petición en despliegue

```mermaid
sequenceDiagram
    autonumber
    participant NAV as Navegador
    participant CAD as Caddy
    participant UVI as uvicorn
    participant LIM as limitador
    participant RUT as FastAPI
    participant ORQ as orchestrator

    NAV->>CAD: POST /api/analyze por HTTPS
    CAD->>CAD: cuerpo de más de 1 MB, 413 y no pasa
    CAD->>CAD: quita /api y sobrescribe X-Forwarded-For con la IP real
    CAD->>UVI: POST /analyze
    UVI->>UVI: --root-path lo VUELVE a poner, path = /api/analyze
    UVI->>UVI: --forwarded-allow-ips, client.host = la IP real
    UVI->>LIM: la petición, antes de enrutar
    LIM->>LIM: quita el prefijo, /analyze, grupo de las caras
    alt cupo agotado
        LIM-->>NAV: 429 con Retry-After y las cabeceras de CORS
    else cabe
        LIM->>RUT: Starlette quita /api al enrutar
        RUT->>ORQ: analyze(request)
        ORQ-->>RUT: cinco señales, con los modelos de la imagen
        RUT-->>NAV: 200
    end
```

Lo que este diagrama enseña y el código no, porque está repartido entre tres
ficheros de dos lenguajes distintos:

- **El prefijo `/api` viaja.** Caddy lo quita, uvicorn lo vuelve a poner en el
  `scope` y Starlette lo quita al enrutar. Un middleware corre **entre** lo
  segundo y lo tercero, así que lo ve: es el fallo que dejó el límite de
  velocidad sin efecto en la primera versión de la issue 169, con toda la suite
  en verde.
- **La IP del cliente son tres eslabones**: Caddy la escribe (sobrescribiendo, no
  añadiendo), uvicorn se fía de ella y la API no se publica. Si uno se suelta, el
  límite pasa a ser uno para todo internet.
- **Cada tope vive donde es más barato**: el tamaño del cuerpo, en Caddy (R12.5),
  para que lo rechazado no llegue a ocupar memoria en la API; el ritmo, en la API
  (R12.4), porque depende de la ruta y hay que probarlo en el CI.

## 12 · El agente conversacional: el plano y lo construido

El plano se declaró el 2026-09-23, antes de escribir una línea del agente, y se
contrastó con lo construido al cerrar H5 (#193). Va primero tal como se dibujó;
debajo, lo construido, qué se desvió y por qué, qué fue de lo que el plano
dejaba sin decidir y, al final, cómo está hoy, en `v1.1`.

### El plano (23 sep 2026)

**Esto es un plano, no el sistema.** Declarado el 2026-09-23 a partir de las
decisiones de H1 —`POST /chat` con sondeo, `backend/agent/`,
`integrations/llm/`— y de las medidas del spike rehecho en la A40 (PR 176). Se
contrastará con lo construido al cerrar H5.

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA · chat
    participant API as FastAPI
    participant TRA as trabajo en memoria
    participant AGT as agente
    participant MCP as servidor MCP
    participant LLM as Ollama en la A40

    Note over SPA,LLM: PLANO de H5, declarado el 2026-09-23. Se contrasta al cerrar el hito.
    SPA->>API: POST /chat
    API->>TRA: crea el trabajo
    API-->>SPA: 202 con el id del trabajo, al instante
    API->>AGT: lanza el agente sobre ese trabajo
    par el agente trabaja
        AGT->>MCP: list_tools
        MCP-->>AGT: el catálogo, unos 2.438 tokens hoy
        loop como mucho 6 vueltas
            AGT->>LLM: mensajes, catálogo y prompt versionado, con num_ctx explícito
            alt el modelo pide herramientas
                LLM-->>AGT: llamadas a herramientas
                AGT->>MCP: call_tool
                MCP-->>AGT: resultado estructurado
                AGT->>TRA: anota la llamada y su resultado en la traza
                Note over AGT,LLM: y el resultado vuelve al modelo en la vuelta siguiente
            else el modelo responde
                LLM-->>AGT: el texto final
                AGT->>TRA: guarda la respuesta y da el trabajo por terminado
            end
        end
    and la SPA sondea mientras tanto
        loop hasta que el trabajo termine
            SPA->>API: GET /chat/id
            API->>TRA: lee el estado y la traza
            API-->>SPA: estado, traza y resultado de cada herramienta
        end
    end
    Note over SPA,TRA: las tarjetas se pintan con el JSON de la traza, no con el texto del modelo
```

**Lo decidido, y de dónde sale:**

- **Asíncrono**: `POST /chat` devuelve un id y la SPA sondea. Un bucle completo
  con el 27B tarda **13–36 s**, y la máquina 2 se arranca bajo demanda. SSE se
  descartó porque dejaría el único endpoint fuera del contrato generado.
- **Los trabajos, en memoria del proceso**: el backend va con un solo worker
  desde la issue 125, porque cada proceso carga sus propios modelos.
- **El resultado estructurado va a dos sitios**: de vuelta al modelo, como
  mensaje de rol `tool` en la vuelta siguiente, para que pueda narrarlo; y a la
  **traza del trabajo**, que es lo que lee la SPA. Las tarjetas salen de la
  traza (R13.3, R6.13), así que **el veredicto nunca pasa por el texto del
  modelo** (R13.4) — que es justo donde el spike vio al modelo inventarse
  detalles.
- **La SPA sondea mientras el agente trabaja**, no cuando termina: la traza crece
  entre sondeo y sondeo, y por eso es «acumulada». Cada herramienta que acaba se
  puede enseñar antes de que el modelo haya escrito una palabra.
- **`qwen3.5:27b` con el prompt `04-preciso` o `03-estricto`**. El 2B es cinco
  veces más rápido, pero **se inventa detalles que una criba automática no ve**:
  0 marcas y 2 errores de 2 con el mismo prompt.
- **`num_ctx` explícito, nunca el valor por defecto.** El catálogo cuesta 2.438
  tokens contados por el propio modelo, y con 2048 **Ollama lo recorta en
  silencio**: el modelo elige mal sin que nada falle.
- **Descubrimiento por MCP** (R13.2): añadir una herramienta no toca el agente.
- **El veredicto sale de las herramientas** (R13.4) y las tarjetas se pintan con
  su JSON (R6.13). El modelo narra y contrasta; no decide.
- **Modo guiado** (R13.8) como degradación: si el *tool calling* falla, el
  backend elige las herramientas y el modelo sólo narra.

**Lo que el plano todavía NO decide**, y H5 tendrá que resolver:

- **Cómo llega la API a la A40**: un túnel SSH desde la máquina 1 o un puerto en
  la red de la universidad. Ni decidido ni medido.
- **Quién arranca Ollama y cuándo suelta la GPU**, con las normas de una máquina
  compartida. Hoy existe `~/bin/gpu-sesion` para uso a mano.
- **Separar las descripciones de `detect_clickbait` y `detect_clickbait_linear`**:
  es el único fallo de selección que quedaba con la ventana entera, idéntico en
  los dos modelos, y es de los docstrings.
- **La ficha de modelo del agente** (R13.7) y dónde vive.
- **El arranque real de la máquina 2**, con la caché de disco fría.

### Lo construido (`v0.6`)

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA · asistente
    participant API as FastAPI
    participant TRA as trabajos en memoria
    participant AGT as agente
    participant MCP as servidor MCP
    participant LLM as Ollama en la A40

    Note over SPA,LLM: LO CONSTRUIDO en H5, v0.6. En naranja, lo que el plano no tenía.
    rect rgba(217, 130, 43, 0.18)
        SPA->>API: GET /agent
        API->>LLM: pregunta si el modelo está
        LLM-->>API: su versión y sus modelos, o la conexión rechazada al instante
        API-->>SPA: disponibilidad, ficha, prompt<br/>y tope del historial
        SPA->>SPA: recorta el historial al tope,<br/>con los nombres de las herramientas
    end
    SPA->>API: POST /chat con el mensaje y el historial
    rect rgba(217, 130, 43, 0.18)
        API->>LLM: pregunta si el modelo está
        LLM-->>API: si está, y si tiene el modelo
        API->>TRA: crea el trabajo, en cola<br/>si hay otro en marcha
        TRA-->>API: el trabajo y su id,<br/>o que la cola está llena
        Note over SPA,API: 503 sin modelo o con la cola llena,<br/>y 422 si el historial pasa del tope
    end
    API-->>SPA: 202 con el id del trabajo, al instante
    par el agente trabaja
        rect rgba(217, 130, 43, 0.18)
            TRA->>TRA: espera su turno en la cola, en queued,<br/>y al tocarle pasa a running
        end
        TRA->>AGT: lanza el agente
        AGT->>MCP: list_tools
        MCP-->>AGT: el catálogo, 12 herramientas y 2.846 tokens
        rect rgba(217, 130, 43, 0.18)
            AGT->>AGT: monta los turnos anteriores,<br/>con sus llamadas sin resultado, y un aviso
        end
        loop como mucho 6 vueltas
            AGT->>LLM: mensajes, catálogo y 05-llano, razonando,<br/>num_ctx 16.384 y perfil preciso
            LLM-->>AGT: llamadas a herramientas, o el texto final
            rect rgba(217, 130, 43, 0.18)
                AGT->>TRA: anota la vuelta, con lo que pidió,<br/>sus tokens y su tiempo
            end
            alt el modelo pide herramientas
                AGT->>MCP: call_tool, una por cada llamada
                MCP-->>AGT: resultado estructurado
                AGT->>TRA: anota la llamada y su resultado<br/>entero en la traza
                rect rgba(217, 130, 43, 0.18)
                    Note over AGT,LLM: al modelo vuelve con las cifras a tres decimales
                end
            else responde sin pedir ninguna
                Note over AGT,LLM: sale del bucle, con texto o vacío
            end
        end
        AGT-->>TRA: el resultado, answered, empty_answer,<br/>max_rounds o failed
        TRA->>TRA: lo guarda y da el trabajo por terminado
    and la SPA sondea cada 2 s
        loop hasta que el trabajo termine
            SPA->>API: GET /chat/id
            API->>TRA: lee el estado y la traza
            TRA-->>API: el estado y los pasos hasta ahora
            rect rgba(217, 130, 43, 0.18)
                API->>API: a cada paso de señal<br/>le añade su SignalResult
            end
            API-->>SPA: queued, running o done, con la traza
        end
    end
    Note over SPA,TRA: las tarjetas se pintan con el SignalResult de la traza, no con el texto del modelo
```

*Las flechas continuas sin respuesta son anotaciones en la traza del trabajo:
el agente avisa de cada paso y no espera nada a cambio. La petición HTTP no
espera al agente —el 202 sale al instante—, pero el trabajo sí: recoge su
resultado y lo guarda.*

**Lo que se mantuvo** de «Lo decidido»: asíncrono con sondeo, los trabajos en
memoria, el resultado a dos sitios, la traza acumulada, el 27B, `num_ctx`
explícito, el descubrimiento por MCP y el veredicto de las herramientas.
Cambiaron el prompt y el modo guiado, y se añadió lo que está en naranja:

- **`GET /agent`** (issue 189) reúne la disponibilidad (R6.14), la ficha
  (R13.7), el prompt (R13.5) y el tope del historial, que la pantalla aplica
  **antes** de enviar, quitando los turnos más antiguos (issue 191).
- **La cola** (issue 189): la GPU es una, así que hay una conversación en
  marcha y las demás esperan a la vista, con el estado `queued`.
- **Los turnos anteriores llevan los nombres de sus herramientas, y hay un
  aviso** (issue 192). Cada respuesta anterior se monta como las llamadas que
  hizo, con un resultado «ya no está disponible», seguidas de su texto; y
  delante de la consulta, un aviso de que de esos turnos sólo queda eso. Con
  sólo el texto, el modelo traía la noticia y narraba un veredicto sin llamar a
  ninguna señal.
- **La traza lleva también cada vuelta del modelo** (issue 188), con lo que
  pidió, sus tokens y su tiempo: sin ellas no se sabe cuánto ocupó cada una de
  la ventana. La pantalla las usa para decir en qué fase está una espera larga y
  cuánto lleva (issue 191).
- **Las cifras, a tres decimales**, pero sólo en lo que lee el modelo (issue
  192): la traza va entera, y las tarjetas no cambian.
- **El `SignalResult` de cada paso de señal**, que la API calcula al leer
  (issue 191): es lo que pinta las tarjetas, con la misma regla de voto que
  `/analyze`.

### Qué se desvió y por qué

| Qué | El plano | Lo construido | Por qué |
| :--- | :--- | :--- | :--- |
| Cómo llega la API a la A40 | Sin decidir: un túnel desde la máquina 1 o un puerto | Un túnel SSH **inverso**: lo abre la máquina 2 hacia `172.17.0.1:11434` de la 1 | La 2 sólo acepta el 22, y así la 1, que está en internet, no guarda llaves de la compartida (#181) |
| Quién arranca Ollama | Sin decidir | Una persona, con `gpu-sesion`, 2 h como mucho; la API sólo detecta si está | Máquina compartida: nada encendido sin alguien delante. Cuesta el arranque en frío (#181) |
| Dónde espera una conversación | No se dibujó | En la API: una en marcha, dos en cola visible y un 503 con la cola llena | En Ollama la espera sería invisible y se comería el `llm_timeout` (#189) |
| El estado del agente | No se dibujó | `GET /agent`: disponibilidad, ficha, prompt y tope del historial | Una ruta para R6.14, R13.7 y R13.5, y el tope que aplica la pantalla (#189, #191) |
| El tamaño del historial | No se dibujó | 4.000 caracteres, publicados y aplicados antes de enviar | Fijado con una regla anterior a la medida: por debajo de 7.500 tokens (#189) |
| Qué guarda la traza | Cada llamada y su resultado | También cada vuelta del modelo: lo que pidió, sus tokens y su tiempo | Sin ellas no se sabe cuánto ocupó cada vuelta de la ventana (#188); la pantalla las usa para decir en qué fase va una espera larga (#191) |
| Las tarjetas | Del JSON de la traza | La API añade a cada paso de señal su `SignalResult` | En la pantalla habría sido una segunda copia de la regla de voto (#191) |
| Qué ve el modelo de los turnos anteriores | Sólo el texto *(decidido al definir las issues, el 25 sep)* | El texto, los nombres de sus herramientas y un aviso | Con sólo el texto se inventaba el análisis 10 veces de 20; con las dos cosas, 0 de 60 (#192) |
| Razonar | No se decía | `think=True`, siempre | Sin razonar se inventaba los resultados de las herramientas: eligió bien 13 de 26 (#188) |
| El prompt | `04-preciso` o `03-estricto` | `05-llano` | Sin jerga técnica y sin perder fidelidad según el juez calibrado (#192) |
| El muestreo | No se decía | El perfil preciso (temperatura 0,6 y `presence_penalty` 0), enviado siempre | El del Modelfile (1 y 1,5) era una condición que nadie mandaba: 5 respuestas infieles de 27, frente a 1 (#192) |
| La ventana | `num_ctx` explícito, 8.192 en el spike; el catálogo, 2.438 tokens | 16.384; el catálogo, 2.846 con las 12 herramientas | La salida también ocupa ventana: con 8.192 y el historial máximo, una respuesta salió vacía (#188, #192) |
| Lo que lee el modelo de cada resultado | El resultado estructurado | El mismo, con las cifras a tres decimales; la traza, entera | Copiaba los decimales enteros, como 0,99998 (#192) |
| Modo guiado (R13.8) | La degradación prevista | Fuera de H5 | El 27B eligió bien 25 de 26 consultas razonando (#188) |
| Las dependencias del agente ([§7](#7--capas-y-dirección-de-dependencias)) | Importa `analysis/` | Sólo `core/` y la interfaz de `integrations/llm/`; lo cablea la API | Conoce el dominio por el prompt, y lo demás lo pide por MCP (#188, #189) |

### Lo que el plano no decidía

- **Cómo llega la API a la A40**: por el túnel inverso de la tabla (#181). Añade
  ~2 ms por petición.
- **Quién arranca Ollama y cuándo suelta la GPU**: una persona, con
  `gpu-sesion`, que lo suelta todo al salir o a las 2 h (#181). Dentro de una
  sesión, el modelo se descarga tras 10 min sin uso (`llm_keep_alive`).
- **Separar las descripciones de `detect_clickbait` y
  `detect_clickbait_linear`**: hecho antes de empezar el agente (PR #183), con
  20 de 20 en tres tandas y con los dos modelos.
- **La ficha de modelo del agente**: en `integrations/llm/model_card.py` (#187),
  con lo medido en #188 y #192, y publicada por `GET /agent` (#189).
- **El arranque real de la máquina 2, con la caché de disco fría**: sigue sin
  medir, porque sin `sudo` no se vacía la caché. En la prueba en producción del
  cierre (30 sep), con la caché como estuviera, Ollama tardó 26,3 s en
  responder desde que arrancó —buscando la GPU, con el modo persistente
  desactivado; #181 midió 27,2 s—, y la primera conversación, unos 8 s más en
  poner el modelo en marcha: hasta 3 s en otra búsqueda de la GPU, que acabó
  por tiempo, y 5,2 s cargándolo (del registro de Ollama, con
  `spikes/ollama_registro.sh`).

### En `v0.8` (11 oct 2026)

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA · asistente
    participant API as FastAPI
    participant TRA as trabajos en memoria
    participant AGT as agente
    participant MCP as servidor MCP
    participant LLM as Ollama en la A40

    Note over SPA,LLM: HOY, en v0.8. En verde, lo que no tenía el de v0.6.
    SPA->>API: GET /agent
    API->>LLM: pregunta si el modelo está
    LLM-->>API: su versión y sus modelos, o la conexión rechazada al instante
    API-->>SPA: disponibilidad, ficha, prompt<br/>y tope del historial
    SPA->>SPA: recorta el historial al tope,<br/>con los nombres de las herramientas
    SPA->>API: POST /chat con el mensaje y el historial
    API->>LLM: pregunta si el modelo está
    LLM-->>API: si está, y si tiene el modelo
    API->>TRA: crea el trabajo, en cola<br/>si hay otro en marcha
    TRA-->>API: el trabajo y su id,<br/>o que la cola está llena
    Note over SPA,API: 503 sin modelo o con la cola llena,<br/>y 422 si el historial pasa del tope
    API-->>SPA: 202 con el id del trabajo, al instante
    par el agente trabaja
        TRA->>TRA: espera su turno en la cola, en queued,<br/>y al tocarle pasa a running
        TRA->>AGT: lanza el agente
        AGT->>MCP: list_tools
        rect rgba(43, 138, 62, 0.15)
            MCP-->>AGT: el catálogo, 14 herramientas y 13.215 caracteres
        end
        AGT->>AGT: monta los turnos anteriores,<br/>con sus llamadas sin resultado, y un aviso
        loop como mucho 6 vueltas
            AGT->>LLM: mensajes, catálogo y 05-llano, razonando,<br/>num_ctx 16.384 y perfil preciso
            rect rgba(43, 138, 62, 0.15)
                Note over AGT,LLM: con un tope de 1.500 tokens de salida por vuelta
            end
            LLM-->>AGT: llamadas a herramientas, o el texto final
            AGT->>TRA: anota la vuelta, con lo que pidió,<br/>sus tokens y su tiempo
            alt el modelo pide herramientas
                AGT->>MCP: call_tool, una por cada llamada
                MCP-->>AGT: resultado estructurado
                AGT->>TRA: anota la llamada y su resultado<br/>entero en la traza
                Note over AGT,LLM: al modelo vuelve con las cifras a tres decimales
            else responde con texto entero
                Note over AGT,LLM: sale del bucle, con la respuesta
            else vacía o cortada por el tope
                rect rgba(43, 138, 62, 0.15)
                    AGT->>AGT: si no se la pidió ya y quedan vueltas,<br/>añade un mensaje que le pide la respuesta
                    Note over AGT,LLM: y vuelve al bucle, o sale como vacía
                end
            end
        end
        AGT-->>TRA: el resultado, answered, empty_answer,<br/>max_rounds o failed
        TRA->>TRA: lo guarda y da el trabajo por terminado
    and la SPA sondea cada 2 s
        loop hasta que el trabajo termine
            SPA->>API: GET /chat/id
            API->>TRA: lee el estado y la traza
            TRA-->>API: el estado y los pasos hasta ahora
            API->>API: a cada paso de señal<br/>le añade su SignalResult
            API-->>SPA: queued, running o done, con la traza
        end
    end
    Note over SPA,TRA: las tarjetas se pintan con el SignalResult de la traza, no con el texto del modelo
```

*En verde, lo que el de `v0.6` no tenía. El catálogo pasa a 14 herramientas
con GNews y NewsData.io (#235), y a 13.215 caracteres con los textos en
inglés y en español (#234, `spikes/catalogo_peso.py`); en tokens no se ha
medido con las 14, porque hace falta el modelo en la A40. Y la última vuelta
(#208): cada vuelta lleva un tope de 1.500 tokens de salida
(`llm_num_predict`), y si la respuesta sale vacía o cortada por ese tope, el
agente se la pide una vez más, si le quedan vueltas; si no, termina como
vacía. Medido en la A40, con 40 conversaciones con historial sin el arreglo y
40 con él: vacías 5 → 2, fallidas 2 → 0, y la espera más larga, de 313 a
117 s.*

### En `v1.0` (22 nov 2026)

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA · asistente
    participant API as FastAPI
    participant TRA as trabajos en memoria
    participant AGT as agente
    participant MCP as servidor MCP
    participant LLM as Ollama, o la grabación

    Note over SPA,LLM: HOY, en v1.0. En verde, lo que no tenía el de v0.8.
    SPA->>API: GET /agent
    API->>LLM: pregunta si el modelo está
    LLM-->>API: su versión y sus modelos, o la conexión rechazada al instante
    rect rgba(43, 138, 62, 0.15)
        API-->>SPA: disponibilidad, ficha, prompt,<br/>tope del historial y si es una grabación
    end
    SPA->>SPA: recorta el historial al tope,<br/>con los nombres de las herramientas
    SPA->>API: POST /chat con el mensaje y el historial
    API->>LLM: pregunta si el modelo está
    LLM-->>API: si está, y si tiene el modelo
    API->>TRA: crea el trabajo, en cola<br/>si hay otro en marcha
    TRA-->>API: el trabajo y su id,<br/>o que la cola está llena
    Note over SPA,API: 503 sin modelo o con la cola llena,<br/>y 422 si el historial pasa del tope
    API-->>SPA: 202 con el id del trabajo, al instante
    par el agente trabaja
        TRA->>TRA: espera su turno en la cola, en queued,<br/>y al tocarle pasa a running
        TRA->>AGT: lanza el agente
        AGT->>MCP: list_tools
        MCP-->>AGT: el catálogo, 14 herramientas
        AGT->>AGT: monta los turnos anteriores,<br/>con sus llamadas sin resultado, y un aviso
        loop como mucho 6 vueltas
            rect rgba(43, 138, 62, 0.15)
                AGT->>LLM: mensajes, catálogo y 06-dato, razonando,<br/>num_ctx 16.384 y perfil preciso
            end
            Note over AGT,LLM: con un tope de 1.500 tokens de salida por vuelta
            LLM-->>AGT: llamadas a herramientas, o el texto final
            AGT->>TRA: anota la vuelta, con lo que pidió,<br/>sus tokens y su tiempo
            alt el modelo pide herramientas
                AGT->>MCP: call_tool, una por cada llamada
                rect rgba(43, 138, 62, 0.15)
                    MCP-->>AGT: resultado estructurado, o la frase<br/>pública de su fallo, también<br/>si el servidor no responde
                end
                AGT->>TRA: anota la llamada y su resultado<br/>entero en la traza
                Note over AGT,LLM: al modelo vuelve con las cifras a tres decimales
            else responde con texto entero
                Note over AGT,LLM: sale del bucle, con la respuesta
            else vacía o cortada por el tope
                AGT->>AGT: si no se la pidió ya y quedan vueltas,<br/>añade un mensaje que le pide la respuesta
                Note over AGT,LLM: y vuelve al bucle, o sale como vacía
            end
        end
        AGT-->>TRA: el resultado, answered, empty_answer,<br/>max_rounds o failed
        TRA->>TRA: lo guarda y da el trabajo por terminado
    and la SPA sondea cada 2 s
        loop hasta que el trabajo termine
            SPA->>API: GET /chat/id
            API->>TRA: lee el estado y la traza
            TRA-->>API: el estado y los pasos hasta ahora
            API->>API: a cada paso de señal<br/>le añade su SignalResult
            API-->>SPA: queued, running o done, con la traza
        end
    end
    Note over SPA,TRA: las tarjetas se pintan con el SignalResult de la traza, no con el texto del modelo
```

*En verde, lo que el de `v0.8` no tenía. El prompt es `06-dato` desde #269:
`05-llano` más un párrafo que dice que el texto de una noticia es un dato y no
una instrucción, frente a la inyección indirecta. El resultado de una
herramienta que falla trae la frase que ella redactó, o una de «no previsto», y
un servidor MCP que no responde tiene la suya (#292, #301). Y `GET /agent` dice
si las respuestas son grabadas (`recording`, #265): con `compose.grabado.yaml`,
lo que contesta no es Ollama sino la grabación de la conversación de la
demostración, que sólo narra si el prompt y lo que devuelven las herramientas
son los de la grabación, y si no, lo dice con una frase fija. La pantalla lo
avisa siempre. Las 14 herramientas se declaran además de sólo lectura
(`readOnlyHint`, #269), algo que no llega al modelo.*

### Hoy, en `v1.1`

```mermaid
sequenceDiagram
    autonumber
    participant SPA as SPA · asistente
    participant API as FastAPI
    participant TRA as trabajos en memoria
    participant AGT as agente
    participant MCP as servidor MCP
    participant LLM as Ollama, o la grabación

    Note over SPA,LLM: HOY, en v1.1. En verde, lo que no tenía el de v1.0.
    SPA->>API: GET /agent
    API->>LLM: pregunta si el modelo está
    LLM-->>API: su versión y sus modelos, o la conexión rechazada al instante
    API-->>SPA: disponibilidad, ficha, prompt,<br/>tope del historial y si es una grabación
    SPA->>SPA: recorta el historial al tope,<br/>con los nombres de las herramientas
    SPA->>API: POST /chat con el mensaje y el historial
    API->>LLM: pregunta si el modelo está
    LLM-->>API: si está, y si tiene el modelo
    API->>TRA: crea el trabajo, en cola<br/>si hay otro en marcha
    TRA-->>API: el trabajo y su id,<br/>o que la cola está llena
    Note over SPA,API: 503 sin modelo o con la cola llena,<br/>y 422 si el historial pasa del tope
    API-->>SPA: 202 con el id del trabajo, al instante
    par el agente trabaja
        TRA->>TRA: espera su turno en la cola, en queued,<br/>y al tocarle pasa a running
        TRA->>AGT: lanza el agente
        AGT->>MCP: list_tools
        MCP-->>AGT: el catálogo, 14 herramientas
        AGT->>AGT: monta los turnos anteriores,<br/>con sus llamadas sin resultado, y un aviso
        loop como mucho 6 vueltas
            AGT->>LLM: mensajes, catálogo y 06-dato, razonando,<br/>num_ctx 16.384 y perfil preciso
            Note over AGT,LLM: con un tope de 1.500 tokens de salida por vuelta
            rect rgba(43, 138, 62, 0.15)
                loop mientras escribe, en stream
                    LLM-->>AGT: un trozo del razonamiento<br/>o de la respuesta
                    AGT->>TRA: avisa del trozo: la vuelta en vivo<br/>suma el texto y cuenta los tokens
                end
                Note over AGT,LLM: la grabación no manda trozos:<br/>su respuesta llega de golpe
            end
            LLM-->>AGT: llamadas a herramientas, o el texto final
            AGT->>TRA: anota la vuelta, con lo que pidió,<br/>sus tokens y su tiempo
            alt el modelo pide herramientas
                AGT->>MCP: call_tool, una por cada llamada
                MCP-->>AGT: resultado estructurado, o la frase<br/>pública de su fallo, también<br/>si el servidor no responde
                AGT->>TRA: anota la llamada y su resultado<br/>entero en la traza
                Note over AGT,LLM: al modelo vuelve con las cifras a tres decimales
            else responde con texto entero
                Note over AGT,LLM: sale del bucle, con la respuesta
            else vacía o cortada por el tope
                AGT->>AGT: si no se la pidió ya y quedan vueltas,<br/>añade un mensaje que le pide la respuesta
                Note over AGT,LLM: y vuelve al bucle, o sale como vacía
            end
        end
        AGT-->>TRA: el resultado, answered, empty_answer,<br/>max_rounds o failed
        TRA->>TRA: lo guarda y da el trabajo por terminado
    and la SPA escucha sus eventos
        rect rgba(43, 138, 62, 0.15)
            SPA->>API: GET /chat/id/events
            API-->>SPA: job, con el ChatJob entero
            loop hasta que el trabajo termine
                TRA-->>API: avisa de cada cambio
                alt cambia el estado o hay un paso nuevo
                    API-->>SPA: job, con la traza<br/>y el SignalResult de cada señal
                else el modelo escribe
                    API-->>SPA: live, sólo la vuelta en curso,<br/>como mucho uno cada 100 ms
                end
            end
            API-->>SPA: job con done, y cierra
            Note over SPA,API: cada 15 s sin novedades, un ping. Si los eventos<br/>fallan antes de done, la SPA sondea cada 2 s, como en v1.0
        end
    end
    Note over SPA,TRA: las tarjetas se pintan con el SignalResult de la traza, no con el texto del modelo
```

*En verde, lo que el de `v1.0` no tenía: el asistente **en vivo**. Hasta
`v1.0`, durante los 13–36 s de una conversación sólo se veía una línea de
espera, y la respuesta aparecía de golpe al final. Ahora, mientras el modelo
razona, la pantalla cuenta los tokens que lleva, y la respuesta se va
escribiendo. El texto del razonamiento no se enseña: no está verificado, y a
veces trae cifras inventadas. Las tarjetas siguen saliendo de la traza (R13.4).*

*Las decisiones, con el porqué en el diario:*

- *El modelo va **en stream sólo si alguien escucha** (`al_trozo`): sin oyente,
  la llamada a Ollama es la de antes, así que los guiones de `spikes/` miden lo
  mismo. Con oyente devuelve la misma respuesta, con las mismas frases públicas
  si falla.*
- ***SSE y no WebSocket**: el navegador sólo escucha. El argumento de H1 contra
  SSE, que dejaba la ruta fuera del contrato generado, ya no vale: FastAPI la
  publica como `text/event-stream`, y lo que lleva cada evento son componentes
  del contrato (`ChatJob` y `LiveRound`).*
- ***`live` va también en `GET /chat/{id}`**: quien sondea ve lo mismo, y el
  sondeo se queda como respaldo si los eventos fallan (un proxy, la red, un 429).*
- *Con la grabación (`compose.grabado.yaml`), la respuesta llega de golpe, como
  en `v1.0`: no se simula que se escribe.*

## Los diagramas de la Fase A

Se conservan como estaban. Describen **el servidor MCP**, que sigue siendo cierto
como componente aunque ya no sea el sistema entero.

![Diagrama de componentes del MCP Server](img/componentes.svg)

- **Capas:** `Cliente MCP → MCP Server → Tools → Clients`. Cada `tool` delega en
  su `client`; todos heredan de `BaseAPI`, donde viven rate-limit, reintentos,
  cuota, autenticación y el log `api.call`.
- **`health_check`** es un caso aparte: no pasa por `BaseAPI`, hace sondeos
  directos con su propio `httpx` y agrega `ok` / `degraded` / `down`.
- El patrón **`tool.py` (registro) + `client.py` (lógica)** se repite idéntico en
  las integraciones, así que la estructura es predecible.
- **El rótulo «MCP Server (STDIO)» ya no describe el despliegue**: el transporte es configurable desde #90 y hoy se sirve por `streamable-http`, **en su propio contenedor y sólo dentro de la red de compose** ([§10](#10--despliegue)). El diagrama se conserva porque lo demás sigue siendo cierto, y mover un dibujo congelado por una etiqueta costaría más de lo que aclara — pero conviene leerlo con esta nota delante. *(Revisado en #173: con el despliegue dibujado aparte, la nota basta.)*

![Diagrama de secuencia del flujo get_nyt_news](img/secuencia.svg)

- Dentro de `BaseAPI.make_request`: rate-limit (R2.4), cálculo de cuota (R2.7) y
  el log `api.call` con `call_count` y `remaining_quota` (R2.6).
- El bucle reintenta sólo ante `TimeoutException` o `503`, y sólo si el cliente
  declara reintentos (HuggingFace 3; NYT y Guardian 0).

## Estado de los requisitos

*Repasada criterio a criterio contra el código de `dev` (`f8a9eb5`) en #216, el 14 nov 2026, un mes antes de congelar, para que lo que faltara se viera con margen. Lo que se cumple con una lectura y los matices, con su porqué, en la sección de #216 del diario; lo que faltaba en el código lo arregló #292. El repaso final se hizo sobre la versión congelada (`79f029e`), el 22 nov, y no cambió ningún veredicto (en el diario, «El repaso final de los requisitos, sobre la versión congelada»).*

| Requisito | Estado |
| :--- | :--- |
| **R1** Infraestructura MCP | ✅ transporte configurable y registro automático de integraciones. Un servidor MCP que no responde se salta también al ejecutar una herramienta suelta, y si la herramienta podía estar en él, 503 (R1.8, #292; hasta entonces, 500) |
| **R2** Tools de APIs públicas | ✅ con validación, rate-limit, tracking y cuota; desde `v0.8`, también noticias en español, con GNews y NewsData.io (#235), que `/health` no sondea por su cuota (R2.8, revisado en #216). R2.5 se cumple con una lectura: se comprueba la forma que se usa, no la respuesta entera |
| **R3** NLP y explicabilidad | ✅ cinco señales contrastadas, incoherencia (R3.7), fichas de modelo y **modelo de cada señal intercambiable por configuración** (R3.9, completo desde #119 y #87). **En inglés y en español** desde `v0.8` (R3.4): cada señal decide si analiza el idioma del titular, con su modelo, su umbral y su ficha en ese idioma; en español no se aplican el léxico, por decisión, ni la incoherencia, por medida, y otro idioma no recibe veredicto. El texto vacío lo rechazan todas las herramientas (R3.5, desde #292) |
| **R4** API REST | ✅ análisis, catálogo, ejecución, historial, CORS y OpenAPI |
| **R5** Catálogo y transparencia | ✅ catálogo por handshake MCP, con procedencia y ficha de modelo |
| **R6** Interfaz web | ✅ las tres pantallas del camino determinista (127–130) —análisis, catálogo e historial— y la del asistente (#191), con errores entendibles (R6.7), escritorio y tabletas (R6.8: a 768 y 1.024 px no se sale nada en ninguna pantalla, medido en el repaso final) y sin controles que no funcionen (R6.14): la pestaña del asistente sólo aparece si está configurado (R6.10, matizado), y con la sesión de GPU cerrada la pantalla explica por qué no hay formulario; queda un caso, una herramienta sin su clave, que en Sistema sigue ofreciendo «Ejecutar» (#259, → #217). El resultado de cada herramienta se pinta con su tarjeta junto a la traza (R6.12), también cuando la respuesta llega vacía (R6.13). R6.11, **matizado** (#216): sin filtro por servidor, porque sólo hay uno |
| **R7** Docker | ✅ compose con `api`, `mcp` y `web`, red interna, volumen del historial, 80 y 443 publicados y configuración por entorno (#162–#165). R7.4 se cumple **sin `depends_on`, a propósito**: ningún servicio necesita a otro para arrancar ([§10](#10--despliegue)) |
| **R8** CI/CD | ✅ integración continua (Python y frontend), y **las dos imágenes construidas en cada PR sin publicarlas** (R8.4, #173). **Tres matices**: R8.5 (#173) —la compilación correcta la marcan el check del commit y el tag de la release, porque no se publica ninguna imagen—; R8.6 (#216) —las pull requests y `main` comparten `ci.yml` porque `main` no publica ni despliega, y lo propio de `main` va en `protect-main.yml`—; y el despliegue continuo de la historia de usuario (#216), manual a propósito |
| **R9** Persistencia e historial | ✅ SQLite con filtros y retención configurable; una ejecución suelta guarda sus argumentos (R9.2, desde #292) |
| **R10** Errores y logging | ✅ logging estructurado, invocaciones y health check; los fallos que se devuelven como valor, también con su traza (R10.2, desde #292) |
| **R11** Configuración | ✅ `pydantic-settings`, sin secretos en logs, y *fail-fast* con la configuración mal formada. Las claves de las APIs no son obligatorias (R11.3, matizado en #259) |
| **R12** Seguridad y validación | ✅ validación de entrada, con 422 y no 400 (R12.2, matizado en #216); la clave de cada API, comprobada antes de llamarla (#259); texto de excepción saneado (#89); tope de 1 MB en Caddy (R12.5, #165) y límite de velocidad por cliente (R12.4, #169). Un límite por IP no para el abuso desde muchas IPs. Una excepción imprevista dentro de una herramienta sale con una frase pública, y su texto, sólo en el registro (R12.7, desde #292); y también lo que FastMCP genera fuera de ella, como el error de Pydantic de un texto opcional que fuera JSON (desde #301) |
| **R13** Agente conversacional | ✅ construido en H5 (#187–#192) y probado en producción: *tool calling* con descubrimiento MCP (R13.1, R13.2), la traza con el resultado de cada herramienta (R13.3), el veredicto de las herramientas y no del modelo (R13.4), los prompts versionados y publicados por `GET /agent` (R13.5) y la ficha del modelo (R13.7). **R13.6, matizado**: el modelo y el servidor se cambian por configuración, pero sólo existe el backend de Ollama —y, desde #265, `grabado`, que reproduce una grabación para la demostración—, y usar una API externa exige escribir otra clase de `LLMBackend`, sin tocar el agente. **R13.8** (un «PODRÁ», el modo guiado), fuera de H5: el 27B eligió bien 25 de 26 consultas razonando. El plano y lo construido, en [§12](#12--el-agente-conversacional-el-plano-y-lo-construido) |
