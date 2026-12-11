import { HttpErrorResponse } from '@angular/common/http';
import { Component, computed, effect, inject, input, signal } from '@angular/core';
import {
  FormBuilder,
  ReactiveFormsModule,
  type AbstractControl,
  type ValidationErrors,
} from '@angular/forms';

import { Router } from '@angular/router';

import { AnalyzeService } from '../api/analyze.service';
import { HistoryService } from '../api/history.service';
import { asAnalysis, headlineLanguage, type SavedAnalysis } from '../signals/shapes';
import { AnalysisResult } from '../signals/analysis-result';
import { errorMessage } from './errors';

/** Espeja `NonBlankStr` del backend: recorta antes de medir. */
function notBlank(control: AbstractControl<string>): ValidationErrors | null {
  return control.value.trim() ? null : { blank: true };
}

@Component({
  selector: 'app-analysis-page',
  imports: [ReactiveFormsModule, AnalysisResult],
  templateUrl: './analysis-page.html',
  styleUrl: './analysis-page.scss',
})
export class AnalysisPage {
  private readonly analyze = inject(AnalyzeService);
  private readonly history = inject(HistoryService);
  private readonly router = inject(Router);

  readonly form = inject(FormBuilder).nonNullable.group({
    headline: ['', notBlank],
    content: [''],
  });

  // En zoneless el estado VA en señales: en campos normales la vista no se
  // repintaría, y no saltaría ningún error.
  readonly sending = signal(false);
  readonly error = signal<string | null>(null);
  readonly result = signal<SavedAnalysis | null>(null);

  /** El idioma del titular analizado, para su `lang` (#229). */
  readonly language = computed(() => headlineLanguage(this.result()));

  /**
   * Id de la entrada del historial en la que quedó este análisis (#133).
   *
   * Va en una señal aparte y no dentro de `result` para que la plantilla
   * siga viendo el análisis directamente. Puede ser `null` —el registro falla y
   * el análisis sigue siendo válido—, así que nada puede depender de él.
   *
   * Hoy no se pinta: existe para que la futura ruta `/analysis/:id` sea
   * aditiva, que es como #127 dejó preparado este componente.
   */
  readonly analysisId = signal<number | null>(null);

  /**
   * Id de la entrada que se está viendo, cuando se llega por `/analysis/:id`.
   *
   * Llega del ROUTER y no de un padre: lo enlaza `withComponentInputBinding()`
   * en `app.config.ts`. Sin id, la pantalla es el formulario de siempre.
   */
  readonly id = input<string>();

  /** Cuándo se guardó lo que se está viendo. `null` si es de ahora mismo. */
  readonly savedAt = signal<string | null>(null);

  readonly savedDate = computed(() => {
    const when = this.savedAt();
    if (!when) return null;
    // El backend serializa en UTC con sufijo `Z`, comprobado contra la
    // base local: sin la Z, `new Date` lo leería como hora local.
    return new Date(when).toLocaleString('es-ES', {
      dateStyle: 'long',
      timeStyle: 'short',
    });
  });

  constructor() {
    // Un `effect` y no una carga en el constructor porque el id puede CAMBIAR
    // sin que el componente se destruya: navegar de /analysis/28 a /analysis/29
    // reutiliza esta instancia, y el constructor no se ejecuta otra vez.
    effect(() => {
      const identifier = this.id();
      if (identifier) this.retrieve(Number(identifier));
    });
  }

  /**
   * Recupera un análisis guardado en vez de reejecutarlo.
   *
   * El payload se COMPRUEBA, no se castea: el historial guarda respuestas de
   * versiones anteriores del contrato. Si no encaja, se dice — y el JSON crudo
   * sigue estando a mano en la pantalla del historial.
   */
  private retrieve(id: number): void {
    this.sending.set(true);
    this.error.set(null);

    this.history.entry(id).subscribe({
      next: (entry) => {
        const analysis = asAnalysis(entry.payload);

        if (analysis) {
          this.result.set(analysis);
          this.analysisId.set(entry.id);
          this.savedAt.set(entry.created_at);
        } else {
          this.error.set(
            'Esa entrada no tiene forma de análisis. Se puede ver en crudo desde el historial.',
          );
        }
        this.sending.set(false);
      },
      error: (failure: HttpErrorResponse) => {
        // El 404 tiene mensaje propio porque aquí NO es una rareza: la
        // retención borra las entradas viejas, así que un enlace guardado deja
        // de existir por funcionamiento normal. Decir "no se pudo cargar"
        // sonaría a avería.
        this.error.set(
          failure.status === 404
            ? 'Ese análisis ya no está en el historial: la retención borra las entradas más viejas.'
            : errorMessage(failure),
        );
        this.sending.set(false);
      },
    });
  }

  submit(): void {
    // Dos envíos son dos ejecuciones de los modelos y dos entradas de historial.
    if (this.sending()) return;
    if (this.form.invalid) {
      // Sin esto, pulsar Analizar con el campo vacío no haría nada visible.
      this.form.controls.headline.markAsTouched();
      return;
    }

    const { headline, content } = this.form.getRawValue();
    this.sending.set(true);
    this.error.set(null);

    this.analyze
      // Sin cuerpo se omite la clave entera, que es lo que deja la incoherencia
      // en `not_applicable`. Mandar "" sería otra cosa: un cuerpo vacío.
      .analyze({
        headline: headline.trim(),
        content: content.trim() || undefined,
      })
      .subscribe({
        next: (response) => {
          // El sobre se abre AQUÍ y sólo aquí: es el precio de llevar el id al
          // lado del análisis, y se paga una vez.
          this.result.set(response.analysis);
          this.analysisId.set(response.id ?? null);
          this.sending.set(false);
        },
        error: (failure: HttpErrorResponse) => {
          this.error.set(errorMessage(failure));
          this.sending.set(false);
        },
      });
  }

  newAnalysis(): void {
    // Viendo algo guardado, volver al formulario es CAMBIAR DE RUTA: limpiar
    // las señales dejaría la URL diciendo /analysis/29 sobre una pantalla
    // vacía, y recargar traería de vuelta el análisis viejo.
    if (this.savedAt()) {
      void this.router.navigate(['/analyze']);
      return;
    }

    this.savedAt.set(null);
    this.result.set(null);
    this.analysisId.set(null);
    this.error.set(null);
    this.form.reset();
  }

  useExample(headline: string): void {
    this.form.controls.headline.setValue(headline);
  }

  /** La condición se usa dos veces: el mensaje y el `aria-invalid`. */
  headlineHasError(): boolean {
    const control = this.form.controls.headline;
    return control.touched && control.invalid;
  }
}
