import { TestBed, type ComponentFixture } from '@angular/core/testing';

import type { SignalResult } from '../api/models';
import type { SavedSignal } from './shapes';
import { SignalCard } from './signal-card';

const LEXICAL: SignalResult = {
  name: 'detect_clickbait_lexical',
  label: 'Léxico por reglas',
  status: 'ok',
  dimension: 'form',
  type: 'interpretable',
  is_clickbait: true,
  data: {
    score: 2,
    matches: [
      { category: 'leading_number', cue: '10', span: [0, 2] },
      { category: 'hyperbole', cue: 'Amazing', span: [3, 10] },
    ],
  },
};

// #78: el lineal pondera las palabras del titular y sus patrones, que llegan
// con nombre de máquina entre `< >`.
const LINEAR: SignalResult = {
  name: 'detect_clickbait_linear',
  label: 'Regresión logística sobre las palabras del titular',
  status: 'ok',
  dimension: 'form',
  type: 'interpretable',
  is_clickbait: true,
  data: {
    probability: 0.97,
    top_cues: [
      ['<leading_number>', 2.4],
      ['secrets', 0.8],
      ['<number>', 0.3],
      ['<desconocido>', 0.1],
      ['<question>', -0.67],
    ],
  },
};

const OPAQUE: SignalResult = {
  name: 'detect_clickbait',
  label: 'RoBERTa dedicado',
  status: 'ok',
  dimension: 'form',
  type: 'opaque',
  is_clickbait: true,
  data: { label: 'clickbait', score: 0.83 },
};

const FAILED: SignalResult = {
  name: 'detect_clickbait',
  label: 'RoBERTa dedicado',
  status: 'error',
  dimension: 'form',
  type: 'opaque',
  data: null,
  // Desde #89 el backend publica una frase que se entiende: el volcado técnico
  // —«HTTP error: 400 - Model not supported by provider hf-inference»— se quedó
  // en el log del servidor.
  detail: 'La señal recibió un HTTP 400 Bad Request del servicio externo.',
};

/**
 * La incoherencia sin cuerpo de noticia. Su `detail` no es un volcado: ya es la
 * frase que hay que leer, y por eso se trata distinto que un error.
 */
const NOT_APPLICABLE: SignalResult = {
  name: 'detect_clickbait_incoherence',
  label: 'MiniLM-L6-v2 (embeddings de frase)',
  status: 'not_applicable',
  dimension: 'deception',
  type: 'hybrid',
  is_clickbait: null,
  detail: 'Requiere el cuerpo o teaser de la noticia.',
};

const UNKNOWN: SignalResult = {
  name: 'una_senal_futura',
  label: 'Una señal futura',
  status: 'ok',
  dimension: 'form',
  type: 'interpretable',
  is_clickbait: false,
  data: { algo: 'que nadie ha previsto' },
};

describe('SignalCard', () => {
  let fixture: ComponentFixture<SignalCard>;

  // La forma ANCHA, no el contrato: esta tarjeta pinta también lo guardado
  // con versiones anteriores, y es lo que recibe de verdad desde #129.
  const mount = async (signal: SavedSignal) => {
    fixture = TestBed.createComponent(SignalCard);
    fixture.componentRef.setInput('signal', signal);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({ imports: [SignalCard] }).compileComponents();
  });

  it('the interpretable one starts expanded and the opaque one collapsed', async () => {
    const interpretable = await mount(LEXICAL);
    expect(interpretable.querySelector('.cabecera')?.getAttribute('aria-expanded')).toBe(
      'true',
    );

    const opaque = await mount(OPAQUE);
    expect(opaque.querySelector('.cabecera')?.getAttribute('aria-expanded')).toBe(
      'false',
    );
  });

  // El hueco que destapó ejecutar la pantalla de verdad: una pastilla que decía
  // «error» y se callaba el motivo.
  it('a failed signal explains the reason even when collapsed', async () => {
    const html = await mount(FAILED);

    expect(html.querySelector('.cabecera')?.getAttribute('aria-expanded')).toBe(
      'false',
    );
    expect(html.querySelector('.motivo')?.textContent).toContain(
      'HTTP 400 Bad Request',
    );
  });

  it('the lexical signal renders one pill per cue, with its readable category', async () => {
    const html = await mount(LEXICAL);

    const cues = [...html.querySelectorAll('.pistas li')].map(
      (element) => element.textContent?.trim() ?? '',
    );
    expect(cues).toEqual(['número inicial: 10', 'hipérbole: Amazing']);
  });

  const renderedFeatures = (html: HTMLElement) =>
    [...html.querySelectorAll('.cues .cue')].map(
      (element) => element.textContent?.trim() ?? '',
    );

  it('the linear signal renders its patterns in Spanish and its words as is', async () => {
    const html = await mount(LINEAR);

    expect(renderedFeatures(html)).toEqual([
      'número inicial',
      'secrets',
      'cualquier número',
      '<desconocido>',
      'pregunta',
    ]);
  });

  it('in the linear signal, a word is marked as English and a pattern is not', async () => {
    const html = await mount(LINEAR);
    const [pattern, word] = html.querySelectorAll('.cues .cue');

    expect(pattern.getAttribute('lang')).toBeNull();
    expect(pattern.classList.contains('cue--patron')).toBe(true);
    expect(word.getAttribute('lang')).toBe('en');
    expect(word.classList.contains('cue--patron')).toBe(false);
  });

  it('in the linear signal in Spanish, its words are marked as Spanish', async () => {
    const html = await mount({
      ...LINEAR,
      data: { ...LINEAR.data, language: 'es' },
    });
    const [pattern, word] = html.querySelectorAll('.cues .cue');

    expect(pattern.getAttribute('lang')).toBeNull();
    expect(word.getAttribute('lang')).toBe('es');
  });

  // #231: el lineal vota con el umbral de sus pesos, y lo devuelve.
  it('the linear note says from which probability it is clickbait', async () => {
    const html = await mount({
      ...LINEAR,
      data: { ...LINEAR.data, threshold: 0.35 },
    });

    expect(html.querySelector('.nota')?.textContent).toContain(
      'Es clickbait desde una probabilidad de 0,35.',
    );
  });

  it('a linear result saved without a threshold claims none', async () => {
    const html = await mount(LINEAR);

    expect(html.querySelector('.nota')?.textContent).not.toContain('probabilidad');
  });

  // El lineal de antes de #78 guardaba los patrones sin `< >`: no se distinguen
  // de una palabra, así que se pintan como llegaron.
  it('a linear result saved with the old names is rendered as is', async () => {
    const html = await mount({
      ...LINEAR,
      data: { probability: 0.9, top_cues: [['leading_number', 1.2]] },
    });

    expect(renderedFeatures(html)).toEqual(['leading_number']);
  });

  // #93: el umbral del léxico se configura y viaja con el resultado. La nota lo
  // lee en vez de copiar la regla (#116), que con 2 sería falsa.
  const lexicalWithThreshold = (threshold: number): SignalResult => ({
    ...LEXICAL,
    data: { ...(LEXICAL.data ?? {}), threshold: threshold },
  });

  it('with the default threshold, the note says one cue is enough', async () => {
    const html = await mount(lexicalWithThreshold(1));

    expect(html.querySelector('.nota')?.textContent).toContain(
      '«¿disparó algún cue?»',
    );
  });

  it('with another threshold, the note says how many cues are needed', async () => {
    const html = await mount(lexicalWithThreshold(2));

    const note = html.querySelector('.nota')?.textContent ?? '';
    expect(note).toContain('«¿hay al menos 2 pistas?»');
    expect(note).not.toContain('disparó');
  });

  it('a lexical result saved without a threshold claims no rule', async () => {
    // Lo guardado antes de #93 no lo trae, y la tarjeta no supone ninguno.
    const html = await mount(LEXICAL);

    const note = html.querySelector('.nota')?.textContent ?? '';
    expect(note).toContain('Las pistas SON la explicación');
    expect(note).not.toContain('disparó');
    expect(note).not.toContain('al menos');
  });

  it('toggling the header expands the opaque one', async () => {
    const html = await mount(OPAQUE);

    html.querySelector<HTMLButtonElement>('.cabecera')!.click();
    await fixture.whenStable();

    expect(html.querySelector('.resumen')?.textContent).toContain('clickbait');
    expect(html.querySelector('.resumen')?.textContent).toContain('0,83');
  });

  // Una señal que nadie ha previsto no desaparece: enseña su JSON.
  it('an unknown signal falls back to the raw JSON', async () => {
    const html = await mount(UNKNOWN);

    expect(html.querySelector('.crudo')?.textContent).toContain(
      'que nadie ha previsto',
    );
  });

  // Tampoco desaparece una conocida cuyo `data` rechaza su guardián, como lo
  // guardado por otra versión: antes, su `@case` no pintaba nada y la tarjeta se
  // quedaba en la cabecera (visto al cotejar la sección 4.3 de la memoria).
  it.each([
    'detect_clickbait_lexical',
    'detect_clickbait_linear',
    'detect_clickbait_incoherence',
  ])('%s, with a `data` that does not fit, falls back to the raw JSON', async (name) => {
    const html = await mount({ ...LEXICAL, name, data: UNKNOWN.data });

    expect(html.querySelector('.crudo')?.textContent).toContain(
      'que nadie ha previsto',
    );
  });

  // Medido en #130 sobre el análisis 31: la tarjeta de una opaca CAÍDA tenía el
  // mismo borde que la de una opaca sana, `rgb(184,84,80)`, porque el color
  // lleva el TIPO. Lo único que las distinguía era leer la palabra «error».
  it('a failed signal is dimmed, and a healthy one is not', async () => {
    const failed = await mount(FAILED);
    expect(failed.querySelector('.tarjeta')?.classList).toContain('atenuada');

    const healthy = await mount(LEXICAL);
    expect(healthy.querySelector('.tarjeta')?.classList).not.toContain('atenuada');
  });

  // Apagarla no puede borrar de que TIPO era: eso sigue siendo cierto, sólo
  // deja de competir por la atención.
  it('when dimmed, the card still says its type', async () => {
    const root = await mount(FAILED);

    expect(root.querySelector('.badge')?.textContent).toContain('opaque');
    expect(root.querySelector('.tarjeta')?.getAttribute('data-tipo')).toBe('opaque');
  });

  // `not_applicable` tampoco votó, así que también se apaga. Y se comprueba con
  // el valor ANTIGUO —`no_aplicable`, de antes de #134— porque el historial los
  // guarda: `succeeded` compara contra `ok`, no contra la lista de fallos.
  it('a not-applicable signal is dimmed, also with the old key', async () => {
    // Tipado con la forma ANCHA, no con el contrato: `no_aplicable` no es un
    // `SignalStatus` válido hoy —lo dice el compilador— y ése es justo el
    // caso, una fila guardada antes de #134.
    const old: SavedSignal = { ...FAILED, status: 'no_aplicable' };

    const root = await mount(old);

    expect(root.querySelector('.tarjeta')?.classList).toContain('atenuada');
  });

  // R6.7 pide que el error del backend llegue entendible y no como un volcado.
  // Hasta #89 el `detail` de una caída era «HTTP error: 400 - {"error":"Model
  // not supported by provider hf-inference"}», y esta tarjeta le anteponía una
  // frase y marcaba el resto como técnico. Ahora el backend ya publica la frase
  // —el volcado vive en el log del servidor—, así que se enseña tal cual y no
  // queda nada que marcar.
  it('a failed signal shows its reason as is, without a dump', async () => {
    const root = await mount(FAILED);

    expect(root.querySelector('.motivo')?.textContent).toContain(
      'recibió un HTTP 400 Bad Request',
    );
    expect(root.querySelector('.motivo__resumen')).toBeNull();
    expect(root.querySelector('.motivo__tecnico')).toBeNull();
  });

  // Y una no aplicable se comporta igual: su detalle siempre fue una frase.
  it('a not-applicable one uses its detail as is', async () => {
    const root = await mount(NOT_APPLICABLE);

    expect(root.querySelector('.motivo__resumen')).toBeNull();
    expect(root.querySelector('.motivo')?.textContent).toContain(
      'Requiere el cuerpo',
    );
  });
});
