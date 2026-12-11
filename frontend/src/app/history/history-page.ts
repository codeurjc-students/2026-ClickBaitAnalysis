import { HttpErrorResponse } from '@angular/common/http';
import { Component, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import type { Subscription } from 'rxjs';

import { limitMessage, NO_RESPONSE } from '../api/errors';
import { HistoryService } from '../api/history.service';
import type {
  HistoryEntry,
  HistoryKind,
  HistoryResult,
  OverallVerdict,
  RetentionPolicy,
} from '../api/models';
import { asAnalysis, executionLanguage, headlineLanguage } from '../signals/shapes';
import { verdictName } from '../signals/vocabulary';

/** Entradas por página. El contrato admite hasta 100. */
const SIZE = 20;

/**
 * Los veredictos que ofrece el filtro.
 *
 * Escritos aquí y no derivados de la página cargada: la primera página no
 * contiene necesariamente los cinco, y un filtro que sólo ofrece lo que ya se ve
 * no sirve para buscar. El tipo es la salvaguarda — si el backend renombra uno,
 * esto deja de compilar. Lo que NO caza es que añada un sexto: la lista se
 * quedaría corta en silencio.
 */
const VERDICTS: OverallVerdict[] = [
  'deceptive',
  'stylistic_clickbait',
  'factual',
  'ambiguous',
  'no_data',
];

/**
 * Estados de ejecución. Aquí no hay salvaguarda de tipos, y conviene decirlo:
 * `status` es una cadena libre en el contrato, así que estos dos valores salen
 * de leer las llamadas a `history.record()` en `app.py`.
 */
const STATES = ['ok', 'error'];

function failureMessage(failure: HttpErrorResponse): string {
  if (failure.status === 0) return NO_RESPONSE;
  if (failure.status === 429) return limitMessage(failure);
  if (failure.status === 422) {
    return 'Los filtros no son válidos. Prueba a limpiarlos.';
  }
  if (failure.status >= 500) {
    return `La API falló al leer el historial (${failure.status}).`;
  }
  return `No se pudo cargar el historial (${failure.status}).`;
}

/**
 * Pantalla de Historial: qué se ha analizado antes, y volver a verlo (R6.5).
 *
 * Lo que hace esta pantalla posible es una decisión del backend: cada entrada
 * guarda la respuesta COMPLETA, no un resumen, así que volver a un análisis no
 * lo reejecuta — y reejecutarlo, además de tardar, podría dar otro resultado,
 * porque las señales remotas no son deterministas.
 */
@Component({
  selector: 'app-history-page',
  imports: [RouterLink],
  templateUrl: './history-page.html',
  styleUrl: './history-page.scss',
})
export class HistoryPage {
  private readonly history = inject(HistoryService);

  readonly page = signal<HistoryResult | null>(null);
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);

  // Cadena vacía = sin filtrar. Es lo que devuelve un `<select>` en su opción
  // «todas», y el servicio ya sabe que lo vacío no viaja.
  readonly kind = signal<HistoryKind | ''>('');
  readonly verdict = signal('');
  readonly status = signal('');
  readonly offset = signal(0);

  /** Qué ejecución suelta tiene su payload desplegado. */
  readonly open = signal<number | null>(null);

  readonly entries = computed(() => this.page()?.items ?? []);
  readonly total = computed(() => this.page()?.total ?? 0);

  readonly from = computed(() => (this.total() === 0 ? 0 : this.offset() + 1));
  readonly to = computed(() =>
    Math.min(this.offset() + SIZE, this.total()),
  );
  readonly hasPrevious = computed(() => this.offset() > 0);
  readonly hasNext = computed(() => this.offset() + SIZE < this.total());

  protected readonly verdicts = VERDICTS;
  protected readonly states = STATES;
  protected readonly verdictName = verdictName;

  constructor() {
    this.load();
  }

  /**
   * La petición de la página que se está cargando, para cancelarla si se pide
   * otra. No es una señal porque la plantilla no la lee: lo que pinta es
   * `loading`.
   */
  private inFlight: Subscription | null = null;

  /**
   * Pide la página que dicen los filtros y el desplazamiento de ahora.
   *
   * Con otra carga en vuelo, la CANCELA y pide esta: `filter` y `move` ya
   * han cambiado los parámetros, y la respuesta vieja pintaría otra página
   * bajo sus rótulos. Hasta la revisión de antes de congelar se ignoraba la
   * nueva, y un doble clic en «Siguientes» enseñaba las entradas 21–40 bajo
   * «Mostrando 41–50 de 50». Al cancelar la suscripción, `HttpClient` corta
   * la petición.
   */
  load(): void {
    this.inFlight?.unsubscribe();

    this.loading.set(true);
    this.error.set(null);

    this.inFlight = this.history
      .page({
        limit: SIZE,
        offset: this.offset(),
        kind: this.kind() || undefined,
        verdict: this.verdict() || undefined,
        status: this.status() || undefined,
      })
      .subscribe({
        next: (page) => {
          this.page.set(page);
          this.loading.set(false);
        },
        error: (failure: HttpErrorResponse) => {
          this.error.set(failureMessage(failure));
          this.loading.set(false);
        },
      });
  }

  /**
   * Cambiar un filtro vuelve a la primera página.
   *
   * Sin esto, filtrar desde la página 3 puede dejar la pantalla vacía sobre un
   * resultado que sí tiene entradas — y parece que el filtro no encontró nada.
   */
  filter(field: 'kind' | 'verdict' | 'status', event: Event): void {
    const value = (event.target as HTMLSelectElement).value;

    if (field === 'kind') this.kind.set(value as HistoryKind | '');
    if (field === 'verdict') this.verdict.set(value);
    if (field === 'status') this.status.set(value);

    this.offset.set(0);
    this.open.set(null);
    this.load();
  }

  move(jump: number): void {
    this.offset.update((current) => Math.max(0, current + jump * SIZE));
    this.open.set(null);
    this.load();
  }

  toggle(id: number): void {
    this.open.update((current) => (current === id ? null : id));
  }

  /** Fecha local. El backend serializa en UTC con sufijo `Z`, comprobado. */
  dateOf(entry: HistoryEntry): string {
    return new Date(entry.created_at).toLocaleString('es-ES', {
      dateStyle: 'short',
      timeStyle: 'short',
    });
  }

  /**
   * El idioma del titular de una fila, para su `lang` (#229): el que guardó su
   * respuesta. Un análisis lo dice en `language`; una ejecución suelta, desde
   * #230, en la salida de la señal (`data.language`). Lo guardado antes no lo
   * dice, y queda en «en»; una ejecución sin salida, en `und`
   * (`executionLanguage` dice por qué).
   *
   * Se distingue por la forma del `payload` y no por `kind`, como hace
   * `asAnalysis`: lo que importa es qué se puede leer, no qué se pidió.
   */
  language(entry: HistoryEntry): string {
    const analysis = asAnalysis(entry.payload);
    return analysis ? headlineLanguage(analysis) : executionLanguage(entry.payload);
  }

  rawOf(entry: HistoryEntry): string {
    return JSON.stringify(entry.payload, null, 2);
  }

  /**
   * La retención, en una frase.
   *
   * Se enseña porque **la poda es invisible**: quien analizó algo hace cuarenta
   * días y no lo encuentra no piensa «se habrá podado», piensa que la
   * aplicación perdió sus datos. Y sale de la respuesta, no de constantes de
   * aquí, para que no prometa 30 días el día que cambie el `.env`.
   */
  retention(policy: RetentionPolicy): string {
    const parts: string[] = [];
    if (policy.max_entries > 0) {
      parts.push(`las últimas ${policy.max_entries.toLocaleString('es-ES')} entradas`);
    }
    if (policy.max_days > 0) parts.push(`los últimos ${policy.max_days} días`);

    if (parts.length === 0) return 'Se conserva todo el historial.';
    return `Se conservan ${parts.join(' y ')}; lo anterior se borra solo.`;
  }
}
