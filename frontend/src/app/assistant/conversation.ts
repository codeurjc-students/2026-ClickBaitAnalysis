/**
 * Lo que la pantalla del asistente decide sin Angular: qué se pinta de cada
 * paso de la traza y qué historial se manda con la siguiente pregunta (#191),
 * y qué se guarda para que la conversación sobreviva a recargar (#209).
 *
 * Suelto, como `sistema/campos.ts`, para probarlo con datos y sin montar un
 * componente.
 */
import type { ChatJob, TraceStep, Turn } from '../api/models';
import { asAnalysis, type SavedAnalysis, type SavedSignal } from '../signals/shapes';

/** Una pregunta y lo que se sabe de su respuesta hasta ahora. */
export interface Exchange {
  question: string;
  /**
   * El id de la conversación en el servidor, en cuanto `POST /chat` la acepta;
   * `null` hasta entonces. Es lo que permite seguirla tras recargar (#209).
   */
  id: string | null;
  /** La última lectura de la conversación; `null` hasta la primera. */
  job: ChatJob | null;
  /** Por qué no se pudo hacer o seguir la pregunta, ya redactado. */
  error: string | null;
  /** Cuándo se envió y cuándo llegó la última lectura, en ms del reloj local. */
  sentAt: number;
  readAt: number | null;
}

/**
 * A partir de cuánto la espera avisa de que puede ir para largo.
 *
 * En la aceptación de #191, una vuelta del modelo tardó 98,8 s en producción
 * —y 96 s otra en #188— mientras las demás rondaban los 10–20 s. Sin nada
 * nuevo en pantalla, se leyó como un cuelgue.
 */
export const LONG_WAIT_MS = 60_000;

/** Cómo va una pregunta que todavía no ha terminado, para la línea de espera. */
export interface WaitState {
  phase: string;
  /** Cuántos tokens lleva razonando la vuelta en curso; `null` si no razona. */
  tokens: number | null;
  elapsed: string;
  long: boolean;
}

/**
 * La fase y el tiempo de una pregunta en marcha (#191).
 *
 * Mientras el modelo razona no llega nada nuevo, y la pantalla tiene que dejar
 * claro que sigue trabajando: en qué está —decidiendo qué consultar, o leyendo
 * lo que devolvió una herramienta— y cuánto lleva. El tiempo se mide con el
 * reloj LOCAL, del envío a la última lectura: con el `created_at` del servidor
 * se colaría la diferencia entre los dos relojes.
 *
 * Con la vuelta en vivo (`live`), la fase es ésa: cuántos tokens lleva
 * razonando, y en cuanto escribe, que está escribiendo la respuesta.
 */
export function waitFrom(exchange: Exchange): WaitState {
  const steps = exchange.job?.steps ?? [];
  const last = steps.at(-1);
  const live = exchange.job?.live;
  const phase = !exchange.job
    ? 'Enviando la pregunta'
    : live?.text
      ? 'Escribiendo la respuesta'
      : live
        ? 'Razonando'
        : last?.kind === 'tool'
      ? 'Leyendo los resultados y decidiendo el siguiente paso'
      : last?.kind === 'model'
        ? 'Consultando las herramientas'
        : 'Decidiendo qué herramientas usar';
  const elapsed = Math.max(0, (exchange.readAt ?? exchange.sentAt) - exchange.sentAt);
  return {
    phase,
    tokens: live && !live.text ? live.thinking_tokens : null,
    elapsed: readableDuration(elapsed),
    long: elapsed >= LONG_WAIT_MS,
  };
}

/** «12 s», «1 min», «1 min 20 s». */
export function readableDuration(milliseconds: number): string {
  const seconds = Math.floor(milliseconds / 1000);
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  if (minutes === 0) return `${rest} s`;
  return rest === 0 ? `${minutes} min` : `${minutes} min ${rest} s`;
}

/** Una noticia de `get_nyt_news`, `get_guardian_news`, `get_gnews_news` o `get_newsdata_news`. */
export interface NewsItem {
  title: string;
  url: string | null;
  date: string | null;
  /**
   * El `lang` del titular (#263): el idioma que la fuente le pidió a su API.
   * `''` si no lo dice —«desconocido» en HTML (#230)—, nunca inglés por
   * defecto: una conversación guardada antes puede traer noticias en español.
   */
  language: string;
}

/**
 * Cómo se pinta un paso de la traza. Un objeto plano en vez de una unión para
 * que la plantilla lo lea con `@if`, y en orden de preferencia: si hay tarjeta
 * de señal, eso; si no, un análisis; si no, noticias; y si nada encaja, crudo.
 */
export interface StepView {
  /** La herramienta, o `null` en una vuelta del modelo. */
  tool: string | null;
  /** Lo que pidió el modelo en su vuelta. */
  requested: string[];
  error: string | null;
  signal: SavedSignal | null;
  analysis: SavedAnalysis | null;
  news: NewsItem[] | null;
  raw: string | null;
}

/**
 * Qué se enseña de un paso.
 *
 * - **Una señal** llega con su tarjeta ya calculada por el backend (`signal`),
 *   con la misma regla de voto que el análisis: aquí no se decide qué es
 *   clickbait (#191).
 * - **`analyze_headline`** devuelve un análisis entero, y se pinta con el mismo
 *   bloque que la pantalla de análisis.
 * - **Lo que no encaja se enseña en crudo**, el `@default` de siempre: omitirlo
 *   sería mentir sobre lo que se consultó.
 */
export function stepView(step: TraceStep): StepView {
  const view: StepView = {
    tool: null,
    requested: [],
    error: null,
    signal: null,
    analysis: null,
    news: null,
    raw: null,
  };

  if (step.kind === 'model') {
    view.requested = step.tool_calls;
    return view;
  }

  view.tool = step.name;
  if (step.status === 'error') {
    view.error = step.error ?? 'La herramienta falló sin decir por qué.';
    return view;
  }
  if (step.signal) {
    view.signal = step.signal;
    return view;
  }
  view.analysis = asAnalysis(step.data);
  if (view.analysis) return view;
  view.news = asNews(step.data);
  if (view.news) return view;
  view.raw = JSON.stringify(step.data, null, 2);
  return view;
}

/**
 * Las noticias de un resultado, si tiene su forma: `{result: [{title, url,
 * date, language}, …]}`, que es como llega por MCP una herramienta que
 * devuelve una lista. Sólo `title` es obligatorio: lo demás puede faltar,
 * también `language` en lo guardado antes de #263.
 *
 * Por la FORMA y no por el nombre de la herramienta, como los guardianes de
 * `senales/datos.ts`: una fuente de noticias nueva se pintaría igual, y una
 * lista de otra cosa —las fichas de `describe_models`— no pasa por aquí.
 */
export function asNews(data: unknown): NewsItem[] | null {
  if (typeof data !== 'object' || data === null) return null;
  const { result } = data as { result?: unknown };
  if (!Array.isArray(result) || result.length === 0) return null;

  const news: NewsItem[] = [];
  for (const element of result) {
    if (typeof element !== 'object' || element === null) return null;
    const { title, url, date, language } = element as Record<string, unknown>;
    if (typeof title !== 'string') return null;
    news.push({
      title,
      url: typeof url === 'string' ? url : null,
      date: typeof date === 'string' ? date : null,
      language: typeof language === 'string' ? language : '',
    });
  }
  return news;
}

/**
 * El historial que se manda con la siguiente pregunta: el texto de los
 * intercambios TERMINADOS con respuesta, quitando los más antiguos hasta que
 * quepa en `tope` (`max_history_chars` de `GET /agent`).
 *
 * Sin resultados de herramientas (decidido al definir H5), pero cada respuesta
 * con los NOMBRES de las que usó (#192): con sólo el texto, el modelo veía
 * respuestas con veredictos y ninguna llamada delante, y en un turno nuevo
 * traía la noticia y se inventaba el análisis sin llamar a ninguna señal.
 *
 * Se recorta aquí, ANTES de enviar, con los nombres dentro de la cuenta como
 * hace el backend: un historial que desborde la ventana del modelo lo
 * recortaría Ollama en silencio, y el backend lo rechaza con un 422 para que
 * no llegue (#189). Se quita por parejas —pregunta y respuesta—, para que el
 * modelo no lea una respuesta sin la pregunta que la originó.
 */
export function historyThatFits(exchanges: Exchange[], cap: number): Turn[] {
  const pairs: Turn[][] = [];
  for (const exchange of exchanges) {
    const job = exchange.job;
    const response = job?.result?.answer.trim();
    if (job?.status !== 'done' || !response) continue;
    const tools = toolsUsed(job);
    pairs.push([
      { role: 'user', content: exchange.question },
      tools.length > 0
        ? { role: 'assistant', content: response, tools: tools }
        : { role: 'assistant', content: response },
    ]);
  }

  const measure = (pair: Turn[]) =>
    pair.reduce(
      (sum, turn) =>
        sum +
        turn.content.length +
        (turn.tools ?? []).reduce((names, name) => names + name.length, 0),
      0,
    );
  let total = pairs.reduce((sum, pair) => sum + measure(pair), 0);
  while (pairs.length > 0 && total > cap) {
    total -= measure(pairs.shift()!);
  }
  return pairs.flat();
}

/**
 * Las herramientas que llamó una respuesta, sin repetir y en el orden en que
 * se llamaron. También las que fallaron: la llamada existió, y el modelo la vio.
 */
export function toolsUsed(job: ChatJob): string[] {
  const names = job.steps.flatMap((step) => (step.kind === 'tool' ? [step.name] : []));
  return [...new Set(names)];
}

/** Si la respuesta se apoyó en alguna herramienta (pendiente de #188). */
export function toolUsage(job: ChatJob): boolean {
  return job.steps.some((step) => step.kind === 'tool');
}

/**
 * Si la traza tiene algo que enseñar: una herramienta, o una vuelta del modelo
 * que pidió alguna. Una vuelta que contesta sin pedir nada no pinta nada, y sin
 * esto la lista salía vacía, como un «1.» suelto (visto probando #209).
 */
export function visibleTrace(job: ChatJob): boolean {
  return job.steps.some((step) => step.kind === 'tool' || step.tool_calls.length > 0);
}

/** Si la pregunta está todavía en marcha: ni ha terminado ni ha fallado. */
export function unfinished(exchange: Exchange): boolean {
  return !exchange.error && exchange.job?.status !== 'done';
}

/**
 * La lectura nueva de una conversación, con los pasos que ya habían llegado.
 *
 * Cada sondeo trae un JSON nuevo, y la tarjeta de una señal (`open`, un
 * `linkedSignal`) se resiembra cuando le llega otro objeto, aunque diga lo
 * mismo: hasta la revisión de antes de congelar, cada 2 s una tarjeta opaca
 * desplegada a mano se plegaba, y una interpretable plegada se desplegaba. La
 * traza sólo crece, así que un paso que ya estaba se reutiliza si su contenido
 * no ha cambiado, y la tarjeta recibe la misma referencia.
 *
 * Sólo dentro de la misma conversación: con otro `id`, la lectura sale tal
 * cual. Y no toca la tarjeta: volver a analizar el mismo titular la resiembra,
 * como decidió #127.
 */
export function keepSteps(previous: ChatJob | null, latest: ChatJob): ChatJob {
  if (!previous || previous.id !== latest.id) return latest;
  const steps = latest.steps.map((step, position) => {
    const earlier = previous.steps[position];
    return earlier && JSON.stringify(earlier) === JSON.stringify(step) ? earlier : step;
  });
  return { ...latest, steps: steps };
}

// ----- Lo que sobrevive a recargar (#209) -----

/**
 * Dónde se guarda la conversación, en `sessionStorage`: dura lo que la pestaña
 * y no sale del navegador. La versión va en la clave: si la forma de lo
 * guardado cambia de verdad, se sube, y lo viejo se ignora entero en vez de
 * leerse a medias.
 */
export const STORAGE_KEY = 'assistant.conversation.v2';

/**
 * Cuánto se guarda como mucho, en caracteres de JSON: una quinta parte de los
 * ~5 MB que dan los navegadores por origen. Medido con
 * `spikes/historial_tamano.py` sobre 228 conversaciones de #192: un intercambio
 * ocupa 2.422 caracteres de mediana y 21.174 el mayor, así que caben unos 400.
 */
export const STORAGE_CAP = 1_000_000;

/** Por qué se perdió una pregunta que el servidor no llegó a aceptar. */
export const LOST_ON_LEAVING =
  'Se salió de la página antes de que el asistente aceptara la pregunta. Vuelve a preguntar.';

/**
 * La conversación en JSON, quitando intercambios ENTEROS, de los más antiguos,
 * hasta que quepa en `tope`; y cuántos han cabido, que es lo que dice si hay
 * que avisar de que algo no se conserva. El texto es el mismo que daría
 * `JSON.stringify` de la lista: cada intercambio se serializa una sola vez.
 */
export function forStorage(
  exchanges: Exchange[],
  cap = STORAGE_CAP,
): { text: string; saved: number } {
  const pieces = exchanges.map((exchange) => JSON.stringify(exchange));
  let characters = 2; // los corchetes
  let from = pieces.length;
  while (from > 0) {
    const comma = from < pieces.length ? 1 : 0;
    const withThisOne = characters + pieces[from - 1].length + comma;
    if (withThisOne > cap) break;
    characters = withThisOne;
    from -= 1;
  }
  return { text: `[${pieces.slice(from).join(',')}]`, saved: pieces.length - from };
}

/**
 * Lo guardado, leído con cuidado: puede venir de una versión anterior de la
 * pantalla, o estar roto. Como `asAnalysis` con el historial, lo que la
 * plantilla no sabría pintar se descarta, intercambio a intercambio, y lo demás
 * se queda. Se miran los campos que lee la pantalla; lo de dentro del `data` de
 * cada paso ya es opcional para quien lo pinta.
 */
export function asExchanges(text: string | null): Exchange[] {
  if (text === null) return [];
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return [];
  }
  return Array.isArray(data) ? data.filter(isExchange) : [];
}

/**
 * Lo recuperado, listo para pintarse. Una pregunta a medias con id se deja como
 * está, y la pantalla la vuelve a sondear: el servidor siguió trabajando, y la
 * sirve hasta 15 minutos después de terminar. Sin id —se salió entre el
 * «Enviar» y la respuesta de `POST /chat`— no hay con qué preguntar por ella,
 * y se dice.
 */
export function onRestore(exchanges: Exchange[]): Exchange[] {
  return exchanges.map((exchange) =>
    unfinished(exchange) && exchange.id === null
      ? { ...exchange, error: LOST_ON_LEAVING }
      : exchange,
  );
}

/**
 * Qué decir si no se guarda todo lo que se ve, o `null`. Sin almacenamiento
 * —navegación privada, bloqueado o lleno— no se guarda nada; con el tope,
 * faltan los más antiguos. En los dos casos la pantalla lo enseña todo hasta
 * que se recarga o se cambia de sección, y por eso se avisa.
 */
export function saveNoticeFor(
  onScreen: number,
  saved: number,
  storage: boolean,
): string | null {
  const when = 'si recargas la página o vas a otra sección';
  if (onScreen === 0) return null;
  if (!storage) return `Este navegador no deja guardar la conversación: se perderá ${when}.`;
  const leftOut = onScreen - saved;
  if (leftOut <= 0) return null;
  return leftOut === 1
    ? `La pregunta más antigua ya no se guarda, por espacio: se perderá ${when}.`
    : `Las ${leftOut} preguntas más antiguas ya no se guardan, por espacio: se perderán ${when}.`;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isExchange(value: unknown): value is Exchange {
  if (!isObject(value)) return false;
  const { question, id, job, error, sentAt, readAt } = value;
  return (
    typeof question === 'string' &&
    (id === null || typeof id === 'string') &&
    (error === null || typeof error === 'string') &&
    typeof sentAt === 'number' &&
    (readAt === null || typeof readAt === 'number') &&
    (job === null || isJob(job))
  );
}

const JOB_STATUSES: readonly unknown[] = ['queued', 'running', 'done'];

function isJob(value: unknown): boolean {
  if (!isObject(value)) return false;
  const { id, status, steps, result, live } = value;
  return (
    typeof id === 'string' &&
    JOB_STATUSES.includes(status) &&
    Array.isArray(steps) &&
    steps.every(isStep) &&
    (result === null ||
      (isObject(result) && typeof result['status'] === 'string' && typeof result['answer'] === 'string')) &&
    // Opcional: lo guardado antes de la vuelta en vivo no lo trae.
    (live === undefined ||
      live === null ||
      (isObject(live) && typeof live['text'] === 'string' && typeof live['thinking_tokens'] === 'number'))
  );
}

function isStep(value: unknown): boolean {
  if (!isObject(value)) return false;
  if (value['kind'] === 'model') {
    const requested = value['tool_calls'];
    return Array.isArray(requested) && requested.every((name) => typeof name === 'string');
  }
  if (value['kind'] === 'tool') {
    const signal = value['signal'];
    return (
      typeof value['name'] === 'string' &&
      typeof value['status'] === 'string' &&
      (signal === null || signal === undefined || isObject(signal))
    );
  }
  return false;
}
