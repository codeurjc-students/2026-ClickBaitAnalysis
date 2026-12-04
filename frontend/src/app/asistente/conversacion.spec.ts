import type { ChatJob, PasoHerramienta, SignalResult } from '../api/models';
import {
  alRecuperar,
  avisoDeGuardado,
  comoIntercambios,
  comoNoticias,
  conservarPasos,
  duracionLegible,
  esperaDe,
  ESPERA_LARGA_MS,
  historialQueCabe,
  paraGuardar,
  trazaVisible,
  usoHerramientas,
  vistaDePaso,
  type Intercambio,
} from './conversacion';

/** Un paso de herramienta que funcionó, con el `data` que se diga. */
function herramienta(nombre: string, datos: unknown, senal: SignalResult | null = null): PasoHerramienta {
  return {
    kind: 'tool',
    round: 1,
    name: nombre,
    arguments: {},
    status: 'ok',
    data: datos,
    error: null,
    server: 'http://mcp:8765/mcp',
    duration_s: 0.3,
    signal: senal,
  };
}

const SENAL: SignalResult = {
  name: 'detect_clickbait_lexical',
  label: 'Léxico por reglas',
  status: 'ok',
  dimension: 'form',
  type: 'interpretable',
  is_clickbait: true,
  data: { score: 1, is_clickbait: true, matches: [], headline: 'x' },
};

/** Un intercambio terminado, con la respuesta y los pasos que se digan. */
function terminado(pregunta: string, respuesta: string, pasos: ChatJob['steps'] = []): Intercambio {
  const trabajo: ChatJob = {
    id: pregunta,
    status: 'done',
    created_at: '2026-09-28T10:00:00Z',
    steps: pasos,
    result: { status: 'answered', answer: respuesta, detail: null, rounds: 1, total_s: 3 },
  };
  return { pregunta, id: trabajo.id, trabajo, error: null, enviadaEl: 0, leidaEl: 3000 };
}

describe('vistaDePaso', () => {
  it('una vuelta del modelo dice qué pidió', () => {
    const vista = vistaDePaso({
      kind: 'model',
      round: 1,
      content: '',
      tool_calls: ['detect_clickbait', 'get_nyt_news'],
      metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
    });
    expect(vista.herramienta).toBeNull();
    expect(vista.pide).toEqual(['detect_clickbait', 'get_nyt_news']);
  });

  // La tarjeta la calcula el backend con la regla del análisis (#191): aquí
  // sólo se usa, no se decide qué es clickbait.
  it('una señal suelta se pinta con la tarjeta que trae', () => {
    const vista = vistaDePaso(herramienta('detect_clickbait_lexical', SENAL.data, SENAL));
    expect(vista.senal).toEqual(SENAL);
    expect(vista.crudo).toBeNull();
  });

  it('un análisis entero se pinta como análisis', () => {
    const analisis = {
      headline: 'Top 5 Secrets',
      content: null,
      signals: [],
      dimensions: [],
      verdict: 'stylistic_clickbait',
    };
    const vista = vistaDePaso(herramienta('analyze_headline', analisis));
    expect(vista.analisis?.headline).toBe('Top 5 Secrets');
  });

  it('una lista de noticias se pinta como noticias, por su forma', () => {
    const vista = vistaDePaso(
      herramienta('get_guardian_news', {
        result: [{ title: 'A headline', url: 'https://x', date: '2026-09-27T10:00:00Z', language: 'en' }],
      }),
    );
    expect(vista.noticias).toEqual([
      { title: 'A headline', url: 'https://x', date: '2026-09-27T10:00:00Z', language: 'en' },
    ]);
  });

  it('una noticia sin url se queda sin enlace, y no deja de ser noticia', () => {
    const noticias = comoNoticias({
      result: [
        { title: 'Sin url', date: null },
        { title: 'Url que no es texto', url: 42 },
      ],
    });
    expect(noticias).toEqual([
      { title: 'Sin url', url: null, date: null, language: '' },
      { title: 'Url que no es texto', url: null, date: null, language: '' },
    ]);
  });

  // Lo que no encaja se ve igual, en crudo: omitirlo sería mentir sobre lo
  // que se consultó.
  it('lo que no se reconoce se enseña en crudo', () => {
    const vista = vistaDePaso(herramienta('get_forecast', { result: 'Soleado' }));
    expect(vista.crudo).toContain('Soleado');
    expect(vista.senal ?? vista.analisis ?? vista.noticias).toBeNull();
  });

  it('una herramienta que falló dice por qué', () => {
    const vista = vistaDePaso({
      ...herramienta('get_nyt_news', null),
      status: 'error',
      error: 'La API externa respondió HTTP 429 Too Many Requests.',
    });
    expect(vista.error).toContain('429');
  });
});

describe('comoNoticias', () => {
  it('rechaza una lista de otra cosa, como las fichas de describe_models', () => {
    expect(comoNoticias({ result: [{ name: 'Léxico', task: '…' }] })).toBeNull();
  });

  it('rechaza lo que no es una lista', () => {
    expect(comoNoticias({ result: 'texto' })).toBeNull();
    expect(comoNoticias(null)).toBeNull();
  });

  // #263: el `lang` de cada titular en la pantalla. Lo dice la fuente —el
  // idioma que le pidió a su API—, no se adivina aquí.
  it('cada noticia trae el idioma que dijo su fuente (#263)', () => {
    const noticias = comoNoticias({
      result: [
        { title: 'La IA resolvió el misterio del huevo', language: 'es' },
        { title: 'College Leaders Are Using A.I.', language: 'en' },
      ],
    });
    expect(noticias).toEqual([
      { title: 'La IA resolvió el misterio del huevo', url: null, date: null, language: 'es' },
      { title: 'College Leaders Are Using A.I.', url: null, date: null, language: 'en' },
    ]);
  });

  // Desconocido y no inglés: una conversación guardada en `sessionStorage`
  // antes de #263 puede traer noticias de GNews, que están en español.
  it('sin idioma, o con uno que no es texto, queda desconocido y no inglés (#263)', () => {
    const noticias = comoNoticias({
      result: [
        { title: 'Guardada antes de #263' },
        { title: 'Idioma que no es texto', language: 42 },
      ],
    });
    expect(noticias).toEqual([
      { title: 'Guardada antes de #263', url: null, date: null, language: '' },
      { title: 'Idioma que no es texto', url: null, date: null, language: '' },
    ]);
  });
});

describe('historialQueCabe', () => {
  it('manda el texto de los intercambios terminados, en orden', () => {
    const historial = historialQueCabe(
      [terminado('¿Es clickbait?', 'Sí.'), terminado('¿Y este?', 'No.')],
      4000,
    );
    expect(historial).toEqual([
      { role: 'user', content: '¿Es clickbait?' },
      { role: 'assistant', content: 'Sí.' },
      { role: 'user', content: '¿Y este?' },
      { role: 'assistant', content: 'No.' },
    ]);
  });

  // Lo que no terminó con respuesta no se manda: el modelo leería una
  // pregunta sin contestar como si siguiera pendiente.
  it('se salta los intercambios sin respuesta', () => {
    const fallido: Intercambio = {
      pregunta: '¿Hola?',
      id: null,
      trabajo: null,
      error: 'Falló.',
      enviadaEl: 0,
      leidaEl: null,
    };
    expect(historialQueCabe([fallido, terminado('¿Y este?', 'No.')], 4000)).toEqual([
      { role: 'user', content: '¿Y este?' },
      { role: 'assistant', content: 'No.' },
    ]);
  });

  it('quita los intercambios más antiguos, por parejas, hasta que cabe', () => {
    const historial = historialQueCabe(
      [terminado('uno', 'x'.repeat(10)), terminado('dos', 'y'.repeat(10))],
      15, // la segunda pareja son 13 caracteres; las dos, 26
    );
    expect(historial.map((turno) => turno.content)).toEqual(['dos', 'y'.repeat(10)]);
  });

  // #192: con sólo el texto, el modelo veía respuestas con veredictos y
  // ninguna llamada delante, y se inventaba el análisis sin llamar a nada.
  it('cada respuesta lleva los nombres de las herramientas que usó, sin repetir y en orden', () => {
    const pasos: ChatJob['steps'] = [
      herramienta('get_nyt_news', { result: [] }),
      herramienta('analyze_headline', {}),
      { ...herramienta('analyze_headline', null), status: 'error', error: 'Falló.' },
    ];
    const historial = historialQueCabe([terminado('¿Es clickbait?', 'No.', pasos)], 4000);
    expect(historial[1]).toEqual({
      role: 'assistant',
      content: 'No.',
      tools: ['get_nyt_news', 'analyze_headline'],
    });
  });

  it('una respuesta sin herramientas va sin la clave', () => {
    const historial = historialQueCabe([terminado('Hola', '¿Qué titular?')], 4000);
    expect('tools' in historial[1]).toBe(false);
  });

  // El backend los cuenta en el mismo tope (#192): también llegan al modelo.
  it('los nombres cuentan para el tope', () => {
    const conHerramienta = terminado('uno', 'x'.repeat(10), [herramienta('abcdef', {})]);
    const historial = historialQueCabe(
      [conHerramienta, terminado('dos', 'y'.repeat(10))],
      26, // sin el nombre cabrían las dos (26); con él, 32
    );
    expect(historial.map((turno) => turno.content)).toEqual(['dos', 'y'.repeat(10)]);
  });
});

describe('esperaDe', () => {
  /** Una pregunta en marcha, con los pasos y el tiempo que se digan. */
  function enMarcha(pasos: ChatJob['steps'], transcurrido: number): Intercambio {
    return {
      pregunta: '¿Es clickbait?',
      id: 'abc',
      trabajo: {
        id: 'abc',
        status: 'running',
        created_at: '2026-09-28T10:00:00Z',
        steps: pasos,
        result: null,
      },
      error: null,
      enviadaEl: 1_000,
      leidaEl: 1_000 + transcurrido,
    };
  }

  it('sin pasos todavía, está decidiendo qué consultar', () => {
    expect(esperaDe(enMarcha([], 5_000))).toEqual({
      fase: 'Decidiendo qué herramientas usar',
      tokens: null,
      lleva: '5 s',
      larga: false,
    });
  });

  // El hueco que se leyó como un cuelgue en la aceptación de #191: tras un
  // resultado, 98,8 s sin nada nuevo mientras el modelo razonaba.
  it('tras un resultado, está leyéndolo, y pasado el minuto avisa', () => {
    const espera = esperaDe(
      enMarcha([herramienta('analyze_headline', {})], ESPERA_LARGA_MS + 20_000),
    );
    expect(espera.fase).toContain('Leyendo los resultados');
    expect(espera.lleva).toBe('1 min 20 s');
    expect(espera.larga).toBe(true);
  });

  it('con la vuelta en vivo, cuenta lo que razona, y en cuanto escribe lo dice', () => {
    const enCurso = enMarcha([herramienta('analyze_headline', {})], 5_000);
    enCurso.trabajo!.live = { round: 2, text: '', thinking_tokens: 412 };
    expect(esperaDe(enCurso)).toMatchObject({ fase: 'Razonando', tokens: 412 });

    enCurso.trabajo!.live = { round: 2, text: 'Es click', thinking_tokens: 412 };
    expect(esperaDe(enCurso)).toMatchObject({ fase: 'Escribiendo la respuesta', tokens: null });
  });

  it('antes de la primera lectura, está enviando', () => {
    const recienEnviada: Intercambio = {
      pregunta: '¿Hola?',
      id: null,
      trabajo: null,
      error: null,
      enviadaEl: 1_000,
      leidaEl: null,
    };
    expect(esperaDe(recienEnviada)).toEqual({
      fase: 'Enviando la pregunta',
      tokens: null,
      lleva: '0 s',
      larga: false,
    });
  });
});

describe('duracionLegible', () => {
  it('cuenta en segundos y minutos, sin ceros de relleno', () => {
    expect(duracionLegible(12_400)).toBe('12 s');
    expect(duracionLegible(60_000)).toBe('1 min');
    expect(duracionLegible(98_800)).toBe('1 min 38 s');
  });
});

describe('usoHerramientas', () => {
  it('distingue una respuesta apoyada en herramientas de una que no', () => {
    const conHerramienta = terminado('¿Es clickbait?', 'Sí.').trabajo!;
    expect(usoHerramientas(conHerramienta)).toBe(false);
    conHerramienta.steps = [herramienta('detect_clickbait', { label: 'clickbait', score: 1 })];
    expect(usoHerramientas(conHerramienta)).toBe(true);
  });
});

describe('trazaVisible', () => {
  /** Una vuelta del modelo que pide las herramientas que se digan. */
  function vuelta(pedidas: string[]): ChatJob['steps'][number] {
    return {
      kind: 'model',
      round: 1,
      content: '',
      tool_calls: pedidas,
      metrics: { prompt_tokens: 3700, output_tokens: 40, load_s: 0, total_s: 4 },
    };
  }

  // Visto probando #209: la lista de la traza salía vacía, como un «1.» suelto.
  it('una vuelta que no pide nada no tiene nada que enseñar', () => {
    expect(trazaVisible(terminado('¿Por qué?', 'Dime el titular.', [vuelta([])]).trabajo!)).toBe(
      false,
    );
  });

  it('una vuelta que pide algo, o una herramienta, sí', () => {
    expect(trazaVisible(terminado('x', 'y', [vuelta(['get_nyt_news'])]).trabajo!)).toBe(true);
    expect(
      trazaVisible(terminado('x', 'y', [herramienta('get_nyt_news', { result: [] })]).trabajo!),
    ).toBe(true);
  });
});

describe('conservarPasos', () => {
  /** Una lectura de la conversación que se diga, a medias. */
  function enMarcha(pasos: ChatJob['steps'], id = 'conversacion-1'): ChatJob {
    return { id, status: 'running', created_at: '2026-11-21T10:00:00Z', steps: pasos, result: null };
  }

  // Cada sondeo trae objetos nuevos aunque digan lo mismo, y la tarjeta de una
  // señal se resembraba con cada uno.
  it('un paso que ya había llegado conserva su referencia, y el nuevo se añade', () => {
    const anterior = enMarcha([herramienta('detect_clickbait_lexical', SENAL.data, SENAL)]);
    const nuevo = enMarcha([
      structuredClone(anterior.steps[0]),
      herramienta('detect_clickbait_linear', { probability: 0.9 }),
    ]);

    const conservada = conservarPasos(anterior, nuevo);

    expect(conservada.steps[0]).toBe(anterior.steps[0]);
    expect(conservada.steps[1]).toBe(nuevo.steps[1]);
    expect(conservada).toEqual(nuevo);
  });

  it('un paso que cambió llega tal cual', () => {
    const anterior = enMarcha([herramienta('detect_clickbait', { label: 'clickbait', score: 1 })]);
    const nuevo = enMarcha([herramienta('detect_clickbait', { label: 'clickbait', score: 0.5 })]);

    expect(conservarPasos(anterior, nuevo).steps[0]).toBe(nuevo.steps[0]);
  });

  it('sin lectura anterior, o con la de otra conversación, la nueva sale tal cual', () => {
    const anterior = enMarcha([herramienta('detect_clickbait', { label: 'clickbait', score: 1 })]);
    const otra = enMarcha([structuredClone(anterior.steps[0])], 'conversacion-2');

    expect(conservarPasos(anterior, otra)).toBe(otra);
    expect(conservarPasos(null, otra)).toBe(otra);
  });
});

// ----- Lo que sobrevive a recargar (#209) -----

describe('paraGuardar y comoIntercambios', () => {
  it('lo guardado se lee de vuelta tal cual', () => {
    const lista = [
      terminado('uno', 'Sí.', [herramienta('detect_clickbait_lexical', {}, SENAL)]),
      terminado('dos', 'No.'),
    ];
    const { texto, guardados } = paraGuardar(lista);
    expect(guardados).toBe(2);
    expect(comoIntercambios(texto)).toEqual(lista);
  });

  it('con el tope, quita intercambios enteros, de los más antiguos', () => {
    const lista = [
      terminado('uno', 'x'.repeat(100)),
      terminado('dos', 'y'.repeat(100)),
      terminado('tres', 'z'.repeat(100)),
    ];
    const caben = paraGuardar(lista.slice(1)).texto.length; // los dos últimos, justos
    const { texto, guardados } = paraGuardar(lista, caben);
    expect(guardados).toBe(2);
    expect(comoIntercambios(texto).map((intercambio) => intercambio.pregunta)).toEqual([
      'dos',
      'tres',
    ]);
  });

  it('si ni el último cabe, no guarda ninguno', () => {
    const { texto, guardados } = paraGuardar([terminado('uno', 'x'.repeat(100))], 10);
    expect(guardados).toBe(0);
    expect(comoIntercambios(texto)).toEqual([]);
  });

  it('lo que no es una lista en JSON se lee como una conversación vacía', () => {
    expect(comoIntercambios(null)).toEqual([]);
    expect(comoIntercambios('{roto')).toEqual([]);
    expect(comoIntercambios('{"pregunta": "x"}')).toEqual([]);
  });

  // Lo guardado puede venir de una versión anterior de la pantalla: lo que la
  // plantilla no sabría pintar se descarta, y lo demás se queda.
  it('un intercambio que no encaja se descarta, y los demás se quedan', () => {
    const bueno = terminado('bueno', 'Sí.');
    const sinPregunta = { ...terminado('x', 'y'), pregunta: 42 };
    const conPasoRaro = terminado('raro', 'z');
    conPasoRaro.trabajo!.steps = [{ kind: 'otra cosa' } as unknown as ChatJob['steps'][number]];
    const sinRespuestaDeTexto = terminado('sin texto', 'w');
    Object.assign(sinRespuestaDeTexto.trabajo!.result!, { answer: null });
    const conVueltaRara = terminado('vuelta', 'v');
    Object.assign(conVueltaRara.trabajo!, { live: { round: 1, text: 3 } });

    const texto = JSON.stringify([
      sinPregunta,
      bueno,
      conPasoRaro,
      sinRespuestaDeTexto,
      conVueltaRara,
    ]);
    expect(comoIntercambios(texto)).toEqual([bueno]);
  });
});

describe('alRecuperar', () => {
  /** Una pregunta enviada que todavía no ha terminado. */
  function aMedias(id: string | null): Intercambio {
    return { pregunta: '¿Hola?', id, trabajo: null, error: null, enviadaEl: 1_000, leidaEl: null };
  }

  it('una pregunta a medias con id se deja como está, para seguirla', () => {
    expect(alRecuperar([aMedias('abc')])).toEqual([aMedias('abc')]);
  });

  // Se salió de la página entre el «Enviar» y la respuesta de `POST /chat`:
  // no hay id con el que preguntar por ella.
  it('sin id no hay nada que seguir, y se dice', () => {
    const [recuperado] = alRecuperar([aMedias(null)]);
    expect(recuperado.error).toContain('antes de que el asistente aceptara la pregunta');
  });

  it('lo terminado y lo que ya falló no se toca', () => {
    const fallido = { ...aMedias(null), error: 'Falló.' };
    const lista = [terminado('uno', 'Sí.'), fallido];
    expect(alRecuperar(lista)).toEqual(lista);
  });
});

describe('avisoDeGuardado', () => {
  it('no dice nada si se guarda todo, o si no hay conversación', () => {
    expect(avisoDeGuardado(3, 3, true)).toBeNull();
    expect(avisoDeGuardado(0, 0, false)).toBeNull();
  });

  it('sin almacenamiento, avisa de que se perderá toda', () => {
    expect(avisoDeGuardado(2, 0, false)).toContain('no deja guardar la conversación');
  });

  it('con el tope, dice cuántas de las más antiguas no se guardan', () => {
    expect(avisoDeGuardado(5, 4, true)).toContain('La pregunta más antigua ya no se guarda');
    expect(avisoDeGuardado(5, 2, true)).toContain('Las 3 preguntas más antiguas ya no se guardan');
  });
});
