/**
 * Nombres cortos para los tipos del contrato.
 *
 * `schema.d.ts` es generado y los publica anidados, así que sin este fichero
 * cada componente escribiría `components['schemas']['AnalyzeResponse']`.
 *
 * Son ALIAS, no copias: si un esquema desaparece o se renombra en el backend,
 * el fallo salta aquí —en una línea, al compilar— y no en la plantilla que lo
 * usaba. Esa es la razón de mantener la lista a mano en vez de reexportar
 * `components` entero.
 */
import type { components, paths } from './schema';

type Esquemas = components['schemas'];

// --- Análisis de un titular (POST /analyze) ---
//
// Lo que entra y sale de una RUTA se toma de `paths`, no de `components`, y esa
// diferencia es la salvaguarda de la costura menos protegida de la cadena.
//
// El servicio hace `http.post<T>(...)`, y ese genérico no comprueba nada: es una
// afirmación sobre lo que va a llegar. Eligiendo `T` a mano de `components`,
// nada ata el tipo a la ruta — y en #133 pasó exactamente eso: el backend empezó
// a devolver el sobre y el frontend siguió compilando con el tipo viejo puesto,
// porque `AnalyzeResponse` seguía existiendo como esquema.
//
// Derivándolo de `paths`, cambiar lo que devuelve `/analyze` cambia este tipo al
// regenerar, y rompe a quien supusiera la forma anterior. La elección deja de
// ser de quien escribe el servicio y pasa a ser del contrato.
//
// Sigue sin cubrir que el backend DESPLEGADO no corresponda al contrato
// commiteado; para eso haría falta validar en ejecución.
type Analyze = paths['/analyze']['post'];

export type AnalyzeRequest = Analyze['requestBody']['content']['application/json'];
// El sobre de la respuesta: el análisis más el id con el que quedó registrado.
// Lo que se pinta es `AnalyzeResponse`; el id sólo sirve para volver a él.
export type AnalyzeResult =
  Analyze['responses'][200]['content']['application/json'];

// `AnalyzeResponse` sigue viniendo de `components` a propósito: es un esquema por
// derecho propio, no lo que devuelve una ruta. El historial lo guarda y #129 lo
// leerá desde ahí, sin pasar por `/analyze`.
export type AnalyzeResponse = Esquemas['AnalyzeResponse'];
export type SignalResult = Esquemas['SignalResult'];
export type DimensionVerdict = Esquemas['DimensionVerdict'];

// --- Formas conocidas del `data` de cada señal ---
//
// `data` es un diccionario libre en el contrato, así que estos tipos NO se
// aplican solos: hay que comprobar en ejecución, y de eso se encargan los
// guardianes de `senales/datos.ts`. Lo que aportan es que esos guardianes
// validen contra una forma DERIVADA del backend en vez de contra una copia
// escrita a mano, que es lo que había hasta #133.
export type SalidaLexica = Esquemas['SalidaLexica'];
export type SalidaLineal = Esquemas['SalidaLineal'];
export type SalidaIncoherencia = Esquemas['SalidaIncoherencia'];
export type Etiqueta = Esquemas['Etiqueta'];
export type Pista = Esquemas['Pista'];

// Uniones de cadenas, no `enum` de TypeScript: al ser estructurales, comparar
// contra un valor que no existe —`'engaño'` con eñe— no compila.
export type Dimension = Esquemas['Dimension'];
export type OverallVerdict = Esquemas['OverallVerdict'];
export type SignalStatus = Esquemas['SignalStatus'];
export type SignalType = Esquemas['SignalType'];

// --- Catálogo de herramientas (GET /tools) ---
//
// Lo que devuelve la RUTA sale de `paths`, igual que en `/analyze`.
// `CatalogResponse` existe como esquema y hoy coincide, pero nombrarlo a mano
// volvería a dejar la respuesta sin atar a la ruta.
type Tools = paths['/tools']['get'];
export type CatalogResult = Tools['responses'][200]['content']['application/json'];

// Las piezas de dentro sí vienen de `components`: son esquemas por derecho
// propio, y llegan sueltas a los componentes que las pintan.
export type ServerInfo = Esquemas['ServerInfo'];
export type ServerStatus = Esquemas['ServerStatus'];
export type ToolInfo = Esquemas['ToolInfo'];
export type ToolModelCard = Esquemas['ToolModelCard'];

// --- Ejecución de una herramienta (POST /tools/{name}/execute) ---
//
// La clave de `paths` es la PLANTILLA literal, con `{name}` dentro, y no la URL
// ya sustituida: lo que está en el contrato es la ruta, no cada invocación.
type Execute = paths['/tools/{name}/execute']['post'];
export type ExecuteBody = Execute['requestBody']['content']['application/json'];
export type ExecuteResult = Execute['responses'][200]['content']['application/json'];

// Los argumentos son un diccionario libre —cada herramienta tiene los suyos, y
// la forma buena la publica su `input_schema`—, así que se comprueban en
// ejecución como el `data` de una señal. Se deriva en vez de escribirlo a mano
// para que un cambio del contrato llegue hasta aquí, y `NonNullable` porque la
// clave es opcional en el contrato pero el servicio siempre la manda.
export type Argumentos = NonNullable<ExecuteBody['arguments']>;

export type ExecuteStatus = Esquemas['ExecuteStatus'];

// --- Historial (GET /history y GET /history/{entry_id}) ---
//
// De `paths`, como todo lo que cruza la red. Aquí además viajan los PARÁMETROS
// DE CONSULTA, y en ellos el contrato aporta algo que no se ve en las otras
// rutas: `limit` y `offset` llevan sus topes declarados en la firma del
// endpoint (1-100 y >= 0), así que el tipo del filtro sale del mismo sitio que
// la validación que responde 422. Escrito a mano, esos topes estarían dos veces.
type History = paths['/history']['get'];
export type HistoryResult = History['responses'][200]['content']['application/json'];
export type HistoryQuery = NonNullable<History['parameters']['query']>;

// El 404 de esta ruta se declaró en #129. No es un caso de borde: la retención
// poda entradas, así que un enlace guardado a un análisis termina dando 404 por
// funcionamiento normal, y el cliente generado tiene que saberlo.
type HistoryDetail = paths['/history/{entry_id}']['get'];
export type HistoryEntryResult =
  HistoryDetail['responses'][200]['content']['application/json'];

// Piezas de dentro: la fila que se le pasa a quien la pinte, y tres valores
// contra los que comparar.
export type HistoryEntry = Esquemas['HistoryEntry'];
export type HistoryKind = Esquemas['HistoryKind'];
export type Origin = Esquemas['Origin'];
export type RetentionPolicy = Esquemas['RetentionPolicy'];

// --- Salud de las integraciones externas (GET /health) ---
//
// De `paths`, como todo lo que cruza la red. Aquí el contrato aporta algo que
// no aporta en las otras rutas: `integrations` es un diccionario ABIERTO
// —`Record<string, Sonda>`—, no una lista de las tres de hoy. Así una
// integración nueva en el backend aparece sola en la interfaz; enumerarlas aquí
// a mano la dejaría fuera sin que nada fallara al compilar.
//
// Ojo con lo que este endpoint NO cubre: sondea las APIs de noticias
// (`weather`, `guardian`, `nyt`) y **ninguna señal NLP**. Un `ok` aquí no dice
// nada sobre si `detect_clickbait` funciona — el 3-09 habría dicho `ok` con esa
// señal devolviendo 400 toda la mañana. Ver #156.
type Health = paths['/health']['get'];
export type HealthResult = Health['responses'][200]['content']['application/json'];

// El estado agregado sale de la respuesta y no de `components` porque en el
// contrato es un enum EN LÍNEA, sin esquema propio con nombre.
export type EstadoSalud = HealthResult['status'];

// La sonda de una integración: si respondió y, si no, por qué. El `error` lo
// redacta el backend —`HTTP 401 Unauthorized`, `ConnectTimeout`— y NO es el
// texto de la excepción de httpx, que llevaba la URL con la clave de la API
// dentro (#163). Sigue siendo técnico — quien lo pinte tiene que marcarlo como
// tal, igual que hizo #130 con el `detail` de una señal caída.
export type Sonda = Esquemas['Sonda'];

// --- Errores de validación de FastAPI (422) ---
export type HTTPValidationError = Esquemas['HTTPValidationError'];
export type ValidationError = Esquemas['ValidationError'];

// --- El asistente (POST /chat, GET /chat/{job_id} y GET /agent, #189) ---
//
// De `paths`, como toda ruta. `POST /chat` responde 202, no 200: la
// conversación sólo queda ACEPTADA, y lo que la cuenta se sondea aparte.
type Chat = paths['/chat']['post'];
export type ChatBody = Chat['requestBody']['content']['application/json'];
export type ChatAceptada = Chat['responses'][202]['content']['application/json'];

type ChatLectura = paths['/chat/{job_id}']['get'];
export type ChatJob = ChatLectura['responses'][200]['content']['application/json'];

type Agente = paths['/agent']['get'];
export type AgentInfo = Agente['responses'][200]['content']['application/json'];
/** De qué modelo, de qué día y sobre qué commit son las respuestas grabadas (#265). */
export type InfoGrabacion = NonNullable<AgentInfo['recording']>;

// Piezas de dentro. Los pasos son una unión con discriminante (`kind`), así
// que se distinguen sin guardián: el contrato ya dice qué forma tiene cada uno.
// El `data` de una herramienta, en cambio, sigue siendo libre, y se comprueba.
export type PasoDeLaTraza = ChatJob['steps'][number];
export type PasoModelo = Esquemas['PasoModelo'];
export type PasoHerramienta = Esquemas['PasoHerramientaPublicado'];
export type Turno = Esquemas['Turno'];
export type ChatOutcome = Esquemas['ChatOutcome'];
export type LiveRound = Esquemas['LiveRound'];
export type Disponibilidad = Esquemas['Disponibilidad'];
