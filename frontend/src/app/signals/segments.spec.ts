import type { Pista } from './data';
import { toSegments } from './segments';

const HEADLINE = "10 Amazing Things You Won't Believe";

const makeCue = (category: string, cue: string, span: [number, number]): Pista => ({
  category,
  cue,
  span,
});

describe('toSegments', () => {
  it('without cues it returns the whole headline in one stretch', () => {
    expect(toSegments(HEADLINE, [])).toEqual([
      { text: HEADLINE, category: null },
    ]);
  });

  it('splits the headline into gap, cue, gap', () => {
    const segments = toSegments(HEADLINE, [
      makeCue('hyperbole', 'Amazing', [3, 10]),
    ]);

    expect(segments).toEqual([
      { text: '10 ', category: null },
      { text: 'Amazing', category: 'hyperbole' },
      { text: " Things You Won't Believe", category: null },
    ]);
  });

  it('does not leave an empty stretch when the cue starts at character 0', () => {
    const segments = toSegments(HEADLINE, [
      makeCue('leading_number', '10', [0, 2]),
    ]);

    expect(segments[0]).toEqual({ text: '10', category: 'leading_number' });
  });

  // Dos categorías sobre el mismo trozo: sin resolverlo saldrían tramos
  // duplicados y el titular se leería dos veces.
  it('with two overlapping cues it keeps the one that starts first', () => {
    const segments = toSegments(HEADLINE, [
      makeCue('hyperbole', 'Amazing', [3, 10]),
      makeCue('curiosity_gap', 'mazing Things', [4, 17]),
    ]);

    expect(
      segments.filter((segment) => segment.category !== null),
    ).toEqual([{ text: 'Amazing', category: 'hyperbole' }]);
  });

  // El léxico da los `span` en puntos de código, como cuenta Python, y
  // `String.slice` cuenta unidades UTF-16, en las que un emoji ocupa dos. Sin
  // contar igual, cada emoji anterior a una pista corría la marca un carácter.
  it('counts characters like the lexical signal, also after an emoji', () => {
    // Los `span` que da `lexical.detect` para este titular.
    const segments = toSegments("😱 You Won't Believe It", [
      makeCue('forward_reference', 'you', [2, 5]),
      makeCue('forward_reference', 'it', [20, 22]),
    ]);

    expect(segments).toEqual([
      { text: '😱 ', category: null },
      { text: 'You', category: 'forward_reference' },
      { text: " Won't Believe ", category: null },
      { text: 'It', category: 'forward_reference' },
    ]);
  });

  it('ignores an out-of-range span without losing text', () => {
    const segments = toSegments(HEADLINE, [
      makeCue('hyperbole', 'lo que sea', [3, 900]),
    ]);

    expect(segments).toEqual([{ text: HEADLINE, category: null }]);
  });

  // La invariante que sostiene todo lo demás: los tramos son el titular
  // troceado, así que juntarlos tiene que devolver EXACTAMENTE el original.
  // Ni texto perdido ni repetido.
  it('the stretches rebuild the exact headline', () => {
    const segments = toSegments(HEADLINE, [
      makeCue('leading_number', '10', [0, 2]),
      makeCue('hyperbole', 'Amazing', [3, 10]),
      makeCue('forward_reference', 'You', [18, 21]),
    ]);

    expect(segments.map((segment) => segment.text).join('')).toBe(HEADLINE);
  });
});
