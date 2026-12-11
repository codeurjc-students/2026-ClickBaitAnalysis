import type { SavedDimension, SavedSignal } from './shapes';

// En caja normal a propósito: las mayúsculas las pone el CSS. Muchos lectores
// de pantalla deletrean las palabras escritas en caja alta.
const VERDICTS: Record<string, string> = {
  deceptive: 'Engañoso',
  stylistic_clickbait: 'Clickbait de forma',
  factual: 'Factual',
  ambiguous: 'Ambiguo',
  no_data: 'Sin datos',
};

/** Las siete categorías de pista de `lexical.py`. */
const CATEGORIES: Record<string, string> = {
  hyperbole: 'hipérbole',
  forward_reference: 'referencia vaga',
  curiosity_gap: 'brecha de curiosidad',
  leading_number: 'número inicial',
  question: 'pregunta',
  all_caps: 'mayúsculas',
  ellipsis: 'puntos suspensivos',
};

const DIMENSIONS: Record<string, string> = {
  form: 'Forma',
  deception: 'Engaño',
  tone: 'Tono',
};

/** Los idiomas que publica el backend, en BCP 47 (#229, #230). */
const LANGUAGES: Record<string, string> = {
  en: 'inglés',
  es: 'español',
  und: 'otro idioma',
};

/**
 * La etiqueta legible de una señal, o su id de máquina si no la trae.
 *
 * Hasta #133 aquí vivía un diccionario `tool → name` que duplicaba el campo
 * `name` de las fichas del backend **sin ninguna vigilancia**: renombrar una
 * señal allí no rompía ningún test, sólo hacía que la pantalla pintara el id
 * crudo. Ahora el nombre viaja en la respuesta y este fichero no se lo inventa.
 *
 * El `??` se queda, pero tapa otra cosa: ya no un diccionario incompleto sino
 * una respuesta ANTIGUA, de antes de que `label` existiera, recuperada del
 * historial. Fea, pero visible — que es la regla de toda esta interfaz.
 */
export function signalName(signal: SavedSignal): string {
  return signal.label ?? signal.name;
}

/**
 * El nombre de una señal para el ÍNDICE, sin su precisión entre paréntesis.
 *
 * Los `label` que llegan desde #133 la traen incorporada —«RoBERTa dedicado
 * (entrenado en Webis-17)»—, y eso es justo lo que hace falta en la ficha y
 * estorba en un índice: medido en #130, una sola pastilla ocupaba 531 px de
 * 1024, y la plantilla seguía prometiendo que cabían todas sobre la línea de
 * flotación.
 *
 * Se corta por el paréntesis, que es una REGLA y no un diccionario: una señal
 * nueva no hay que añadirla aquí. El nombre completo sigue entero en la
 * tarjeta, que es donde se lee con calma.
 */
export function shortSignalName(signal: SavedSignal): string {
  return signalName(signal).split(' (')[0];
}

export function verdictName(verdict: string): string {
  return VERDICTS[verdict] ?? verdict;
}

export function dimensionName(dimension: string): string {
  return DIMENSIONS[dimension] ?? dimension;
}

/** El nombre de un idioma, o su código si no es uno de los que publica el backend. */
export function languageName(language: string): string {
  return LANGUAGES[language] ?? language;
}

export function categoryName(category: string): string {
  return CATEGORIES[category] ?? category;
}

/** El único rasgo del lineal con nombre propio que no es un patrón del léxico. */
const OWN_FEATURES: Record<string, string> = {
  number: 'cualquier número',
};

/** Un rasgo del lineal, listo para pintar: su nombre y si es un patrón. */
export interface ReadableFeature {
  text: string;
  pattern: boolean;
}

/**
 * El nombre legible de un rasgo del lineal (#78).
 *
 * El lineal parte el titular en palabras y le añade sus patrones con nombre
 * propio entre `< >` —`<leading_number>`, `<number>`—, que no choca con
 * ninguna palabra. Los cuatro patrones son los de `lexical.PATTERNS`, así que
 * se traducen con la misma tabla que las categorías del léxico. Una palabra va
 * tal cual, porque es la del titular; un `<algo>` que no se conozca, también:
 * feo, pero visible.
 *
 * Lo guardado con el lineal de antes trae los patrones SIN `< >`, y así no se
 * distinguen de una palabra (`question` es también la palabra inglesa): se
 * pintan como llegaron.
 */
export function featureName(feature: string): ReadableFeature {
  const match = /^<(\w+)>$/.exec(feature);
  if (!match) return { text: feature, pattern: false };
  const name = match[1];
  return { text: OWN_FEATURES[name] ?? CATEGORIES[name] ?? feature, pattern: true };
}

/**
 * ¿Llegó esta señal a producir un resultado?
 *
 * Se compara contra `ok` y no contra la lista de estados malos a propósito:
 * `not_applicable` se llamaba `no_aplicable` antes de #134, así que enumerar
 * los fallos dejaría sin apagar lo guardado entonces. `ok` es el valor que no
 * ha cambiado nunca.
 */
export function succeeded(signal: SavedSignal): boolean {
  return signal.status === 'ok';
}

/** Qué dijo la señal, o por qué no dijo nada. */
export function signalState(signal: SavedSignal): string {
  if (signal.status === 'not_applicable') return 'no aplicable';
  if (signal.status === 'error') return 'error';
  // `== null` cubre null Y undefined: el campo es opcional en el contrato, y
  // con `=== null` una señal sin él se pintaría como «no clickbait».
  if (signal.is_clickbait == null) return 'no vota';
  return signal.is_clickbait ? 'clickbait' : 'no clickbait';
}

/** Decimales con coma. `DecimalPipe` daría «0.99» sin registrar el locale. */
export function formatNumber(value: number, decimals = 2): string {
  return value.toLocaleString('es-ES', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

/** Tres casos, no dos: el `null` ES el resultado, no un hueco. */
export function dimensionSummary(verdict: SavedDimension): string {
  if (verdict.is_clickbait == null) return 'las señales discrepan';
  return verdict.is_clickbait ? 'sí' : 'no';
}
