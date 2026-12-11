import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { HealthService } from './health.service';
import type { HealthResult } from './models';

/** Las tres integraciones que sondea el backend hoy, todas respondiendo. */
const ALL_OK: HealthResult = {
  status: 'ok',
  timestamp: '2026-09-07T13:00:00+00:00',
  integrations: {
    weather: { reachable: true, error: null },
    guardian: { reachable: true, error: null },
    nyt: { reachable: true, error: null },
  },
};

describe('HealthService', () => {
  let service: HealthService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(HealthService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('probes health against the API prefix', () => {
    service.state().subscribe();

    const request = http.expectOne('/api/health');
    expect(request.request.method).toBe('GET');

    request.flush(ALL_OK);
  });

  // La razón de que el servicio exista: nadie más consulta esta ruta, así que
  // el prefijo tiene un único sitio donde equivocarse.
  it('sends no parameters: the probe is not configured from the client', () => {
    service.state().subscribe();

    const request = http.expectOne('/api/health');
    expect(request.request.urlWithParams).toBe('/api/health');

    request.flush(ALL_OK);
  });

  // Una integración caída viaja en una respuesta CORRECTA, no por `error`. Es
  // el mismo patrón que `/tools` con un servidor inalcanzable y que `/analyze`
  // con una señal que falla: dar por bueno todo lo que llega por `next` dejaría
  // el semáforo en verde con dos APIs muertas.
  it('a degraded status arrives through next, with the reason of each probe', () => {
    let received: HealthResult | undefined;
    service.state().subscribe((health) => (received = health));

    http.expectOne('/api/health').flush({
      status: 'degraded',
      timestamp: '2026-09-07T13:00:00+00:00',
      integrations: {
        weather: { reachable: true, error: null },
        guardian: { reachable: true, error: null },
        nyt: { reachable: false, error: 'ReadTimeout: timed out' },
      },
    } satisfies HealthResult);

    expect(received?.status).toBe('degraded');
    expect(received?.integrations['nyt'].reachable).toBe(false);
    expect(received?.integrations['nyt'].error).toContain('timed out');
    expect(received?.integrations['guardian'].reachable).toBe(true);
  });

  // `integrations` es un diccionario abierto en el contrato: el backend puede
  // sondear una integración más sin que el frontend se entere. El tipo tiene
  // que dejarla pasar, porque enumerarlas aquí la escondería en silencio.
  it('accepts an integration that does not exist today', () => {
    let received: HealthResult | undefined;
    service.state().subscribe((health) => (received = health));

    http.expectOne('/api/health').flush({
      status: 'ok',
      timestamp: '2026-09-07T13:00:00+00:00',
      integrations: {
        weather: { reachable: true, error: null },
        guardian: { reachable: true, error: null },
        nyt: { reachable: true, error: null },
        inventada: { reachable: true, error: null },
      },
    } satisfies HealthResult);

    expect(Object.keys(received?.integrations ?? {})).toContain('inventada');
  });
});
