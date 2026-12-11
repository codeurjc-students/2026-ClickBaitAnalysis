import { provideHttpClient, HttpErrorResponse } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { ChatService, EVENT_SOURCE, POLL_MS } from './chat.service';
import type { ChatJob } from './models';

/** Una lectura de la conversación, en el estado que se diga. */
function job(status: ChatJob['status']): ChatJob {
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
  let service: ChatService;
  let http: HttpTestingController;

  beforeEach(() => {
    // El sondeo va con `timer`: con el reloj de mentira se adelanta el tiempo
    // en vez de esperarlo, y se ve exactamente cuándo sale cada lectura.
    vi.useFakeTimers();
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(ChatService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
    vi.useRealTimers();
  });

  it('asks /api/agent for availability', () => {
    service.agent().subscribe();
    expect(http.expectOne('/api/agent').request.method).toBe('GET');
  });

  it('sends the message and the history to /api/chat by POST', () => {
    const history = [
      { role: 'user' as const, content: 'Hola' },
      { role: 'assistant' as const, content: '¿Qué titular?' },
    ];
    service.ask('¿Es clickbait?', history).subscribe();

    const request = http.expectOne('/api/chat');
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({
      message: '¿Es clickbait?',
      history: history,
    });
  });

  it('polls every 2 s until the conversation ends, and then stops', () => {
    const seen: string[] = [];
    let finished = false;
    service.follow('abc').subscribe({
      next: (reading) => seen.push(reading.status),
      complete: () => (finished = true),
    });

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(job('queued'));
    vi.advanceTimersByTime(POLL_MS);
    http.expectOne('/api/chat/abc').flush(job('running'));
    vi.advanceTimersByTime(POLL_MS);
    http.expectOne('/api/chat/abc').flush(job('done'));

    // Terminada, no se vuelve a preguntar por ella.
    vi.advanceTimersByTime(POLL_MS * 5);
    http.expectNone('/api/chat/abc');
    expect(seen).toEqual(['queued', 'running', 'done']);
    expect(finished).toBe(true);
  });

  it('on a 429 it waits what Retry-After says and keeps reading', () => {
    const seen: string[] = [];
    service.follow('abc').subscribe((reading) => seen.push(reading.status));

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(
      { detail: 'Demasiadas peticiones.' },
      { status: 429, statusText: 'Too Many Requests', headers: { 'Retry-After': '3' } },
    );

    // Ni un segundo antes de lo pedido, aunque el intervalo del sondeo pase.
    vi.advanceTimersByTime(2999);
    http.expectNone('/api/chat/abc');
    vi.advanceTimersByTime(1);
    http.expectOne('/api/chat/abc').flush(job('done'));

    expect(seen).toEqual(['done']);
  });

  it('an expired conversation stops the polling with its 404', () => {
    let failure: HttpErrorResponse | null = null;
    service.follow('abc').subscribe({
      error: (error: HttpErrorResponse) => (failure = error),
    });

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(
      { detail: 'No hay ninguna conversación con ese id; puede que haya caducado.' },
      { status: 404, statusText: 'Not Found' },
    );

    vi.advanceTimersByTime(POLL_MS * 3);
    http.expectNone('/api/chat/abc');
    expect(failure).not.toBeNull();
    expect((failure as HttpErrorResponse | null)?.status).toBe(404);
  });
});

/** Un `EventSource` de mentira, que emite cuando la prueba dice. */
class FakeEvents {
  static open: FakeEvents[] = [];
  readonly listeners = new Map<string, (event: MessageEvent<string>) => void>();
  onerror: (() => void) | null = null;
  closed = false;

  constructor(readonly url: string) {
    FakeEvents.open.push(this);
  }

  addEventListener(kind: string, listener: (event: MessageEvent<string>) => void): void {
    this.listeners.set(kind, listener);
  }

  close(): void {
    this.closed = true;
  }

  emit(kind: string, payload: unknown): void {
    this.listeners.get(kind)?.(new MessageEvent(kind, { data: JSON.stringify(payload) }));
  }
}

describe('ChatService, with events', () => {
  let service: ChatService;
  let http: HttpTestingController;

  beforeEach(() => {
    vi.useFakeTimers();
    FakeEvents.open = [];
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: EVENT_SOURCE, useValue: FakeEvents as unknown as typeof EventSource },
      ],
    });
    service = TestBed.inject(ChatService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    http.verify();
    vi.useRealTimers();
  });

  it('emits each job, and each live merged into the last one; when done, it closes', () => {
    const seen: [string, string | null][] = [];
    let finished = false;
    service.follow('abc').subscribe({
      next: (reading) => seen.push([reading.status, reading.live?.text ?? null]),
      complete: () => (finished = true),
    });
    const [source] = FakeEvents.open;
    expect(source.url).toBe('/api/chat/abc/events');

    source.emit('job', job('running'));
    source.emit('live', { round: 1, text: '', thinking_tokens: 3 });
    source.emit('live', { round: 1, text: 'Es', thinking_tokens: 3 });
    source.emit('job', job('done'));

    expect(seen).toEqual([
      ['running', null],
      ['running', ''],
      ['running', 'Es'],
      ['done', null],
    ]);
    // Cerrado por la pantalla, antes de que el servidor corte: si no, el
    // navegador volvería a conectar.
    expect(source.closed).toBe(true);
    expect(finished).toBe(true);
    http.expectNone('/api/chat/abc');
  });

  it('with no news, it repeats the last one every 2 s, so the wait moves on', () => {
    const seen: string[] = [];
    const subscription = service.follow('abc').subscribe((reading) => seen.push(reading.status));
    const [source] = FakeEvents.open;

    source.emit('job', job('queued'));
    vi.advanceTimersByTime(POLL_MS * 2);
    expect(seen).toEqual(['queued', 'queued', 'queued']);

    subscription.unsubscribe();
    expect(source.closed).toBe(true);
    vi.advanceTimersByTime(POLL_MS * 2);
    expect(seen).toHaveLength(3);
  });

  it('if the events fail before the end, it keeps polling', () => {
    const seen: string[] = [];
    let finished = false;
    service.follow('abc').subscribe({
      next: (reading) => seen.push(reading.status),
      complete: () => (finished = true),
    });
    const [source] = FakeEvents.open;

    source.emit('job', job('running'));
    source.onerror?.();
    expect(source.closed).toBe(true);

    vi.advanceTimersByTime(0);
    http.expectOne('/api/chat/abc').flush(job('done'));
    expect(seen).toEqual(['running', 'done']);
    expect(finished).toBe(true);
  });
});
