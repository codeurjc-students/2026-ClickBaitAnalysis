import { HttpErrorResponse } from '@angular/common/http';
import {
  Component,
  DestroyRef,
  ElementRef,
  computed,
  effect,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import {
  FormBuilder,
  ReactiveFormsModule,
  type AbstractControl,
  type ValidationErrors,
} from '@angular/forms';
import { RouterLink } from '@angular/router';

import { ChatService } from '../api/chat.service';
import { NO_RESPONSE, limitMessage } from '../api/errors';
import type { AgentInfo, RecordingInfo } from '../api/models';
import { AnalysisResult } from '../signals/analysis-result';
import { SignalCard } from '../signals/signal-card';
import {
  STORAGE_KEY,
  unfinished,
  onRestore,
  saveNoticeFor,
  asExchanges,
  keepSteps,
  waitFrom,
  historyThatFits,
  forStorage,
  visibleTrace,
  toolUsage,
  stepView,
  type Exchange,
} from './conversation';
import { chatMessage } from './errors';

/** Espeja la validación del backend: recorta antes de mirar si hay algo. */
function notBlank(control: AbstractControl<string>): ValidationErrors | null {
  return control.value.trim() ? null : { blank: true };
}

/**
 * La pantalla del asistente conversacional (R13, R6.10–R6.14, #191).
 *
 * **Sin asistente, se explica por qué** (R6.14): distinguiendo «no está
 * configurado en este despliegue» de «está apagado, se arranca bajo demanda»,
 * y sin campo de texto ni botón que no puedan funcionar.
 *
 * **Con asistente**, cada pregunta se manda con el texto de los intercambios
 * anteriores —el servidor no guarda nada entre turnos— y su conversación se
 * sondea hasta que termina. La traza se pinta según crece: cada herramienta
 * con su resultado, que es de donde sale el veredicto (R13.4), y la narración
 * del modelo al final. Si la narración llega vacía, las tarjetas se ven igual
 * (R6.13).
 *
 * La conversación se guarda en `sessionStorage` (#209): sobrevive a recargar y
 * a cambiar de sección, dura lo que la pestaña y no sale del navegador. Una
 * pregunta que estaba en marcha se vuelve a seguir. El servidor sigue sin
 * guardar nada entre turnos (decidido al definir H5).
 */
@Component({
  selector: 'app-assistant-page',
  imports: [ReactiveFormsModule, RouterLink, AnalysisResult, SignalCard],
  templateUrl: './assistant-page.html',
  styleUrl: './assistant-page.scss',
})
export class AssistantPage {
  private readonly chat = inject(ChatService);
  private readonly destroyRef = inject(DestroyRef);

  // En zoneless el estado VA en señales: en campos normales la vista no se
  // repintaría, y no saltaría ningún error.
  readonly agent = signal<AgentInfo | null>(null);
  readonly checking = signal(true);
  readonly agentError = signal<string | null>(null);
  readonly exchanges = signal<Exchange[]>([]);

  /** Cuántos de los intercambios que se ven están guardados, y si se puede guardar (#209). */
  private readonly saved = signal(0);
  private readonly storage = signal(true);
  readonly saveNotice = computed(() =>
    saveNoticeFor(this.exchanges().length, this.saved(), this.storage()),
  );

  private readonly field = viewChild<ElementRef<HTMLTextAreaElement>>('field');

  // Un grupo aunque tenga un solo campo: sin `formGroup` en el `<form>`,
  // `ngSubmit` no se dispara, y el navegador haría el envío nativo, que
  // recarga la página. Lo cazó el spec antes de verse en producción.
  readonly form = inject(FormBuilder).nonNullable.group({
    message: ['', notBlank],
  });
  readonly message = this.form.controls.message;

  readonly available = computed(
    () => this.agent()?.availability.status === 'available',
  );

  /**
   * Hay una pregunta en marcha. Mientras tanto no se manda otra: la siguiente
   * tiene que llevar esta respuesta en su historial, y la GPU atiende una
   * conversación cada vez de todas formas (#189).
   */
  readonly busy = computed(() => {
    const last = this.exchanges().at(-1);
    return !!last && unfinished(last);
  });

  // La plantilla sólo ve miembros de la clase, no imports del módulo.
  protected readonly view = stepView;
  protected readonly toolUsage = toolUsage;
  protected readonly visibleTrace = visibleTrace;
  protected readonly wait = waitFrom;

  constructor() {
    this.check();
    this.retrieve();
    // Cada cambio de la conversación se guarda (#209).
    effect(() => this.save(this.exchanges()));
  }

  /** Pregunta si el asistente se puede usar ahora. */
  check(): void {
    this.checking.set(true);
    this.agentError.set(null);
    this.chat
      .agent()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (information) => {
          this.agent.set(information);
          this.checking.set(false);
        },
        error: (failure: HttpErrorResponse) => {
          this.agentError.set(
            failure.status === 0
              ? NO_RESPONSE
              : failure.status === 429
                ? limitMessage(failure)
                : `No se pudo saber si el asistente está disponible (${failure.status}).`,
          );
          this.checking.set(false);
        },
      });
  }

  send(): void {
    const information = this.agent();
    if (this.busy() || !information || !this.available()) return;
    if (this.message.invalid) {
      // Sin esto, enviar con el campo vacío no haría nada visible.
      this.message.markAsTouched();
      return;
    }

    const question = this.message.value.trim();
    const history = historyThatFits(
      this.exchanges(),
      information.max_history_chars,
    );
    const index = this.exchanges().length;
    this.exchanges.update((items) => [
      ...items,
      { question, id: null, job: null, error: null, sentAt: Date.now(), readAt: null },
    ]);
    this.message.reset();

    this.chat
      .ask(question, history)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: ({ id }) => {
          // El id se guarda ANTES de la primera lectura: si se sale ahora, con
          // él se puede seguir la pregunta al volver (#209).
          this.update(index, { id });
          this.follow(index, id);
        },
        error: (failure: HttpErrorResponse) => this.onFailure(index, failure),
      });
  }

  /**
   * Vacía la conversación y lo guardado (#209): con la conversación guardada,
   * sería la única forma de empezar otra sin cerrar la pestaña. No con una
   * pregunta en marcha —el servidor seguiría trabajando en algo que ya nadie
   * miraría—, y el foco vuelve al campo de la pregunta.
   */
  startOver(): void {
    if (this.busy()) return;
    this.exchanges.set([]);
    this.field()?.nativeElement.focus();
  }

  /** La condición se usa dos veces: el mensaje y el `aria-invalid`. */
  messageHasError(): boolean {
    return this.message.touched && this.message.invalid;
  }

  /**
   * El día de una grabación como se lee: «2 de diciembre de 2026» (#265). Es
   * un día sin hora, que `Date` toma como medianoche en UTC: se escribe en UTC
   * para que no salga el día anterior en un navegador al oeste de Greenwich.
   */
  recordingDate(recording: RecordingInfo): string {
    return new Date(recording.recorded_at).toLocaleDateString('es-ES', {
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      timeZone: 'UTC',
    });
  }

  /** Sigue una conversación hasta que termina, y va pintando lo que llega. */
  private follow(index: number, id: string): void {
    this.chat
      .follow(id)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        // La hora de cada lectura es la que mueve el «lleva…» de la espera:
        // `follow` emite al menos cada 2 s, así que no hace falta otro
        // temporizador. Los pasos que ya habían llegado se conservan, para que
        // una tarjeta no vuelva sola a como estaba (`keepSteps`).
        next: (job) =>
          this.update(index, {
            job: keepSteps(this.exchanges()[index]?.job ?? null, job),
            readAt: Date.now(),
          }),
        error: (failure: HttpErrorResponse) => this.onFailure(index, failure),
      });
  }

  private onFailure(index: number, failure: HttpErrorResponse): void {
    this.update(index, { error: chatMessage(failure) });
    // Un 503 puede ser que la sesión de GPU se cerró mientras tanto: se vuelve
    // a preguntar, y si es así la pantalla lo explica.
    if (failure.status === 503) this.check();
  }

  /**
   * Lo que dejó guardado la pantalla anterior —al recargar, o al volver a la
   * sección—, y las preguntas que estaban en marcha se vuelven a seguir: el
   * servidor no se enteró de que nadie miraba (#209).
   */
  private retrieve(): void {
    let text: string | null = null;
    try {
      text = sessionStorage.getItem(STORAGE_KEY);
    } catch {
      this.storage.set(false);
    }
    const retrieved = onRestore(asExchanges(text));
    this.exchanges.set(retrieved);
    retrieved.forEach((exchange, index) => {
      if (unfinished(exchange) && exchange.id) this.follow(index, exchange.id);
    });
  }

  /**
   * Guarda la conversación con su tope, y anota cuántos intercambios han cabido
   * para el aviso. Si el navegador no deja —navegación privada, almacenamiento
   * bloqueado o lleno—, la pantalla sigue funcionando y el aviso lo dice.
   */
  private save(items: Exchange[]): void {
    try {
      if (items.length === 0) {
        sessionStorage.removeItem(STORAGE_KEY);
        this.saved.set(0);
      } else {
        const { text, saved } = forStorage(items);
        sessionStorage.setItem(STORAGE_KEY, text);
        this.saved.set(saved);
      }
      this.storage.set(true);
    } catch {
      this.storage.set(false);
    }
  }

  private update(index: number, changes: Partial<Exchange>): void {
    this.exchanges.update((items) =>
      items.map((exchange, position) =>
        position === index ? { ...exchange, ...changes } : exchange,
      ),
    );
  }
}
