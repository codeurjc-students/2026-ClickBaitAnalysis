import { Component, computed, input } from '@angular/core';

import type { Pista } from './data';
import { toSegments } from './segments';
import { categoryName } from './vocabulary';

/**
 * El titular con sus pistas léxicas marcadas.
 *
 * Es R3.8 llevado a la pantalla: la evidencia ES la explicación, así que se
 * enseña sobre el propio texto y no como una lista aparte.
 */
@Component({
  selector: 'app-highlighted-headline',
  templateUrl: './highlighted-headline.html',
  styleUrl: './highlighted-headline.scss',
})
export class HighlightedHeadline {
  // `input()` da entradas que SON señales: `segments` se recalcula solo.
  readonly headline = input.required<string>();
  readonly cues = input<Pista[]>([]);
  /**
   * El idioma del titular, para su `lang` (#229). Sin valor por defecto: lo
   * decide quien lo pinta, con `headlineLanguage`, y un llamador que lo
   * olvidara no compilaría.
   */
  readonly language = input.required<string>();

  readonly segments = computed(() => toSegments(this.headline(), this.cues()));

  /** La leyenda sale de lo que apareció, no de una lista fija. */
  readonly categories = computed(() => [
    ...new Set(
      this.segments()
        .map((segment) => segment.category)
        .filter((category): category is string => category !== null),
    ),
  ]);

  protected readonly name = categoryName;
}
