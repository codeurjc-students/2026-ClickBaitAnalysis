import type { ChatJob, ToolStep, SignalResult } from '../api/models';
import {
  onRestore,
  saveNoticeFor,
  asExchanges,
  asNews,
  keepSteps,
  readableDuration,
  waitFrom,
  LONG_WAIT_MS,
  historyThatFits,
  forStorage,
  visibleTrace,
  toolUsage,
  stepView,
  type Exchange,
} from './conversation';

/** Un paso de herramienta que funcionó, con el `data` que se diga. */
function tool(name: string, data: unknown, signal: SignalResult | null = null): ToolStep {
  return {
    kind: 'tool',
    round: 1,
    name: name,
    arguments: {},
    status: 'ok',
    data: data,
    error: null,
    server: 'http://mcp:8765/mcp',
    duration_s: 0.3,
    signal: signal,
  };
}

const SIGNAL: SignalResult = {
  name: 'detect_clickbait_lexical',
  label: 'Léxico por reglas',
  status: 'ok',
  dimension: 'form',
  type: 'interpretable',
  is_clickbait: true,
  data: { score: 1, is_clickbait: true, matches: [], headline: 'x' },
};

/** Un intercambio terminado, con la respuesta y los pasos que se digan. */
function finished(question: string, response: string, steps: ChatJob['steps'] = []): Exchange {
  const job: ChatJob = {
    id: question,
    status: 'done',
    created_at: '2026-09-28T10:00:00Z',
    steps: steps,
    result: { status: 'answered', answer: response, detail: null, rounds: 1, total_s: 3 },
  };
  return { question, id: job.id, job, error: null, sentAt: 0, readAt: 3000 };
}

describe('stepView', () => {
  it('a model round says what it requested', () => {
    const view = stepView({
      kind: 'model',
      round: 1,
      content: '',
      tool_calls: ['detect_clickbait', 'get_nyt_news'],
      metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
    });
    expect(view.tool).toBeNull();
    expect(view.requested).toEqual(['detect_clickbait', 'get_nyt_news']);
  });

  // La tarjeta la calcula el backend con la regla del análisis (#191): aquí
  // sólo se usa, no se decide qué es clickbait.
  it('a standalone signal is rendered with the card it brings', () => {
    const view = stepView(tool('detect_clickbait_lexical', SIGNAL.data, SIGNAL));
    expect(view.signal).toEqual(SIGNAL);
    expect(view.raw).toBeNull();
  });

  it('a whole analysis is rendered as an analysis', () => {
    const analysis = {
      headline: 'Top 5 Secrets',
      content: null,
      signals: [],
      dimensions: [],
      verdict: 'stylistic_clickbait',
    };
    const view = stepView(tool('analyze_headline', analysis));
    expect(view.analysis?.headline).toBe('Top 5 Secrets');
  });

  it('a list of news is rendered as news, by its shape', () => {
    const view = stepView(
      tool('get_guardian_news', {
        result: [{ title: 'A headline', url: 'https://x', date: '2026-09-27T10:00:00Z', language: 'en' }],
      }),
    );
    expect(view.news).toEqual([
      { title: 'A headline', url: 'https://x', date: '2026-09-27T10:00:00Z', language: 'en' },
    ]);
  });

  it('a news item without url has no link, and is still a news item', () => {
    const news = asNews({
      result: [
        { title: 'Sin url', date: null },
        { title: 'Url que no es texto', url: 42 },
      ],
    });
    expect(news).toEqual([
      { title: 'Sin url', url: null, date: null, language: '' },
      { title: 'Url que no es texto', url: null, date: null, language: '' },
    ]);
  });

  // Lo que no encaja se ve igual, en crudo: omitirlo sería mentir sobre lo
  // que se consultó.
  it('what is not recognized is shown raw', () => {
    const view = stepView(tool('get_forecast', { result: 'Soleado' }));
    expect(view.raw).toContain('Soleado');
    expect(view.signal ?? view.analysis ?? view.news).toBeNull();
  });

  it('a tool that failed says why', () => {
    const view = stepView({
      ...tool('get_nyt_news', null),
      status: 'error',
      error: 'La API externa respondió HTTP 429 Too Many Requests.',
    });
    expect(view.error).toContain('429');
  });
});

describe('asNews', () => {
  it('rejects a list of something else, like the describe_models cards', () => {
    expect(asNews({ result: [{ name: 'Léxico', task: '…' }] })).toBeNull();
  });

  it('rejects what is not a list', () => {
    expect(asNews({ result: 'texto' })).toBeNull();
    expect(asNews(null)).toBeNull();
  });

  // #263: el `lang` de cada titular en la pantalla. Lo dice la fuente —el
  // idioma que le pidió a su API—, no se adivina aquí.
  it('each news item brings the language its source stated (#263)', () => {
    const news = asNews({
      result: [
        { title: 'La IA resolvió el misterio del huevo', language: 'es' },
        { title: 'College Leaders Are Using A.I.', language: 'en' },
      ],
    });
    expect(news).toEqual([
      { title: 'La IA resolvió el misterio del huevo', url: null, date: null, language: 'es' },
      { title: 'College Leaders Are Using A.I.', url: null, date: null, language: 'en' },
    ]);
  });

  // Desconocido y no inglés: una conversación guardada en `sessionStorage`
  // antes de #263 puede traer noticias de GNews, que están en español.
  it('without a language, or with one that is not text, it stays unknown and not English (#263)', () => {
    const news = asNews({
      result: [
        { title: 'Guardada antes de #263' },
        { title: 'Idioma que no es texto', language: 42 },
      ],
    });
    expect(news).toEqual([
      { title: 'Guardada antes de #263', url: null, date: null, language: '' },
      { title: 'Idioma que no es texto', url: null, date: null, language: '' },
    ]);
  });
});

describe('historyThatFits', () => {
  it('sends the text of the finished exchanges, in order', () => {
    const history = historyThatFits(
      [finished('¿Es clickbait?', 'Sí.'), finished('¿Y este?', 'No.')],
      4000,
    );
    expect(history).toEqual([
      { role: 'user', content: '¿Es clickbait?' },
      { role: 'assistant', content: 'Sí.' },
      { role: 'user', content: '¿Y este?' },
      { role: 'assistant', content: 'No.' },
    ]);
  });

  // Lo que no terminó con respuesta no se manda: el modelo leería una
  // pregunta sin contestar como si siguiera pendiente.
  it('skips the exchanges without an answer', () => {
    const failed: Exchange = {
      question: '¿Hola?',
      id: null,
      job: null,
      error: 'Falló.',
      sentAt: 0,
      readAt: null,
    };
    expect(historyThatFits([failed, finished('¿Y este?', 'No.')], 4000)).toEqual([
      { role: 'user', content: '¿Y este?' },
      { role: 'assistant', content: 'No.' },
    ]);
  });

  it('drops the oldest exchanges, in pairs, until it fits', () => {
    const history = historyThatFits(
      [finished('uno', 'x'.repeat(10)), finished('dos', 'y'.repeat(10))],
      15, // la segunda pareja son 13 caracteres; las dos, 26
    );
    expect(history.map((turn) => turn.content)).toEqual(['dos', 'y'.repeat(10)]);
  });

  // #192: con sólo el texto, el modelo veía respuestas con veredictos y
  // ninguna llamada delante, y se inventaba el análisis sin llamar a nada.
  it('each answer carries the names of the tools it used, without repeats and in order', () => {
    const steps: ChatJob['steps'] = [
      tool('get_nyt_news', { result: [] }),
      tool('analyze_headline', {}),
      { ...tool('analyze_headline', null), status: 'error', error: 'Falló.' },
    ];
    const history = historyThatFits([finished('¿Es clickbait?', 'No.', steps)], 4000);
    expect(history[1]).toEqual({
      role: 'assistant',
      content: 'No.',
      tools: ['get_nyt_news', 'analyze_headline'],
    });
  });

  it('an answer without tools goes without the key', () => {
    const history = historyThatFits([finished('Hola', '¿Qué titular?')], 4000);
    expect('tools' in history[1]).toBe(false);
  });

  // El backend los cuenta en el mismo tope (#192): también llegan al modelo.
  it('the names count towards the cap', () => {
    const withTool = finished('uno', 'x'.repeat(10), [tool('abcdef', {})]);
    const history = historyThatFits(
      [withTool, finished('dos', 'y'.repeat(10))],
      26, // sin el nombre cabrían las dos (26); con él, 32
    );
    expect(history.map((turn) => turn.content)).toEqual(['dos', 'y'.repeat(10)]);
  });
});

describe('waitFrom', () => {
  /** Una pregunta en marcha, con los pasos y el tiempo que se digan. */
  function running(steps: ChatJob['steps'], elapsed: number): Exchange {
    return {
      question: '¿Es clickbait?',
      id: 'abc',
      job: {
        id: 'abc',
        status: 'running',
        created_at: '2026-09-28T10:00:00Z',
        steps: steps,
        result: null,
      },
      error: null,
      sentAt: 1_000,
      readAt: 1_000 + elapsed,
    };
  }

  it('with no steps yet, it is deciding what to query', () => {
    expect(waitFrom(running([], 5_000))).toEqual({
      phase: 'Decidiendo qué herramientas usar',
      tokens: null,
      elapsed: '5 s',
      long: false,
    });
  });

  // El hueco que se leyó como un cuelgue en la aceptación de #191: tras un
  // resultado, 98,8 s sin nada nuevo mientras el modelo razonaba.
  it('after a result, it is reading it, and past the minute it warns', () => {
    const wait = waitFrom(
      running([tool('analyze_headline', {})], LONG_WAIT_MS + 20_000),
    );
    expect(wait.phase).toContain('Leyendo los resultados');
    expect(wait.elapsed).toBe('1 min 20 s');
    expect(wait.long).toBe(true);
  });

  it('with the live round, it counts what it reasons, and as soon as it writes it says so', () => {
    const inProgress = running([tool('analyze_headline', {})], 5_000);
    inProgress.job!.live = { round: 2, text: '', thinking_tokens: 412 };
    expect(waitFrom(inProgress)).toMatchObject({ phase: 'Razonando', tokens: 412 });

    inProgress.job!.live = { round: 2, text: 'Es click', thinking_tokens: 412 };
    expect(waitFrom(inProgress)).toMatchObject({ phase: 'Escribiendo la respuesta', tokens: null });
  });

  it('before the first reading, it is sending', () => {
    const justSent: Exchange = {
      question: '¿Hola?',
      id: null,
      job: null,
      error: null,
      sentAt: 1_000,
      readAt: null,
    };
    expect(waitFrom(justSent)).toEqual({
      phase: 'Enviando la pregunta',
      tokens: null,
      elapsed: '0 s',
      long: false,
    });
  });
});

describe('readableDuration', () => {
  it('counts in seconds and minutes, without padding zeros', () => {
    expect(readableDuration(12_400)).toBe('12 s');
    expect(readableDuration(60_000)).toBe('1 min');
    expect(readableDuration(98_800)).toBe('1 min 38 s');
  });
});

describe('toolUsage', () => {
  it('tells an answer backed by tools from one that is not', () => {
    const withTool = finished('¿Es clickbait?', 'Sí.').job!;
    expect(toolUsage(withTool)).toBe(false);
    withTool.steps = [tool('detect_clickbait', { label: 'clickbait', score: 1 })];
    expect(toolUsage(withTool)).toBe(true);
  });
});

describe('visibleTrace', () => {
  /** Una vuelta del modelo que pide las herramientas que se digan. */
  function round(requested: string[]): ChatJob['steps'][number] {
    return {
      kind: 'model',
      round: 1,
      content: '',
      tool_calls: requested,
      metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
    };
  }

  // Visto probando #209: la lista de la traza salía vacía, como un «1.» suelto.
  it('a round that requests nothing has nothing to show', () => {
    expect(visibleTrace(finished('¿Por qué?', 'Dime el titular.', [round([])]).job!)).toBe(
      false,
    );
  });

  it('a round that requests something, or a tool, does', () => {
    expect(visibleTrace(finished('x', 'y', [round(['get_nyt_news'])]).job!)).toBe(true);
    expect(
      visibleTrace(finished('x', 'y', [tool('get_nyt_news', { result: [] })]).job!),
    ).toBe(true);
  });
});

describe('keepSteps', () => {
  /** Una lectura de la conversación que se diga, a medias. */
  function running(steps: ChatJob['steps'], id = 'conversacion-1'): ChatJob {
    return { id, status: 'running', created_at: '2026-11-21T10:00:00Z', steps: steps, result: null };
  }

  // Cada sondeo trae objetos nuevos aunque digan lo mismo, y la tarjeta de una
  // señal se resembraba con cada uno.
  it('a step that had already arrived keeps its reference, and the new one is added', () => {
    const previous = running([tool('detect_clickbait_lexical', SIGNAL.data, SIGNAL)]);
    const latest = running([
      structuredClone(previous.steps[0]),
      tool('detect_clickbait_linear', { probability: 0.9 }),
    ]);

    const kept = keepSteps(previous, latest);

    expect(kept.steps[0]).toBe(previous.steps[0]);
    expect(kept.steps[1]).toBe(latest.steps[1]);
    expect(kept).toEqual(latest);
  });

  it('a step that changed arrives as is', () => {
    const previous = running([tool('detect_clickbait', { label: 'clickbait', score: 1 })]);
    const latest = running([tool('detect_clickbait', { label: 'clickbait', score: 0.5 })]);

    expect(keepSteps(previous, latest).steps[0]).toBe(latest.steps[0]);
  });

  it('without a previous reading, or with one from another conversation, the new one comes out as is', () => {
    const previous = running([tool('detect_clickbait', { label: 'clickbait', score: 1 })]);
    const other = running([structuredClone(previous.steps[0])], 'conversacion-2');

    expect(keepSteps(previous, other)).toBe(other);
    expect(keepSteps(null, other)).toBe(other);
  });
});

// ----- Lo que sobrevive a recargar (#209) -----

describe('forStorage and asExchanges', () => {
  it('what was saved is read back as is', () => {
    const items = [
      finished('uno', 'Sí.', [tool('detect_clickbait_lexical', {}, SIGNAL)]),
      finished('dos', 'No.'),
    ];
    const { text, saved } = forStorage(items);
    expect(saved).toBe(2);
    expect(asExchanges(text)).toEqual(items);
  });

  it('with the cap, it drops whole exchanges, the oldest first', () => {
    const items = [
      finished('uno', 'x'.repeat(100)),
      finished('dos', 'y'.repeat(100)),
      finished('tres', 'z'.repeat(100)),
    ];
    const fit = forStorage(items.slice(1)).text.length; // los dos últimos, justos
    const { text, saved } = forStorage(items, fit);
    expect(saved).toBe(2);
    expect(asExchanges(text).map((exchange) => exchange.question)).toEqual([
      'dos',
      'tres',
    ]);
  });

  it('if not even the last one fits, it saves none', () => {
    const { text, saved } = forStorage([finished('uno', 'x'.repeat(100))], 10);
    expect(saved).toBe(0);
    expect(asExchanges(text)).toEqual([]);
  });

  it('what is not a JSON list is read as an empty conversation', () => {
    expect(asExchanges(null)).toEqual([]);
    expect(asExchanges('{roto')).toEqual([]);
    expect(asExchanges('{"pregunta": "x"}')).toEqual([]);
  });

  // Lo guardado puede venir de una versión anterior de la pantalla: lo que la
  // plantilla no sabría pintar se descarta, y lo demás se queda.
  it('an exchange that does not fit is discarded, and the rest stay', () => {
    const good = finished('bueno', 'Sí.');
    const withoutQuestion = { ...finished('x', 'y'), question: 42 };
    const withOddStep = finished('raro', 'z');
    withOddStep.job!.steps = [{ kind: 'otra cosa' } as unknown as ChatJob['steps'][number]];
    const withoutTextAnswer = finished('sin texto', 'w');
    Object.assign(withoutTextAnswer.job!.result!, { answer: null });
    const withOddRound = finished('vuelta', 'v');
    Object.assign(withOddRound.job!, { live: { round: 1, text: 3 } });

    const text = JSON.stringify([
      withoutQuestion,
      good,
      withOddStep,
      withoutTextAnswer,
      withOddRound,
    ]);
    expect(asExchanges(text)).toEqual([good]);
  });
});

describe('onRestore', () => {
  /** Una pregunta enviada que todavía no ha terminado. */
  function unfinished(id: string | null): Exchange {
    return { question: '¿Hola?', id, job: null, error: null, sentAt: 1_000, readAt: null };
  }

  it('an unfinished question with an id is left as is, to be followed', () => {
    expect(onRestore([unfinished('abc')])).toEqual([unfinished('abc')]);
  });

  // Se salió de la página entre el «Enviar» y la respuesta de `POST /chat`:
  // no hay id con el que preguntar por ella.
  it('without an id there is nothing to follow, and it says so', () => {
    const [retrieved] = onRestore([unfinished(null)]);
    expect(retrieved.error).toContain('antes de que el asistente aceptara la pregunta');
  });

  it('what is finished and what already failed is left untouched', () => {
    const failed = { ...unfinished(null), error: 'Falló.' };
    const items = [finished('uno', 'Sí.'), failed];
    expect(onRestore(items)).toEqual(items);
  });
});

describe('saveNoticeFor', () => {
  it('says nothing if everything is saved, or if there is no conversation', () => {
    expect(saveNoticeFor(3, 3, true)).toBeNull();
    expect(saveNoticeFor(0, 0, false)).toBeNull();
  });

  it('without storage, it warns that all of it will be lost', () => {
    expect(saveNoticeFor(2, 0, false)).toContain('no deja guardar la conversación');
  });

  it('with the cap, it says how many of the oldest are not saved', () => {
    expect(saveNoticeFor(5, 4, true)).toContain('La pregunta más antigua ya no se guarda');
    expect(saveNoticeFor(5, 2, true)).toContain('Las 3 preguntas más antiguas ya no se guardan');
  });
});
