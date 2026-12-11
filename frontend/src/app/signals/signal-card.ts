import { Component, computed, input, linkedSignal } from '@angular/core';

import type { SavedSignal } from './shapes';
import { asLabel, asIncoherence, asLexical, asLinear } from './data';
import {
  signalState,
  succeeded,
  categoryName,
  featureName,
  signalName,
  formatNumber,
} from './vocabulary';

/**
 * Una señal, con el mismo envoltorio sea cual sea y el cuerpo que le
 * corresponda. La parte genérica —nombre, tipo, estado, motivo— no hay que
 * tocarla al añadir una señal; el cuerpo sí, porque explicar ES específico.
 */
@Component({
  selector: 'app-signal-card',
  templateUrl: './signal-card.html',
  styleUrl: './signal-card.scss',
})
export class SignalCard {
  readonly signal = input.required<SavedSignal>();

  /**
   * Abierta según el TIPO, no según un número: una señal opaca no tiene
   * explicación que desplegar.
   *
   * `linkedSignal` y no `signal` porque es estado que el usuario puede tocar
   * pero que debe RESEMBRARSE al llegar otra señal. Con un `signal` normal
   * habría que reiniciarlo a mano, y olvidarlo dejaría la tarjeta como la dejó
   * el análisis anterior.
   */
  readonly open = linkedSignal(() => this.signal().type !== 'opaque');

  /**
   * Una señal que no llegó a producir resultado se APAGA.
   *
   * El borde de color lleva el TIPO —dónde está la transparencia—, y eso
   * hace que una opaca caída se vea igual que una opaca sana: medido en
   * #130, las dos con `rgb(184,84,80)`. El tipo no se pierde al apagarla,
   * sigue escrito en la insignia.
   */
  readonly dimmed = computed(() => !succeeded(this.signal()));

  readonly lexical = computed(() => asLexical(this.signal().data));
  readonly linear = computed(() => asLinear(this.signal().data));
  readonly incoherence = computed(() => asIncoherence(this.signal().data));
  readonly label = computed(() => asLabel(this.signal().data));
  readonly raw = computed(() => JSON.stringify(this.signal().data, null, 2));

  /** Las contribuciones no están acotadas: se escalan contra la mayor. */
  private readonly largestContribution = computed(() =>
    Math.max(
      0.0001,
      ...(this.linear()?.top_cues ?? []).map(([, weight]) => Math.abs(weight)),
    ),
  );

  protected readonly name = signalName;
  protected readonly state = signalState;
  protected readonly category = categoryName;
  protected readonly feature = featureName;
  protected readonly formatNumber = formatNumber;

  toggle(): void {
    this.open.update((isOpen) => !isOpen);
  }

  cueWidth(weight: number): number {
    return Math.round((Math.abs(weight) / this.largestContribution()) * 100);
  }

  percentage(value: number): number {
    return Math.round(Math.min(1, Math.max(0, value)) * 100);
  }
}
