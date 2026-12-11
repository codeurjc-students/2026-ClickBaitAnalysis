import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';

import { HealthIndicator } from './health-indicator';
import type { HealthResult } from '../api/models';

const ALL_OK: HealthResult = {
  status: 'ok',
  timestamp: '2026-09-07T13:00:00+00:00',
  integrations: {
    weather: { reachable: true, error: null },
    guardian: { reachable: true, error: null },
    nyt: { reachable: true, error: null },
  },
};

const ONE_DOWN: HealthResult = {
  status: 'degraded',
  timestamp: '2026-09-07T13:00:00+00:00',
  integrations: {
    weather: { reachable: true, error: null },
    guardian: { reachable: true, error: null },
    nyt: { reachable: false, error: 'ReadTimeout: timed out' },
  },
};

describe('HealthIndicator', () => {
  let fixture: ComponentFixture<HealthIndicator>;
  let http: HttpTestingController;

  /** Monta el indicador y responde al sondeo que lanza al construirse. */
  async function mount(response: HealthResult): Promise<HTMLElement> {
    fixture = TestBed.createComponent(HealthIndicator);
    http.expectOne('/api/health').flush(response);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  }

  /** Despliega el panel pulsando la pastilla. */
  async function expand(html: HTMLElement): Promise<void> {
    html.querySelector<HTMLButtonElement>('.pastilla')?.click();
    await fixture.whenStable();
  }

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [HealthIndicator],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  // Cada sondeo son tres peticiones HTTP reales contra APIs de terceros con
  // cuota, así que un refresco periódico sería caro y no aportaría: es
  // información que cambia despacio.
  it('queries only once on mount, not in a loop', async () => {
    await mount(ALL_OK);

    expect(http.match('/api/health').length).toBe(0);
  });

  it('states the status in words, not only with color', async () => {
    const html = await mount(ALL_OK);

    expect(html.querySelector('.etiqueta')?.textContent).toContain('ok');
    expect(html.querySelector('.salud')?.getAttribute('data-estado')).toBe('ok');
  });

  // El texto va en caja normal en el DOM y las mayúsculas las pone el CSS:
  // muchos lectores de pantalla deletrean las palabras escritas en caja alta.
  it('does not write the label in uppercase in the DOM', async () => {
    const html = await mount(ALL_OK);

    const label = html.querySelector('.etiqueta')?.textContent?.trim() ?? '';
    expect(label).not.toBe(label.toUpperCase());
  });

  it('the panel is collapsed until requested', async () => {
    const html = await mount(ALL_OK);

    expect(html.querySelector('.detalle')).toBeNull();
    expect(html.querySelector('.pastilla')?.getAttribute('aria-expanded')).toBe(
      'false',
    );

    await expand(html);

    expect(html.querySelector('.detalle')).not.toBeNull();
    expect(html.querySelector('.pastilla')?.getAttribute('aria-expanded')).toBe(
      'true',
    );
  });

  // Sin el detalle por integración, el ámbar no es accionable: dice que algo
  // falla y no cuál. Es el requisito explícito de #147.
  it('when expanded it shows which integration fails and why', async () => {
    const html = await mount(ONE_DOWN);
    await expand(html);

    const down = [...html.querySelectorAll('.sonda.caida')];
    expect(down.length).toBe(1);
    expect(down[0].textContent).toContain('New York Times');
    expect(down[0].querySelector('.sonda__tecnico')?.textContent).toContain(
      'timed out',
    );
  });

  // Lo accionable es lo que está roto, y con una lista ordenada por nombre
  // podría quedar la última.
  it('puts the down ones first', async () => {
    const html = await mount(ONE_DOWN);
    await expand(html);

    const names = [...html.querySelectorAll('.sonda__nombre')].map(
      (element) => element.textContent?.trim(),
    );
    expect(names[0]).toBe('New York Times');
  });

  // `integrations` es un diccionario abierto: una integración que el frontend
  // no conoce se enseña con su clave en crudo en vez de desaparecer. Mismo
  // criterio que el `@default` de `signal-card`.
  it('shows raw an integration it cannot name', async () => {
    const html = await mount({
      status: 'ok',
      timestamp: '2026-09-07T13:00:00+00:00',
      integrations: { inventada: { reachable: true, error: null } },
    });
    await expand(html);

    expect(html.querySelector('.sonda__nombre')?.textContent).toContain(
      'inventada',
    );
  });

  // Que no conteste la API es distinto de que contesten «todo caído»: en el
  // primer caso no se sabe nada de las APIs externas, y el remedio es otro.
  it('tells not being able to ask from nobody answering', async () => {
    fixture = TestBed.createComponent(HealthIndicator);
    http.expectOne('/api/health').error(new ProgressEvent('error'), {
      status: 0,
      statusText: 'Unknown Error',
    });
    await fixture.whenStable();

    const html = fixture.nativeElement as HTMLElement;
    expect(html.querySelector('.salud')?.getAttribute('data-estado')).toBe(
      'incomunicado',
    );

    await expand(html);
    expect(html.querySelector('.fallo')?.textContent).toContain(
      'No se pudo contactar con la API',
    );
    expect(html.querySelector('.sondas')).toBeNull();
  });

  // Medido el 7-09 parando uvicorn con la interfaz delante: con la API apagada
  // NO llega `status 0`, llega **502**, porque entre el navegador y la API hay
  // siempre un proxy —`proxy.conf.json` en desarrollo, Caddy en despliegue, que
  // da el mismo 502 (#163)— y quien contesta cuando el destino no está es él.
  // Sin este caso, el mensaje diría que la API no pudo informar de su estado, de
  // un proceso que está apagado.
  it('a 502 from the proxy reads as there being no API, not as the API failing', async () => {
    fixture = TestBed.createComponent(HealthIndicator);
    http.expectOne('/api/health').flush('Bad Gateway', {
      status: 502,
      statusText: 'Bad Gateway',
    });
    await fixture.whenStable();

    const html = fixture.nativeElement as HTMLElement;
    await expand(html);

    expect(html.querySelector('.fallo')?.textContent).toContain(
      'No se pudo contactar con la API',
    );
    expect(html.querySelector('.fallo')?.textContent).not.toContain('502');
  });

  // De todos los sitios donde puede aparecer un 429, éste es el más probable
  // (#169): el indicador sondea al cargar cualquier pantalla, así que es el que
  // más se acerca al límite de `/health`. Y decir «la API no pudo informar de
  // su estado» sería falso: pudo, y respondió que se lo están preguntando
  // demasiado.
  it('a 429 reads as a rate limit, and says how long to wait', async () => {
    fixture = TestBed.createComponent(HealthIndicator);
    http.expectOne('/api/health').flush(
      { detail: 'Demasiadas peticiones. Vuelve a intentarlo en 12 s.' },
      {
        status: 429,
        statusText: 'Too Many Requests',
        headers: { 'Retry-After': '12' },
      },
    );
    await fixture.whenStable();

    const html = fixture.nativeElement as HTMLElement;
    await expand(html);

    expect(html.querySelector('.fallo')?.textContent).toContain(
      'Demasiadas peticiones',
    );
    expect(html.querySelector('.fallo')?.textContent).toContain('12 s');
  });

  // La cabecera puede no llegar —entre orígenes el navegador sólo deja leerla
  // si el servidor la expone, y un proxy podría quitarla—, y entonces hay que
  // decir que espere sin inventarse un número.
  it('without `Retry-After` it still explains the limit, without saying how long', async () => {
    fixture = TestBed.createComponent(HealthIndicator);
    http
      .expectOne('/api/health')
      .flush({ detail: 'Demasiadas peticiones.' }, { status: 429, statusText: 'Too Many Requests' });
    await fixture.whenStable();

    const html = fixture.nativeElement as HTMLElement;
    await expand(html);

    expect(html.querySelector('.fallo')?.textContent).toContain(
      'Espera un momento',
    );
  });

  it('warns that it does not cover the analysis signals', async () => {
    const html = await mount(ALL_OK);
    await expand(html);

    expect(html.querySelector('.alcance')?.textContent).toContain(
      'Las señales de análisis no se sondean aquí',
    );
  });

  it('checks again on request', async () => {
    const html = await mount(ONE_DOWN);
    await expand(html);

    html.querySelector<HTMLButtonElement>('.recargar')?.click();
    http.expectOne('/api/health').flush(ALL_OK);
    await fixture.whenStable();

    expect(html.querySelector('.salud')?.getAttribute('data-estado')).toBe('ok');
  });
});
