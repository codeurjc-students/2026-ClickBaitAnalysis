/**
 * Las formas que tiene el `data` crudo de cada señal.
 *
 * El contrato lo declara como diccionario libre (`dict[str, Any]`) para no
 * perder información, así que la interfaz tiene que decir qué espera. Y en vez
 * de castear —que mentiría en silencio el día que el backend cambie— cada
 * función COMPRUEBA y devuelve `null` si la forma no encaja: la tarjeta degrada
 * a JSON crudo en lugar de pintar `undefined`.
 *
 * Desde #133 las formas **se derivan del contrato generado** en vez de
 * escribirse aquí. Eran las mismas cuatro declaradas dos veces —en `outputs.py`
 * y en este fichero— sin ningún vínculo entre ellas, así que renombrar un campo
 * en el backend no rompía nada: el guardián empezaba a devolver `null` y la
 * tarjeta degradaba a JSON crudo, en silencio y para siempre.
 *
 * Se usa `Pick` y no el tipo entero **a propósito**: cada guardián comprueba
 * unos campos concretos, y devolver el tipo completo afirmaría que existen
 * otros que nadie ha mirado. Así el tipo dice exactamente lo verificado — y si
 * el backend renombra uno de esos campos, esto deja de compilar.
 */
import type {
  Label,
  Cue,
  IncoherenceOutput,
  LexicalOutput,
  LinearOutput,
} from '../api/models';

/** Una marca léxica y dónde aparece en el titular. */
export type { Cue as Pista };

export type LexicalData = Pick<LexicalOutput, 'score' | 'matches'> & {
  /**
   * Opcional aunque el contrato lo declare obligatorio: el historial guarda
   * análisis de antes de #93, cuando el léxico aún no lo devolvía.
   */
  threshold?: LexicalOutput['threshold'];
};

export type LinearData = Pick<LinearOutput, 'probability' | 'top_cues'> & {
  /**
   * Opcionales aunque el contrato los declare obligatorios: el historial
   * guarda análisis de antes de #231, cuando el lineal votaba con un 0,5 que
   * no devolvía, y de antes de #230, cuando ninguna salida decía su idioma.
   */
  threshold?: LinearOutput['threshold'];
  language?: LinearOutput['language'];
};

export type IncoherenceData = Pick<
  IncoherenceOutput,
  'similarity' | 'incoherent'
> & {
  /**
   * Opcional aunque el contrato lo declare obligatorio, y no por las filas ya
   * guardadas: `data` es libre para que quepan señales que todavía no existen,
   * y una señal futura puede perfectamente no decidir por umbral.
   */
  threshold?: IncoherenceOutput['threshold'];
};

export type LabelData = Label;

export function asLexical(raw: unknown): LexicalData | null {
  const data = raw as LexicalData | null;
  if (!data || typeof data.score !== 'number' || !Array.isArray(data.matches)) {
    return null;
  }

  // `?.` porque el array puede traer nulos: un guardián que revienta es peor
  // que no tener guardián. Y `Array.isArray` porque `typeof []` es 'object'.
  const valid = data.matches.every(
    (cue) =>
      typeof cue?.cue === 'string' &&
      Array.isArray(cue?.span) &&
      cue.span.length === 2,
  );
  return valid ? data : null;
}

export function asLinear(raw: unknown): LinearData | null {
  const data = raw as LinearData | null;
  if (!data || typeof data.probability !== 'number') return null;
  return Array.isArray(data.top_cues) ? data : null;
}

export function asIncoherence(raw: unknown): IncoherenceData | null {
  const data = raw as IncoherenceData | null;
  return data && typeof data.similarity === 'number' ? data : null;
}

/** Sirve a las dos señales que devuelven `{label, score}`, y a las futuras. */
export function asLabel(raw: unknown): LabelData | null {
  const data = raw as LabelData | null;
  if (!data || typeof data.label !== 'string') return null;
  return typeof data.score === 'number' ? data : null;
}
