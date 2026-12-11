import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed, type ComponentFixture } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { POLL_MS } from '../api/chat.service';
import type { AgentInfo, ChatJob, Availability, TraceStep } from '../api/models';
import { AssistantPage } from './assistant-page';
import { STORAGE_KEY } from './conversation';

function agent(status: Availability['status'], detail = 'Motivo publicable.'): AgentInfo {
  return {
    availability: { status, detail: detail, model: 'qwen3.5:27b' },
    model_card: {
      model_id: 'qwen3.5:27b',
      name: 'Qwen 3.5, 27B',
      task: 'Narra lo que devuelven las herramientas.',
      type: 'opaque',
      limitations: ['Lento.'],
    },
    recording: null,
    prompt: { name: '04-preciso', text: 'Eres el asistente…' },
    max_history_chars: 4000,
  };
}

/** Una vuelta del modelo que pide una señal, y la señal con su tarjeta. */
const STEPS: TraceStep[] = [
  {
    kind: 'model',
    round: 1,
    content: '',
    tool_calls: ['detect_clickbait_lexical'],
    metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
  },
  {
    kind: 'tool',
    round: 1,
    name: 'detect_clickbait_lexical',
    arguments: { headline: 'Top 5 Secrets' },
    status: 'ok',
    data: { score: 1, is_clickbait: true, matches: [], headline: 'Top 5 Secrets' },
    error: null,
    server: 'http://mcp:8765/mcp',
    duration_s: 0.2,
    signal: {
      name: 'detect_clickbait_lexical',
      label: 'Léxico por reglas',
      status: 'ok',
      dimension: 'form',
      type: 'interpretable',
      is_clickbait: true,
      data: { score: 1, is_clickbait: true, matches: [], headline: 'Top 5 Secrets' },
    },
  },
];

/** Una vuelta que pide noticias, y la lista: una con enlace y otra sin él. */
const NEWS: TraceStep[] = [
  {
    kind: 'model',
    round: 1,
    content: '',
    tool_calls: ['get_nyt_news'],
    metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
  },
  {
    kind: 'tool',
    round: 1,
    name: 'get_nyt_news',
    arguments: { topic: 'artificial intelligence' },
    status: 'ok',
    data: {
      result: [
        {
          title: 'College Leaders Are Using A.I.',
          url: 'https://www.nytimes.com/2026/09/29/us/college-ai.html',
          date: '2026-09-29T10:00:00Z',
          language: 'en',
        },
        { title: 'A Headline Without Link', url: null, date: null, language: 'en' },
      ],
    },
    error: null,
    server: 'http://mcp:8765/mcp',
    duration_s: 0.4,
    signal: null,
  },
];

/**
 * Noticias en español (#263): una con su idioma, y otra sin él, como las de
 * una conversación guardada antes de que las fuentes lo dijeran.
 */
const NEWS_IN_SPANISH: TraceStep[] = [
  {
    kind: 'model',
    round: 1,
    content: '',
    tool_calls: ['get_gnews_news'],
    metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
  },
  {
    kind: 'tool',
    round: 1,
    name: 'get_gnews_news',
    arguments: { topic: 'inteligencia artificial' },
    status: 'ok',
    data: {
      result: [
        {
          title: 'La IA resolvió el misterio del huevo',
          url: 'https://www.ejemplo.com/ciencia/huevo-gallina',
          date: '2026-10-08T19:50:30Z',
          language: 'es',
        },
        { title: 'Guardada antes de #263', url: null, date: null },
      ],
    },
    error: null,
    server: 'http://mcp:8765/mcp',
    duration_s: 0.4,
    signal: null,
  },
];

function reading(
  status: ChatJob['status'],
  steps: TraceStep[] = [],
  final: ChatJob['result'] = null,
): ChatJob {
  return { id: 'abc', status, created_at: '2026-09-28T10:00:00Z', steps: steps, result: final };
}

function answered(answer: string, steps: TraceStep[] = STEPS): ChatJob {
  return reading('done', steps, {
    status: 'answered',
    answer,
    detail: null,
    rounds: 2,
    total_s: 12,
  });
}

describe('AssistantPage', () => {
  let fixture: ComponentFixture<AssistantPage>;
  let http: HttpTestingController;

  const html = () => fixture.nativeElement as HTMLElement;
  const text = () => html().textContent ?? '';

  beforeEach(async () => {
    // Sólo el reloj del sondeo (`setInterval`, que es el que usa `timer`) y
    // `Date`, que es con lo que se mide cuánto lleva una pregunta. Angular sin
    // zonas repinta con `setTimeout`, y ése se deja de verdad: falseado,
    // `whenStable` no terminaría nunca.
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    // La pantalla guarda la conversación en `sessionStorage` (#209), y jsdom lo
    // comparte entre los tests de un fichero.
    sessionStorage.clear();
    await TestBed.configureTestingModule({
      imports: [AssistantPage],
      providers: [provideRouter([]), provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(AssistantPage);
  });

  afterEach(() => {
    fixture.destroy();
    http.verify();
    vi.useRealTimers();
    vi.restoreAllMocks();
    sessionStorage.clear();
  });

  /**
   * Como recargar la página o volver a la sección: una pantalla nueva, con lo
   * que dejó guardado la anterior.
   */
  async function reload() {
    fixture.destroy();
    fixture = TestBed.createComponent(AssistantPage);
    await withAgent('available');
  }

  function button(text: string): HTMLButtonElement {
    return [...html().querySelectorAll('button')].find((candidate) =>
      candidate.textContent?.includes(text),
    )!;
  }

  async function withAgent(status: Availability['status'], detail?: string) {
    http.expectOne('/api/agent').flush(agent(status, detail));
    await fixture.whenStable();
  }

  async function ask(question: string) {
    fixture.componentInstance.message.setValue(question);
    html().querySelector('form')!.dispatchEvent(new Event('submit'));
    await fixture.whenStable();
  }

  /** Deja pasar el intervalo del sondeo y responde la lectura que sale. */
  async function pollOnce(response: ChatJob, wait = POLL_MS) {
    vi.advanceTimersByTime(wait);
    http.expectOne('/api/chat/abc').flush(response);
    await fixture.whenStable();
  }

  // ----- Sin asistente (R6.14) -----

  it('without a configured assistant it explains so, and does not allow typing', async () => {
    await withAgent('not_configured', 'El asistente no está configurado en este despliegue.');

    expect(html().querySelector('h2')?.textContent).toContain('no está en este despliegue');
    expect(text()).toContain('El asistente no está configurado en este despliegue.');
    expect(html().querySelector('textarea')).toBeNull();
    expect(text()).not.toContain('Volver a comprobar');
  });

  it('when off, it explains so and allows checking again', async () => {
    await withAgent('unreachable', 'El asistente está apagado: se arranca bajo demanda.');

    expect(html().querySelector('h2')?.textContent).toContain('no se puede usar');
    expect(text()).toContain('se arranca bajo demanda');
    expect(html().querySelector('textarea')).toBeNull();

    const button = [...html().querySelectorAll('button')].find((candidate) =>
      candidate.textContent?.includes('Volver a comprobar'),
    )!;
    button.click();
    await withAgent('available');

    expect(html().querySelector('textarea')).not.toBeNull();
  });

  it('shows the card and the prompt in use (R13.7, R13.5)', async () => {
    await withAgent('available');

    const about = html().querySelector('details.sobre')!;
    expect(about.textContent).toContain('qwen3.5:27b');
    expect(about.textContent).toContain('Lento.');
    expect(about.textContent).toContain('04-preciso');
    expect(about.textContent).toContain('Eres el asistente…');
  });

  // ----- Respuestas grabadas (#265) -----

  it('with recorded answers it always says so, without opening the card', async () => {
    http.expectOne('/api/agent').flush({
      ...agent('available'),
      recording: { model: 'qwen3.5:27b', recorded_at: '2026-11-13', commit: 'abc1234' },
    });
    await fixture.whenStable();

    const notice = html().querySelector('.aviso--grabado');
    expect(notice).not.toBeNull();
    expect(notice!.getAttribute('role')).toBe('status');
    expect(notice!.closest('details')).toBeNull();
    expect(notice!.textContent).toContain('Respuestas grabadas');
    expect(notice!.textContent).toContain('qwen3.5:27b');
    expect(notice!.textContent).toContain('13 de noviembre de 2026');
    // Es un asistente disponible: se le puede preguntar.
    expect(html().querySelector('textarea')).not.toBeNull();
  });

  it('with the model really answering there is no recording notice', async () => {
    await withAgent('available');

    expect(html().querySelector('.aviso--grabado')).toBeNull();
    expect(text()).not.toContain('grabad');
  });

  // ----- La conversación -----

  it('the trace grows while it works, and the narration arrives at the end', async () => {
    await withAgent('available');
    await ask('¿Es clickbait «Top 5 Secrets»?');

    const submission = http.expectOne('/api/chat');
    expect(submission.request.body).toEqual({
      message: '¿Es clickbait «Top 5 Secrets»?',
      history: [],
    });
    submission.flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    // A mitad: la tarjeta ya está, la narración todavía no, y no se puede
    // mandar otra pregunta.
    expect(html().querySelectorAll('app-signal-card').length).toBe(1);
    expect(text()).toContain('Consulta detect_clickbait_lexical');
    expect(text()).toContain('Leyendo los resultados');
    expect(html().querySelector('.narracion')).toBeNull();
    expect(html().querySelector<HTMLButtonElement>('button[type=submit]')!.disabled).toBe(true);

    await pollOnce(answered('Es clickbait de forma.'));

    expect(html().querySelector('.narracion')?.textContent).toContain('Es clickbait de forma.');
    expect(html().querySelectorAll('app-signal-card').length).toBe(1);
    expect(text()).not.toContain('Leyendo los resultados');
    expect(html().querySelector<HTMLButtonElement>('button[type=submit]')!.disabled).toBe(false);
  });

  // Cada sondeo trae objetos nuevos aunque digan lo mismo, y la tarjeta se
  // resembraba con cada uno: una plegada a mano se desplegaba sola cada 2 s.
  it('a card collapsed by hand stays collapsed on the next poll', async () => {
    await withAgent('available');
    await ask('¿Es clickbait «Top 5 Secrets»?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    const header = () => html().querySelector<HTMLButtonElement>('app-signal-card .cabecera')!;
    expect(header().getAttribute('aria-expanded')).toBe('true');
    header().click();
    await fixture.whenStable();
    expect(header().getAttribute('aria-expanded')).toBe('false');

    await pollOnce(reading('running', structuredClone(STEPS)));

    expect(header().getAttribute('aria-expanded')).toBe('false');
  });

  it('the trace is announced without interrupting (polite aria-live)', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    expect(html().querySelector('.traza')?.getAttribute('aria-live')).toBe('polite');
    expect(html().querySelector('.espera')?.getAttribute('role')).toBe('status');
  });

  it('the live round counts what it reasons and shows what it writes, without announcing it', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    const thinking = { round: 2, text: '', thinking_tokens: 412 };
    await pollOnce({ ...reading('running', STEPS), live: thinking }, 0);

    const wait = html().querySelector('.espera')!;
    expect(wait.textContent).toMatch(/Razonando…\s+412 tokens/);
    // Cambia con cada token: el lector de pantalla no lo lee.
    expect(wait.querySelector('[aria-hidden="true"]')?.textContent).toContain('412 tokens');

    await pollOnce({ ...reading('running', STEPS), live: { ...thinking, text: 'Es clickbait' } });

    const written = html().querySelector('.narracion');
    expect(written?.textContent).toContain('Es clickbait');
    expect(written?.closest('[aria-live], [role=status], [role=alert]')).toBeNull();
    expect(html().querySelector('.espera')?.textContent).toContain('Escribiendo la respuesta');
  });

  // #210: el enlace ya estaba desde #191; faltaba decir que abre otra pestaña.
  // Con la vista se nota el salto; con un lector de pantalla sólo se oye una
  // página nueva, y «Atrás» no vuelve a la conversación.
  it('each news item links to its own, and warns the screen reader about the new tab', async () => {
    await withAgent('available');
    await ask('Tráeme noticias de NYT sobre inteligencia artificial');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Diez noticias.', NEWS), 0);

    const [withLink, withoutLink] = [...html().querySelectorAll('.noticias li')];
    const link = withLink.querySelector('a')!;
    expect(link.getAttribute('href')).toBe('https://www.nytimes.com/2026/09/29/us/college-ai.html');
    expect(link.getAttribute('target')).toBe('_blank');
    // Sin `Referer`: el medio no sabe de qué página viene quien pulsa.
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');

    // El titular, en inglés; el aviso, en castellano y fuera del `lang="en"`,
    // para que el lector no lo pronuncie como inglés.
    expect(link.getAttribute('lang')).toBeNull();
    expect(link.querySelector('[lang="en"]')?.textContent).toBe('College Leaders Are Using A.I.');
    const notice = link.querySelector('.solo-lector');
    expect(notice?.textContent).toContain('se abre en una pestaña nueva');
    expect(notice?.closest('[lang="en"]')).toBeNull();

    // La fecha, separada del titular: Angular quitaba el espacio entre los dos.
    expect(withLink.querySelector('.noticia__fecha')?.textContent).toBe(' · 2026-09-29');

    expect(withoutLink.querySelector('a')).toBeNull();
    expect(withoutLink.querySelector('[lang="en"]')?.textContent).toBe('A Headline Without Link');
  });

  // #263: hasta aquí, todo titular iba con `lang="en"`, y los de GNews y
  // NewsData, en español, se leían con la pronunciación del inglés.
  it('each headline carries the language of its source, and without it, the unknown one (#263)', async () => {
    await withAgent('available');
    await ask('Tráeme noticias sobre inteligencia artificial');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Dos noticias.', NEWS_IN_SPANISH), 0);

    const [inSpanish, withoutLanguage] = [...html().querySelectorAll('.noticias li')];
    expect(inSpanish.querySelector('[lang="es"]')?.textContent).toBe('La IA resolvió el misterio del huevo');
    // El aviso, en castellano y fuera del titular, como con el inglés.
    const notice = inSpanish.querySelector('.solo-lector');
    expect(notice?.closest('[lang="es"]')).toBeNull();

    // `lang=""` es «idioma desconocido»: con el atributo presente y vacío, no
    // ausente, porque sin él heredaría el castellano de la página.
    expect(withoutLanguage.querySelector('[lang=""]')?.textContent).toBe('Guardada antes de #263');
  });

  // Visto probando #209: con una sola vuelta del modelo que no pide nada, la
  // lista de la traza salía vacía, como un «1.» suelto.
  it('an answer without tools does not leave an empty trace', async () => {
    await withAgent('available');
    await ask('¿Por qué?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    const withoutTools: TraceStep[] = [
      {
        kind: 'model',
        round: 1,
        content: 'Dime el titular.',
        tool_calls: [],
        metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
      },
    ];
    await pollOnce(answered('Dime el titular.', withoutTools), 0);

    expect(html().querySelector('.traza')).toBeNull();
    expect(html().querySelector('.narracion')?.textContent).toContain('Dime el titular.');
  });

  // ----- Lo que sobrevive a recargar (#209) -----

  it('after reloading or returning to the section, the conversation is still there', async () => {
    await withAgent('available');
    await ask('¿Es clickbait «Top 5 Secrets»?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Es clickbait de forma.'), 0);

    await reload();

    expect(html().querySelector('.pregunta')?.textContent).toContain('Top 5 Secrets');
    expect(html().querySelectorAll('app-signal-card').length).toBe(1);
    expect(html().querySelector('.narracion')?.textContent).toContain('Es clickbait de forma.');
    // Sale del navegador: lo terminado no se le vuelve a pedir al servidor.
    vi.advanceTimersByTime(POLL_MS);
    http.expectNone('/api/chat/abc');

    // Y la pregunta siguiente lleva lo recuperado como historial.
    await ask('¿Y por qué?');
    expect(http.expectOne('/api/chat').request.body).toEqual({
      message: '¿Y por qué?',
      history: [
        { role: 'user', content: '¿Es clickbait «Top 5 Secrets»?' },
        { role: 'assistant', content: 'Es clickbait de forma.', tools: ['detect_clickbait_lexical'] },
      ],
    });
  });

  it('a question in progress is followed after reloading', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    await reload();

    expect(text()).toContain('Leyendo los resultados');
    await pollOnce(answered('Es clickbait de forma.'), 0);
    expect(html().querySelector('.narracion')?.textContent).toContain('Es clickbait de forma.');
  });

  it('if the conversation has already expired on the server, it says so', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    await reload();
    vi.advanceTimersByTime(0);
    http
      .expectOne('/api/chat/abc')
      .flush({ detail: 'Not Found' }, { status: 404, statusText: 'Not Found' });
    await fixture.whenStable();

    expect(text()).toContain('ya no está en el servidor');
    expect(html().querySelector<HTMLButtonElement>('button[type=submit]')!.disabled).toBe(false);
  });

  it('a question the server never accepted is marked, and can be asked again', async () => {
    await withAgent('available');
    sessionStorage.setItem(
      STORAGE_KEY,
      JSON.stringify([
        { question: '¿Hola?', id: null, job: null, error: null, sentAt: 0, readAt: null },
      ]),
    );

    await reload();

    expect(text()).toContain('antes de que el asistente aceptara la pregunta');
    expect(html().querySelector<HTMLButtonElement>('button[type=submit]')!.disabled).toBe(false);
  });

  it('without storage, it works as today and warns that nothing will be saved', async () => {
    await withAgent('available');
    const full = () => {
      throw new DOMException('No se puede guardar.', 'QuotaExceededError');
    };
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(full);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(full);

    await reload();
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Es clickbait de forma.'), 0);

    expect(html().querySelector('.narracion')?.textContent).toContain('Es clickbait de forma.');
    const notice = html().querySelector('.aviso--guardado');
    expect(notice?.textContent).toContain('no deja guardar la conversación');
    expect(notice?.getAttribute('role')).toBeNull(); // informa, no interrumpe
  });

  it('starting over empties the conversation and what was saved', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Es clickbait de forma.'), 0);

    button('Empezar una conversación nueva').click();
    await fixture.whenStable();

    expect(html().querySelector('.conversacion')).toBeNull();
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(document.activeElement).toBe(html().querySelector('textarea'));
    expect(button('Empezar una conversación nueva')).toBeUndefined();
  });

  // El servidor seguiría trabajando en una pregunta que ya nadie miraría.
  it('with a question in progress, starting over is not possible', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    expect(button('Empezar una conversación nueva').disabled).toBe(true);
  });

  // Lo que destapó la aceptación de #191: tras un resultado, una vuelta de
  // 98,8 s sin nada nuevo en pantalla se leyó como un cuelgue.
  it('a long wait says what it is doing and for how long', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('running', STEPS), 0);

    expect(html().querySelector('.espera')?.textContent).toContain('lleva 0 s');
    expect(text()).not.toContain('un par de minutos');

    // 80 s de razonamiento: los ticks del sondeo se saltan mientras la
    // lectura sigue en camino, así que sale una sola petición.
    vi.advanceTimersByTime(80_000);
    http.expectOne('/api/chat/abc').flush(reading('running', STEPS));
    await fixture.whenStable();

    const wait = html().querySelector('.espera')?.textContent ?? '';
    expect(wait).toContain('Leyendo los resultados y decidiendo el siguiente paso');
    expect(wait).toContain('lleva 1 min 20 s');
    expect(wait).toContain('un par de minutos');
  });

  it('when queued, it says so', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(reading('queued'), 0);

    expect(text()).toContain('En cola');
  });

  // R6.13: sin narración, las tarjetas se ven igual, con un aviso discreto.
  it('with an empty narration, the cards are shown with a discreet notice', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(
      reading('done', STEPS, {
        status: 'empty_answer',
        answer: '',
        detail: null,
        rounds: 2,
        total_s: 9,
      }),
      0,
    );

    expect(html().querySelectorAll('app-signal-card').length).toBe(1);
    expect(html().querySelector('.aviso')?.textContent).toContain('no escribió un resumen');
    expect(html().querySelector('[role=alert]')).toBeNull();
  });

  it('an answer without tools is marked', async () => {
    await withAgent('available');
    await ask('¿Qué es el clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Es un titular que…', []), 0);

    expect(html().querySelector('.aviso')?.textContent).toContain(
      'no se apoya en ninguna herramienta',
    );
  });

  it('an agent failure is reported with its sentence', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(
      reading('done', [], {
        status: 'failed',
        answer: '',
        detail: 'El servidor del modelo tardó demasiado en responder.',
        rounds: 1,
        total_s: 300,
      }),
      0,
    );

    expect(html().querySelector('[role=alert]')?.textContent).toContain('tardó demasiado');
  });

  it('a 503 when asking is reported, and the assistant is checked again', async () => {
    await withAgent('available');
    await ask('¿Es clickbait?');
    http.expectOne('/api/chat').flush(
      { detail: 'El asistente está atendiendo otras conversaciones y no caben más en espera.' },
      { status: 503, statusText: 'Service Unavailable' },
    );
    await fixture.whenStable();

    expect(html().querySelector('[role=alert]')?.textContent).toContain(
      'atendiendo otras conversaciones',
    );
    await withAgent('available');
  });

  it('the second question carries the first one as history, with its tools', async () => {
    await withAgent('available');
    await ask('¿Es clickbait «Top 5 Secrets»?');
    http.expectOne('/api/chat').flush({ id: 'abc' });
    await pollOnce(answered('Sí, de forma.'), 0);

    await ask('¿Y por qué?');
    const second = http.expectOne('/api/chat');
    expect(second.request.body).toEqual({
      message: '¿Y por qué?',
      history: [
        { role: 'user', content: '¿Es clickbait «Top 5 Secrets»?' },
        // Los nombres de lo que consultó, sin resultados (#192).
        { role: 'assistant', content: 'Sí, de forma.', tools: ['detect_clickbait_lexical'] },
      ],
    });
    second.flush({ id: 'abc' });
    await pollOnce(answered('Porque usa «Top 5».'), 0);
  });
});
