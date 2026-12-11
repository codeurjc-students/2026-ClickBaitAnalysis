import type { AnalyzeResponse } from '../api/models';
import { asAnalysis, executionLanguage, headlineLanguage } from './shapes';

/**
 * Un análisis de HOY, tipado con el contrato a propósito: si algún día
 * `AnalyzeResponse` deja de encajar en `SavedAnalysis`, esto no compila. Es
 * lo que sostiene que la misma vista sirva para lo recién hecho y lo guardado.
 */
const TODAYS: AnalyzeResponse = {
  headline: '10 Amazing Things You Won\'t Believe',
  content: null,
  language: 'en',
  signals: [
    {
      name: 'detect_clickbait_lexical',
      label: 'Léxico por reglas',
      status: 'ok',
      dimension: 'form',
      type: 'interpretable',
      is_clickbait: true,
      data: { score: 4 },
    },
  ],
  dimensions: [{ dimension: 'form', is_clickbait: true }],
  verdict: 'stylistic_clickbait',
};

describe('asAnalysis', () => {
  it('reads a freshly made analysis', () => {
    expect(asAnalysis(TODAYS)).toBe(TODAYS);
  });

  // `label` se añadió en #133. Exigirlo mandaría a JSON crudo todo lo guardado
  // antes, que es justo lo que el historial existe para poder enseñar.
  it('reads an entry from before `label` existed', () => {
    const saved = {
      headline: 'Un titular',
      signals: [
        {
          name: 'detect_clickbait_lexical',
          status: 'ok',
          dimension: 'forma',
          type: 'interpretable',
        },
      ],
      dimensions: [{ dimension: 'forma' }],
      verdict: 'clickbait_de_forma',
    };

    expect(asAnalysis(saved)?.signals[0].label).toBeUndefined();
  });

  // #134 pasó las claves del dominio a inglés. Rechazar los valores viejos
  // escondería el análisis entero por una etiqueta; el vocabulario ya cae al
  // valor crudo cuando no lo conoce.
  it('does not reject a verdict from before the keys were English', () => {
    const old = { ...TODAYS, verdict: 'engañoso' };

    expect(asAnalysis(old)?.verdict).toBe('engañoso');
  });

  // El historial mezcla análisis y ejecuciones sueltas. Se distingue por la
  // FORMA y no por el campo `kind`: uno dice lo que se pidió, la otra lo que
  // se puede pintar.
  it('a standalone execution is not an analysis', () => {
    const execution = {
      tool: 'get_nyt_news',
      server: 'tfg-mcp-server',
      status: 'ok',
      data: { articles: [] },
    };

    expect(asAnalysis(execution)).toBeNull();
  });

  it('without both lists there is no analysis', () => {
    expect(asAnalysis({ ...TODAYS, signals: 'ninguna' })).toBeNull();
    expect(asAnalysis({ ...TODAYS, dimensions: undefined })).toBeNull();
  });

  it('a half-formed signal invalidates the analysis, and does not blow up on nulls', () => {
    expect(asAnalysis({ ...TODAYS, signals: [null] })).toBeNull();
    expect(
      asAnalysis({ ...TODAYS, signals: [{ name: 'sin_estado' }] }),
    ).toBeNull();
  });

  it('what is not shaped like an object returns null', () => {
    expect(asAnalysis(null)).toBeNull();
    expect(asAnalysis('un texto')).toBeNull();
    expect(asAnalysis({})).toBeNull();
  });
});

describe('headlineLanguage', () => {
  // El que guardó el análisis, sin recalcularlo: es el que decidió qué
  // señales se ejecutaban.
  it('is the language the analysis brings', () => {
    expect(headlineLanguage({ ...TODAYS, language: 'es' })).toBe('es');
  });

  // `und` es «indeterminado» en BCP 47: un `lang` válido, y lo honesto.
  it('leaves «und» as is', () => {
    expect(headlineLanguage({ ...TODAYS, language: 'und' })).toBe('und');
  });

  // Antes de #229 el contrato decía que el titular era inglés, y así lo trató
  // el análisis que se guardó. Exigir el campo mandaría a JSON crudo todo lo
  // guardado antes, como habría pasado con `label`.
  it('what was saved before #229 is still read, and its headline is English', () => {
    const saved = asAnalysis({
      headline: 'Un titular',
      signals: [],
      dimensions: [],
      verdict: 'factual',
    });

    expect(saved).not.toBeNull();
    expect(headlineLanguage(saved)).toBe('en');
  });

  it('without an analysis, or with a value that is not a string, too', () => {
    expect(headlineLanguage(null)).toBe('en');
    expect(headlineLanguage(asAnalysis({ ...TODAYS, language: 42 }))).toBe('en');
  });
});

describe('executionLanguage', () => {
  // Desde #230 la salida de cada señal dice su idioma, y una ejecución suelta
  // la guarda dentro de su `ExecuteResponse`.
  it('is the language the signal output brings', () => {
    expect(
      executionLanguage({ tool: 'detect_clickbait', status: 'ok', data: { language: 'es' } }),
    ).toBe('es');
  });

  // Con salida pero sin idioma es de antes de #230, cuando todo se analizaba
  // en inglés; o de una herramienta que no es una señal.
  it('with an output without a language, English', () => {
    expect(executionLanguage({ tool: 'detect_clickbait', data: { score: 4 } })).toBe('en');
    expect(executionLanguage({ tool: 'get_nyt_news', data: { result: [] } })).toBe('en');
  });

  // Sin salida no se sabe, y el caso típico es un titular que no está en
  // inglés y la señal rechazó: «en» afirmaría lo contrario.
  it('without an output, undetermined', () => {
    expect(executionLanguage({ tool: 'detect_clickbait', status: 'error', data: null })).toBe(
      'und',
    );
    expect(executionLanguage({ tool: 'detect_clickbait', status: 'error' })).toBe('und');
    expect(executionLanguage('texto')).toBe('und');
    expect(executionLanguage(null)).toBe('und');
  });
});
