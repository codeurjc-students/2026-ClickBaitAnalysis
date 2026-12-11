import { provideHttpClient, HttpErrorResponse } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import type { CatalogResult, ExecuteResult } from './models';
import { ToolsService } from './tools.service';

/**
 * Catálogo con un servidor sano y otro caído, que es el caso que hay que tener
 * delante: llega por el canal de éxito, con el motivo dentro, y las
 * herramientas del que sí respondió se sirven igual.
 */
const CATALOG: CatalogResult = {
  servers: [
    { url: 'http://127.0.0.1:8010/mcp', name: 'tfg', status: 'ok', tool_count: 1 },
    {
      url: 'http://127.0.0.1:8011/mcp',
      status: 'unreachable',
      // Lo publica el contrato aunque no responda: cero herramientas, no
      // ausencia de dato.
      tool_count: 0,
      detail: 'ConnectError: All connection attempts failed',
    },
  ],
  tools: [
    {
      name: 'detect_clickbait_lexical',
      description: 'Detecta clickbait por vocabulario.',
      input_schema: {
        type: 'object',
        properties: { headline: { type: 'string' } },
        required: ['headline'],
      },
      server: 'tfg',
      model_cards: [],
    },
  ],
  degraded: true,
};

describe('ToolsService', () => {
  let service: ToolsService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(ToolsService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('requests the catalog from /api/tools by GET', () => {
    service.catalog().subscribe();

    const request = http.expectOne('/api/tools');
    expect(request.request.method).toBe('GET');

    request.flush(CATALOG);
  });

  // El servidor caído no es un fallo de la llamada: si algún día llegara por el
  // canal de error, la pantalla dejaría de enseñar el catálogo entero por uno
  // que no respondió.
  it('delivers the catalog even when it comes degraded', () => {
    let received: CatalogResult | undefined;
    service.catalog().subscribe((catalog) => {
      received = catalog;
    });

    http.expectOne('/api/tools').flush(CATALOG);

    expect(received?.degraded).toBe(true);
    expect(received?.tools.length).toBe(1);
    expect(received?.servers[1].detail).toContain('ConnectError');
  });

  it('executes a tool with its arguments in the body', () => {
    service
      .execute('detect_clickbait_lexical', { headline: 'Un titular' })
      .subscribe();

    const request = http.expectOne(
      '/api/tools/detect_clickbait_lexical/execute',
    );
    expect(request.request.method).toBe('POST');
    expect(request.request.body).toEqual({
      arguments: { headline: 'Un titular' },
    });

    request.flush({ tool: 'detect_clickbait_lexical', server: 'tfg', status: 'ok' });
  });

  // El nombre lo declara el servidor MCP, no una lista de aquí. Sin escapar, un
  // espacio partiría la URL y la petición iría a otra ruta.
  it('escapes the tool name in the URL', () => {
    service.execute('nombre raro/con barra', {}).subscribe();

    const request = http.expectOne(
      '/api/tools/nombre%20raro%2Fcon%20barra/execute',
    );

    request.flush({ tool: 'nombre raro/con barra', server: 'tfg', status: 'ok' });
  });

  // Lo que sostiene el contrato: la herramienta falló, la petición no. Si esto
  // llegara por `error`, quien se suscribe perdería el `detail` que explica qué
  // pasó.
  it('a tool failure arrives through next, not through error', () => {
    const FAILURE: ExecuteResult = {
      tool: 'get_nyt_news',
      server: 'tfg',
      status: 'error',
      arguments: { topic: 'clima' },
      detail: 'La API de NYT respondió 503.',
    };

    let received: ExecuteResult | undefined;
    let error: unknown;
    service.execute('get_nyt_news', { topic: 'clima' }).subscribe({
      next: (response) => {
        received = response;
      },
      error: (failure: unknown) => {
        error = failure;
      },
    });

    http.expectOne('/api/tools/get_nyt_news/execute').flush(FAILURE);

    expect(error).toBeUndefined();
    expect(received?.status).toBe('error');
    expect(received?.detail).toContain('503');
  });

  // Y al revés: agotar la espera SÍ es un error de la llamada, y con un código
  // propio. Fundirlo con el `status: error` diría que el análisis falló, que es
  // justo lo que no se sabe (#113).
  it('the timeout 504 arrives through the error channel', () => {
    let received: HttpErrorResponse | undefined;
    service.execute('detect_clickbait', { headline: 'Un titular' }).subscribe({
      error: (failure: HttpErrorResponse) => {
        received = failure;
      },
    });

    http
      .expectOne('/api/tools/detect_clickbait/execute')
      .flush(
        { detail: 'La herramienta tardó más de 60 s.' },
        { status: 504, statusText: 'Gateway Timeout' },
      );

    expect(received?.status).toBe(504);
  });

  it('does not call the API until someone subscribes', () => {
    service.catalog();
    service.execute('detect_clickbait', { headline: 'Un titular' });

    http.expectNone('/api/tools');
    http.expectNone('/api/tools/detect_clickbait/execute');
  });
});
