import type { Pista } from './data';

export interface Segment {
  text: string;
  category: string | null; // null = trozo sin resaltar
}

/**
 * Trocea el titular en tramos resaltados y sin resaltar.
 *
 * Los `span` PUEDEN SOLAPARSE: un mismo trozo dispara más de una categoría.
 * Regla: gana la que empieza antes, y a igualdad la más larga. Es arbitraria,
 * pero determinista — sin ella saldrían tramos duplicados.
 *
 * Los `span` cuentan PUNTOS DE CÓDIGO, como Python, y aquí se trocea igual.
 * `String.length` y `slice` cuentan unidades UTF-16, en las que un emoji ocupa
 * dos: hasta la revisión de antes de congelar, cada emoji anterior a una pista
 * corría la marca un carácter, y podía partirlo por la mitad.
 */
export function toSegments(headline: string, cues: Pista[]): Segment[] {
  const characters = Array.from(headline);
  const stretch = (from: number, to?: number) =>
    characters.slice(from, to).join('');

  const sorted = [...cues]
    // Defensivo: un span fuera de rango produciría recortes raros y texto
    // perdido. Se ignora esa pista y el titular se pinta entero igualmente.
    .filter(
      (cue) =>
        cue.span[0] >= 0 &&
        cue.span[1] <= characters.length &&
        cue.span[0] < cue.span[1],
    )
    .sort(
      (one, other) => one.span[0] - other.span[0] || other.span[1] - one.span[1],
    );

  const segments: Segment[] = [];
  let cursor = 0;

  for (const cue of sorted) {
    const [start, end] = cue.span;
    if (start < cursor) continue; // solapa con una anterior
    if (start > cursor) {
      segments.push({ text: stretch(cursor, start), category: null });
    }
    segments.push({ text: stretch(start, end), category: cue.category });
    cursor = end;
  }

  if (cursor < characters.length) {
    segments.push({ text: stretch(cursor), category: null });
  }
  return segments;
}
