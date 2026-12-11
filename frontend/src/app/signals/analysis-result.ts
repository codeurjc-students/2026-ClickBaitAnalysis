import { Component, computed, input } from '@angular/core';

import { asLexical, type Pista } from './data';
import { headlineLanguage, type SavedAnalysis } from './shapes';
import { SignalCard } from './signal-card';
import { HighlightedHeadline } from './highlighted-headline';
import {
  signalState,
  succeeded,
  shortSignalName,
  dimensionName,
  verdictName,
  dimensionSummary,
} from './vocabulary';

/**
 * Un análisis completo: el veredicto, el titular con sus pistas, cada dimensión,
 * el índice de señales y una tarjeta por señal.
 *
 * Vivía dentro de la plantilla de la pantalla de análisis, y salió de ahí en
 * #191 porque el asistente pinta lo mismo cuando el agente llama a
 * `analyze_headline`. Recibe el análisis ya comprobado (`asAnalysis`), así
 * que le da igual de dónde venga: del formulario, del historial o de la traza
 * de una conversación.
 */
@Component({
  selector: 'app-analysis-result',
  imports: [SignalCard, HighlightedHeadline],
  templateUrl: './analysis-result.html',
  styleUrl: './analysis-result.scss',
})
export class AnalysisResult {
  readonly analysis = input.required<SavedAnalysis>();

  readonly verdict = computed(() => verdictName(this.analysis().verdict));

  /** El idioma del titular: el que guardó el análisis (#229). */
  readonly language = computed(() => headlineLanguage(this.analysis()));

  /**
   * Las pistas léxicas con las que se resalta el titular.
   *
   * Vacío si la señal falló o si su `data` no tiene la forma esperada: el
   * titular se pinta entero y sin marcas, que es degradar, no romperse.
   */
  readonly cues = computed<Pista[]>(() => {
    const lexical = this.analysis().signals.find(
      (signal) => signal.name === 'detect_clickbait_lexical',
    );
    return asLexical(lexical?.data)?.matches ?? [];
  });

  // La plantilla sólo ve miembros de la clase, no imports del módulo.
  protected readonly shortName = shortSignalName;
  protected readonly state = signalState;
  protected readonly succeeded = succeeded;
  protected readonly dimension = dimensionName;
  protected readonly summary = dimensionSummary;
}
