import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { AnalyzeService } from './analyze.service';
import type { AnalyzeResult } from './models';

/**
 * Respuesta mínima que sigue validando contra el contrato: el sobre con su id y
 * un análisis sin señales con `no_data`, que es lo que devuelve el backend
 * cuando ninguna llegó a pronunciarse. Aquí no se prueba el análisis, sólo el
 * transporte.
 */
const RESPONSE: AnalyzeResult = {
  id: 42,
  analysis: {
    headline: 'Un titular',
    content: null,
    language: 'en',
    signals: [],
    dimensions: [],
    verdict: 'no_data',
  },
};

describe('AnalyzeService', () => {
  let service: AnalyzeService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(AnalyzeService);
    http = TestBed.inject(HttpTestingController);
  });

  // Falla si quedó alguna petición sin atender: es lo que destapa un envío
  // duplicado, que en esta API significa dos análisis y dos entradas de
  // historial.
  afterEach(() => http.verify());


  it('sends the headline to /api/analyze by POST', () => {
    service.analyze({ headline: 'Un titular' }).subscribe();

    const request = http.expectOne('/api/analyze');
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({ headline: 'Un titular' });

    request.flush(RESPONSE);
  });

  it('includes the content when it is sent', () => {
    service
      .analyze({ headline: 'Un titular', content: 'El cuerpo' })
      .subscribe();

    const request = http.expectOne('/api/analyze');
    expect(request.request.body).toEqual({
      headline: 'Un titular',
      content: 'El cuerpo',
    });

    request.flush(RESPONSE);
  });

  it('delivers the whole envelope, with the id next to the analysis', () => {
    let received: AnalyzeResult | undefined;
    service.analyze({ headline: 'Un titular' }).subscribe((response) => {
      received = response;
    });

    http.expectOne('/api/analyze').flush(RESPONSE);

    expect(received).toEqual(RESPONSE);
    // El id no se desenvuelve aquí: llega hasta quien decide qué hacer con él.
    expect(received?.id).toBe(42);
  });

  // Documenta la propiedad que hace correcto suscribirse una sola vez: el
  // Observable es FRÍO, así que llamar al método no dispara nada. Si algún día
  // se cambia por algo caliente (un `Subject`, una promesa compartida), este
  // test lo dice en vez de dejarlo pasar.
  it('does not call the API until someone subscribes', () => {
    service.analyze({ headline: 'Un titular' });

    http.expectNone('/api/analyze');
  });
});
