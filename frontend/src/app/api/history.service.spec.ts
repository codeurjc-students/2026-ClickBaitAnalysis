import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { HistoryService } from './history.service';
import type { HistoryResult } from './models';

/** Una página vacía, con la retención que publica el backend. */
const PAGE: HistoryResult = {
  items: [],
  total: 0,
  limit: 20,
  offset: 0,
  retention: { max_entries: 500, max_days: 30 },
};

describe('HistoryService', () => {
  let service: HistoryService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(HistoryService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('requests the first page without parameters when there are no filters', () => {
    service.page().subscribe();

    const request = http.expectOne('/api/history');
    expect(request.request.method).toBe('GET');
    expect(request.request.urlWithParams).toBe('/api/history');

    request.flush(PAGE);
  });

  it('sends the filters that have a value', () => {
    service.page({ kind: 'analysis', verdict: 'deceptive', limit: 50, offset: 20 }).subscribe();

    const request = http.expectOne(
      (candidate) => candidate.url === '/api/history',
    );
    expect(request.request.params.get('kind')).toBe('analysis');
    expect(request.request.params.get('verdict')).toBe('deceptive');
    expect(request.request.params.get('limit')).toBe('50');
    expect(request.request.params.get('offset')).toBe('20');

    request.flush(PAGE);
  });

  // Mandar `verdict=` vacío no es no filtrar: el backend lo tomaría como un
  // filtro por la cadena vacía y devolvería cero entradas.
  it('a filter without a value does not travel', () => {
    service.page({ kind: 'tool', verdict: '', tool: null, since: undefined }).subscribe();

    const request = http.expectOne(
      (candidate) => candidate.url === '/api/history',
    );
    expect(request.request.urlWithParams).toBe('/api/history?kind=tool');

    request.flush(PAGE);
  });

  it('an entry is requested by its id', () => {
    service.entry(42).subscribe();

    const request = http.expectOne('/api/history/42');
    expect(request.request.method).toBe('GET');

    request.flush({
      id: 42,
      created_at: '2026-09-06T09:00:00Z',
      kind: 'analysis',
      origin: 'api',
      status: 'ok',
      payload: {},
    });
  });

  // MEDIDO, y salió al revés de lo que supuse: `HttpParams` SÍ codifica el `+`
  // como `%2B`, así que una fecha con desfase llega entera. El aviso del
  // contrato —en una cadena de consulta un `+` es un ESPACIO— vale para URLs
  // escritas a mano, no para esta vía.
  //
  // El test lo fija porque el día que alguien cambie el codificador el síntoma
  // sería un 422 intermitente, sufrido sólo por quien esté en un huso con
  // desfase distinto de cero.
  it('encodes the + of a date with an offset, which is what saves it', () => {
    service.page({ since: '2026-09-06T00:00:00+02:00' }).subscribe();

    const request = http.expectOne(
      (candidate) => candidate.url === '/api/history',
    );
    expect(request.request.urlWithParams).toContain('%2B02:00');
    // El valor de dentro no se toca: lo codificado es la URL, no el parámetro.
    expect(request.request.params.get('since')).toBe('2026-09-06T00:00:00+02:00');

    request.flush(PAGE);
  });

  it('the safe way to send a date is toISOString', () => {
    const from = new Date(Date.UTC(2026, 8, 6, 0, 0, 0));
    service.page({ since: from.toISOString() }).subscribe();

    const request = http.expectOne(
      (candidate) => candidate.url === '/api/history',
    );
    expect(request.request.params.get('since')).toBe('2026-09-06T00:00:00.000Z');
    expect(request.request.urlWithParams).not.toContain('+');

    request.flush(PAGE);
  });
});
