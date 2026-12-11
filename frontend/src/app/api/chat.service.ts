/**
 * Cliente de `POST /chat`, `GET /chat/{job_id}`, sus eventos y `GET /agent`
 * (#189, #191).
 *
 * Una conversación no se pide y se espera: `POST /chat` responde al instante
 * con un id, y la respuesta se va recibiendo mientras el agente trabaja, porque
 * un bucle con el 27B tarda de 13 a 36 s y la traza crece entretanto. `follow`
 * la escucha por `GET /chat/{job_id}/events`, y si no puede, la sondea.
 *
 * Como los demás servicios: los componentes inyectan esto y nunca
 * `HttpClient` a pelo, así que las rutas viven en un único sitio.
 */
import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Injectable, InjectionToken, inject } from '@angular/core';
import { Observable, catchError, exhaustMap, retry, takeWhile, throwError, timer } from 'rxjs';

import { API } from './base';
import type {
  AgentInfo,
  ChatAccepted,
  ChatBody,
  ChatJob,
  LiveRound,
  Turn,
} from './models';

/**
 * Cada cuánto se lee una conversación en marcha (decidido en #189).
 *
 * Va en el presupuesto general del limitador, 60 por minuto y cliente: a 2 s
 * son 30, así que quedan otras 30 para lo demás. Un bucle de 36 s son 18
 * lecturas; medido en la máquina 1, entre 15 y 33 por conversación.
 */
export const POLL_MS = 2000;

/** Si un 429 llega sin `Retry-After`, cuánto esperar antes de volver a leer. */
const DEFAULT_WAIT_MS = 5000;

/**
 * El `EventSource` del navegador, o `undefined` si no lo tiene. Inyectado para
 * poder falsearlo en las pruebas: jsdom no lo tiene, y sin él se sondea.
 */
export const EVENT_SOURCE = new InjectionToken<typeof EventSource | undefined>(
  'FUENTE_DE_EVENTOS',
  { providedIn: 'root', factory: () => globalThis.EventSource },
);

@Injectable({ providedIn: 'root' })
export class ChatService {
  private readonly http = inject(HttpClient);
  private readonly EventSourceCtor = inject(EVENT_SOURCE);

  /**
   * Si el asistente se puede usar ahora, su ficha, su prompt y el tope del
   * historial. Barato de pedir: que no haya nadie escuchando se sabe en
   * 0,2 ms (#181), y por eso no se cachea.
   */
  agent(): Observable<AgentInfo> {
    return this.http.get<AgentInfo>(`${API}/agent`);
  }

  /**
   * Manda un mensaje con el texto de los turnos anteriores, y devuelve el id
   * de la conversación aceptada. El servidor no guarda nada entre turnos: el
   * historial es de quien llama, y tiene que caber en `max_history_chars`.
   *
   * **Un 503 no es un fallo de la petición**: el asistente no está disponible
   * o está atendiendo otras conversaciones, y el `detail` dice cuál con una
   * frase que se puede enseñar tal cual.
   */
  ask(message: string, history: Turn[]): Observable<ChatAccepted> {
    const body: ChatBody = { message: message, history: history };
    return this.http.post<ChatAccepted>(`${API}/chat`, body);
  }

  /** La conversación tal como está ahora. 404 si no existe o ya caducó. */
  read(id: string): Observable<ChatJob> {
    return this.http.get<ChatJob>(`${API}/chat/${encodeURIComponent(id)}`);
  }

  /**
   * La conversación según avanza, hasta que termina: la última emisión es la
   * que trae `done`.
   *
   * Escucha sus eventos, y si no puede —un navegador sin `EventSource`, o la
   * conexión falla antes de terminar: un proxy, la red, un 404, un 429—
   * **vuelve a sondear**, que sabe qué hacer con cada uno de esos fallos.
   */
  follow(id: string): Observable<ChatJob> {
    if (!this.EventSourceCtor) return this.poll(id);
    return this.listen(id, this.EventSourceCtor).pipe(catchError(() => this.poll(id)));
  }

  /**
   * Los eventos de la conversación: cada `job` tal cual, y cada `live`
   * fundido en el último `job`. Sin novedades, repite el último cada
   * `POLL_MS`, porque la pantalla mueve su «lleva…» con cada emisión; en
   * cola o con una herramienta lenta no llegaría nada durante segundos.
   *
   * Se cierra al recibir `done`, antes de que el servidor corte: si no, el
   * navegador lo tomaría por un fallo y volvería a conectar.
   */
  private listen(id: string, Source: typeof EventSource): Observable<ChatJob> {
    return new Observable<ChatJob>((subscriber) => {
      const source = new Source(`${API}/chat/${encodeURIComponent(id)}/events`);
      let last: ChatJob | null = null;
      const emit = (job: ChatJob) => subscriber.next((last = job));
      const repeat = setInterval(() => last && subscriber.next(last), POLL_MS);

      source.addEventListener('job', (event) => {
        const job = JSON.parse((event as MessageEvent<string>).data) as ChatJob;
        emit(job);
        if (job.status === 'done') {
          source.close();
          subscriber.complete();
        }
      });
      source.addEventListener('live', (event) => {
        const round = JSON.parse((event as MessageEvent<string>).data) as LiveRound;
        if (last) emit({ ...last, live: round });
      });
      source.onerror = () => subscriber.error(new Error('Sin eventos de la conversación.'));

      return () => {
        source.close();
        clearInterval(repeat);
      };
    });
  }

  /**
   * Lee la conversación cada `POLL_MS` hasta que termina, y emite cada
   * lectura: la última es la que trae `done`.
   *
   * - `exhaustMap` y no `switchMap`: si una lectura tarda más que el
   *   intervalo, la siguiente se salta en vez de cancelar la que está en
   *   camino. Así no se amontonan peticiones sobre una conexión lenta.
   * - **Un 429 no corta la conversación**: se espera lo que diga
   *   `Retry-After` y se vuelve a leer. Ese límite es del RITMO, no de la
   *   conversación, que sigue avanzando en el servidor mientras tanto.
   * - Cualquier otro fallo —el 404 de una conversación caducada, la API
   *   caída— sí corta, y lo cuenta quien se suscribe.
   */
  private poll(id: string): Observable<ChatJob> {
    return timer(0, POLL_MS).pipe(
      exhaustMap(() =>
        this.read(id).pipe(
          retry({
            delay: (failure: unknown) =>
              failure instanceof HttpErrorResponse && failure.status === 429
                ? timer(waitFrom(failure))
                : throwError(() => failure),
          }),
        ),
      ),
      takeWhile((job) => job.status !== 'done', true),
    );
  }
}

/** Lo que pide esperar un 429, en milisegundos. */
function waitFrom(failure: HttpErrorResponse): number {
  const seconds = Number(failure.headers.get('Retry-After'));
  return Number.isFinite(seconds) && seconds > 0
    ? seconds * 1000
    : DEFAULT_WAIT_MS;
}
