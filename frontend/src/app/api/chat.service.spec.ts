import { provideHttpClient, HttpErrorResponse } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { ChatService, FUENTE_DE_EVENTOS, SONDEO_MS } from './chat.service';
import type { ChatJob } from './models';

/** Una lectura de la conversación, en el estado que se diga. */
function trabajo(status: ChatJob['status']): ChatJob {
  return {
    id: 'abc',
    status,
    created_at: '2026-09-28T10:00:00Z',
    steps: [],
    result:
      status === 'done'
        ? { status: 'answered', answer: 'Hecho.', detail: null, rounds: 1, total_s: 4 }
        : null,
  };
}

describe('ChatService', () => {
  let servicio: ChatService;
  let http: HttpTestingController;

  beforeEach(() => {
    // El sondeo va con `timer`: con el reloj de mentira se adelanta el tiempo
    // en vez de esperarlo, y se ve exactamente cuándo sale cada lectura.
    vi.useFakeTimers();
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    servicio = TestBed.inject(ChatService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
    vi.useRealTimers();
  });

  it('pregunta la disponibilidad a /api/agent', () => {
    servicio.agente().subscribe();
    expect(http.expectOne('/api/agent').request.method).toBe('GET');
  });

  it('manda el mensaje y el historial a /api/chat por POST', () => {
    const historial = [
      { role: 'user' as const, content: 'Hola' },
      { role: 'assistant' as const, content: '¿Qué titular?' },
    ];
    servicio.preguntar('¿Es clickbait?', historial).subscribe();

    const peticion = http.expectOne('/api/chat');
    expect(peticion.request.method).toBe('POST');
    expect(peticion.request.body).toEqual({
      message: '¿Es clickbait?',
      history: historial,
    });
  });

  it('sondea cada 2 s hasta que la conversación termina, y entonces para', () => {
    const vistos: string[] = [];
    let terminado = false;
    servicio.seguir('abc').subscribe({
      next: (lectura) => vistos.push(lectura.status),
      complete: () => (terminado = true),
    });

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(trabajo('queued'));
    vi.advanceTimersByTime(SONDEO_MS);
    http.expectOne('/api/chat/abc').flush(trabajo('running'));
    vi.advanceTimersByTime(SONDEO_MS);
    http.expectOne('/api/chat/abc').flush(trabajo('done'));

    // Terminada, no se vuelve a preguntar por ella.
    vi.advanceTimersByTime(SONDEO_MS * 5);
    http.expectNone('/api/chat/abc');
    expect(vistos).toEqual(['queued', 'running', 'done']);
    expect(terminado).toBe(true);
  });

  it('ante un 429 espera lo que diga Retry-After y sigue leyendo', () => {
    const vistos: string[] = [];
    servicio.seguir('abc').subscribe((lectura) => vistos.push(lectura.status));

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(
      { detail: 'Demasiadas peticiones.' },
      { status: 429, statusText: 'Too Many Requests', headers: { 'Retry-After': '3' } },
    );

    // Ni un segundo antes de lo pedido, aunque el intervalo del sondeo pase.
    vi.advanceTimersByTime(2999);
    http.expectNone('/api/chat/abc');
    vi.advanceTimersByTime(1);
    http.expectOne('/api/chat/abc').flush(trabajo('done'));

    expect(vistos).toEqual(['done']);
  });

  it('una conversación caducada corta el sondeo con su 404', () => {
    let fallo: HttpErrorResponse | null = null;
    servicio.seguir('abc').subscribe({
      error: (error: HttpErrorResponse) => (fallo = error),
    });

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(
      { detail: 'No hay ninguna conversación con ese id; puede que haya caducado.' },
      { status: 404, statusText: 'Not Found' },
    );

    vi.advanceTimersByTime(SONDEO_MS * 3);
    http.expectNone('/api/chat/abc');
    expect(fallo).not.toBeNull();
    expect((fallo as HttpErrorResponse | null)?.status).toBe(404);
  });
});

/** Un `EventSource` de mentira, que emite cuando la prueba dice. */
class EventosFalsos {
  static abiertos: EventosFalsos[] = [];
  readonly oyentes = new Map<string, (evento: MessageEvent<string>) => void>();
  onerror: (() => void) | null = null;
  cerrado = false;

  constructor(readonly url: string) {
    EventosFalsos.abiertos.push(this);
  }

  addEventListener(tipo: string, oyente: (evento: MessageEvent<string>) => void): void {
    this.oyentes.set(tipo, oyente);
  }

  close(): void {
    this.cerrado = true;
  }

  emitir(tipo: string, dato: unknown): void {
    this.oyentes.get(tipo)?.(new MessageEvent(tipo, { data: JSON.stringify(dato) }));
  }
}

describe('ChatService, con eventos', () => {
  let servicio: ChatService;
  let http: HttpTestingController;

  beforeEach(() => {
    vi.useFakeTimers();
    EventosFalsos.abiertos = [];
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: FUENTE_DE_EVENTOS, useValue: EventosFalsos as unknown as typeof EventSource },
      ],
    });
    servicio = TestBed.inject(ChatService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
    vi.useRealTimers();
  });

  it('emite cada job, y cada live fundido en el último; al terminar, cierra', () => {
    const vistos: [string, string | null][] = [];
    let terminado = false;
    servicio.seguir('abc').subscribe({
      next: (lectura) => vistos.push([lectura.status, lectura.live?.text ?? null]),
      complete: () => (terminado = true),
    });
    const [fuente] = EventosFalsos.abiertos;
    expect(fuente.url).toBe('/api/chat/abc/events');

    fuente.emitir('job', trabajo('running'));
    fuente.emitir('live', { round: 1, text: '', thinking_tokens: 3 });
    fuente.emitir('live', { round: 1, text: 'Es', thinking_tokens: 3 });
    fuente.emitir('job', trabajo('done'));

    expect(vistos).toEqual([
      ['running', null],
      ['running', ''],
      ['running', 'Es'],
      ['done', null],
    ]);
    // Cerrado por la pantalla, antes de que el servidor corte: si no, el
    // navegador volvería a conectar.
    expect(fuente.cerrado).toBe(true);
    expect(terminado).toBe(true);
    http.expectNone('/api/chat/abc');
  });

  it('sin novedades, repite la última cada 2 s, para que la espera avance', () => {
    const vistos: string[] = [];
    const suscripcion = servicio.seguir('abc').subscribe((lectura) => vistos.push(lectura.status));
    const [fuente] = EventosFalsos.abiertos;

    fuente.emitir('job', trabajo('queued'));
    vi.advanceTimersByTime(SONDEO_MS * 2);
    expect(vistos).toEqual(['queued', 'queued', 'queued']);

    suscripcion.unsubscribe();
    expect(fuente.cerrado).toBe(true);
    vi.advanceTimersByTime(SONDEO_MS * 2);
    expect(vistos).toHaveLength(3);
  });

  it('si los eventos fallan antes de terminar, sigue sondeando', () => {
    const vistos: string[] = [];
    let terminado = false;
    servicio.seguir('abc').subscribe({
      next: (lectura) => vistos.push(lectura.status),
      complete: () => (terminado = true),
    });
    const [fuente] = EventosFalsos.abiertos;

    fuente.emitir('job', trabajo('running'));
    fuente.onerror?.();
    expect(fuente.cerrado).toBe(true);

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(trabajo('done'));
    expect(vistos).toEqual(['running', 'done']);
    expect(terminado).toBe(true);
  });
});
