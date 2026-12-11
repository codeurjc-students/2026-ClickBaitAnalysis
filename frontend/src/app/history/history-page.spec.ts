import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
  type TestRequest,
} from '@angular/common/http/testing';
import { TestBed, type ComponentFixture } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import type { HistoryResult } from '../api/models';
import { HistoryPage } from './history-page';

/**
 * Copiado de lo que devuelve el historial local de verdad, incluidos sus
 * defectos: la entrada 28 tiene el veredicto en castellano porque se guardó
 * antes de #134, cuando las claves del dominio llevaban diacríticos.
 */
const PAGE: HistoryResult = {
  items: [
    {
      id: 30,
      created_at: '2026-09-06T09:34:48.696749Z',
      kind: 'tool',
      origin: 'api',
      tool: 'detect_clickbait_lexical',
      headline: '10 Amazing Things You Won\'t Believe',
      status: 'ok',
      payload: { tool: 'detect_clickbait_lexical', status: 'ok', data: { score: 4 } },
    },
    {
      id: 29,
      created_at: '2026-09-03T09:10:53.904600Z',
      kind: 'analysis',
      origin: 'api',
      headline: 'Why skateboarding is more than a sport in Nigeria',
      verdict: 'factual',
      status: 'ok',
      payload: {},
    },
    {
      id: 28,
      created_at: '2026-09-03T09:09:13.609143Z',
      kind: 'analysis',
      origin: 'api',
      headline: 'She fled Iran. America sent her to Africa',
      verdict: 'ambiguo',
      status: 'ok',
      payload: {},
    },
  ],
  total: 29,
  limit: 20,
  offset: 0,
  retention: { max_entries: 1000, max_days: 30 },
};

const EMPTY: HistoryResult = { ...PAGE, items: [], total: 0 };

describe('HistoryPage', () => {
  let fixture: ComponentFixture<HistoryPage>;
  let http: HttpTestingController;

  const requested = (): TestRequest =>
    http.expectOne((candidate) => candidate.url === '/api/history');

  const mount = async (page: HistoryResult = PAGE) => {
    fixture = TestBed.createComponent(HistoryPage);
    requested().flush(page);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  };

  const choose = async (root: HTMLElement, selector: string, value: string) => {
    const control = root.querySelector<HTMLSelectElement>(selector);
    if (control) {
      control.value = value;
      control.dispatchEvent(new Event('change'));
    }
    await fixture.whenStable();
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        // La plantilla usa `routerLink` para volver a un análisis.
        provideRouter([]),
      ],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('requests the first page on mount and renders one row per entry', async () => {
    const root = await mount();

    expect(root.querySelectorAll('tbody tr').length).toBe(3);
    expect(root.textContent).toContain('Mostrando 1–20 de 29');
  });

  it('shows the tool of an execution and the headline of an analysis', async () => {
    const root = await mount();

    expect(root.querySelector('code')?.textContent).toBe('detect_clickbait_lexical');
    expect(root.textContent).toContain('Why skateboarding is more than a sport');
  });

  // La página está en castellano y el titular puede no estarlo (#229). La
  // primera fila es una ejecución suelta de antes de #230, cuya salida no dice
  // en qué idioma leyó el titular: queda en «en», como antes.
  it('marks the language of the analyzed headlines', async () => {
    const root = await mount();

    expect(root.querySelector('.titular')?.getAttribute('lang')).toBe('en');
  });

  // #229: en un análisis, el idioma es el que guardó su respuesta.
  it('an analysis in Spanish marks its headline as Spanish', async () => {
    const headline = 'No vas a creer lo que hizo este perro';
    const inSpanish = {
      ...PAGE.items[1],
      headline: headline,
      verdict: 'no_data',
      payload: {
        headline: headline,
        language: 'es',
        signals: [],
        dimensions: [],
        verdict: 'no_data',
      },
    };
    const root = await mount({ ...PAGE, items: [PAGE.items[0], inSpanish] });

    const headlines = root.querySelectorAll('.titular');
    expect(headlines[1].textContent).toBe(headline);
    expect(headlines[1].getAttribute('lang')).toBe('es');
  });

  // #230: una ejecución suelta lo dice en la salida de su señal.
  it('a standalone execution in Spanish marks its headline as Spanish', async () => {
    const headline = 'No vas a creer lo que hizo este perro';
    const inSpanish = {
      ...PAGE.items[0],
      tool: 'detect_clickbait',
      headline: headline,
      payload: {
        tool: 'detect_clickbait',
        status: 'ok',
        data: { label: 'clickbait', score: 0.9, language: 'es' },
      },
    };
    const root = await mount({ ...PAGE, items: [inSpanish] });

    expect(root.querySelector('.titular')?.getAttribute('lang')).toBe('es');
  });

  // Una señal rechaza un titular que no analiza y no devuelve salida: no se
  // sabe su idioma, y «en» afirmaría lo contrario de lo que pasó (#230).
  it('a rejected execution marks its headline as undetermined', async () => {
    const refused = {
      ...PAGE.items[0],
      headline: 'No vas a creer lo que hizo este perro',
      status: 'error',
      payload: {
        tool: 'detect_clickbait_lexical',
        status: 'error',
        data: null,
        detail: 'El titular parece estar en español: el léxico no lo analiza.',
      },
    };
    const root = await mount({ ...PAGE, items: [refused] });

    expect(root.querySelector('.titular')?.getAttribute('lang')).toBe('und');
  });

  // #134 pasó las claves a inglés. Una entrada anterior se pinta con lo que
  // tiene, no se esconde: el vocabulario cae al valor crudo.
  it('renders a verdict from before the key change', async () => {
    const root = await mount();

    expect(root.textContent).toContain('Factual');
    expect(root.textContent).toContain('ambiguo');
  });

  it('an analysis links to its own route', async () => {
    const root = await mount();

    const link = root.querySelector<HTMLAnchorElement>('tbody a');
    expect(link?.getAttribute('href')).toBe('/analysis/29');
  });

  it('a standalone execution expands its raw output', async () => {
    const root = await mount();

    root.querySelector<HTMLButtonElement>('tbody button')?.click();
    await fixture.whenStable();

    expect(root.querySelector('.crudo')?.textContent).toContain('score');
  });

  it('pagination requests the next stretch', async () => {
    const root = await mount();

    const buttons = root.querySelectorAll<HTMLButtonElement>('.paginacion button');
    expect(buttons[0].disabled).toBe(true);
    buttons[1].click();
    await fixture.whenStable();

    expect(requested().request.params.get('offset')).toBe('20');
  });

  // Un doble clic con la página todavía cargando: hasta la revisión de antes de
  // congelar, el segundo movía la paginación sin pedir nada, y la tabla
  // enseñaba las entradas 21–40 bajo «Mostrando 41–50 de 50».
  it('moving page with another load in flight cancels it and requests the last one', async () => {
    const root = await mount({ ...PAGE, total: 50 });

    const next = root.querySelectorAll<HTMLButtonElement>('.paginacion button')[1];
    next.click();
    next.click();
    await fixture.whenStable();

    const requests = http.match((candidate) => candidate.url === '/api/history');
    expect(requests.map((request) => request.request.params.get('offset'))).toEqual([
      '20',
      '40',
    ]);
    expect(requests[0].cancelled).toBe(true);
    requests[1].flush({ ...PAGE, total: 50, offset: 40 });
    await fixture.whenStable();

    expect(root.textContent).toContain('Mostrando 41–50 de 50');
  });

  // Filtrar desde la página 3 sin volver al principio deja la pantalla vacía
  // sobre un resultado que sí tiene entradas, y parece que no hay nada.
  it('changing a filter goes back to the first page', async () => {
    const root = await mount();

    root.querySelectorAll<HTMLButtonElement>('.paginacion button')[1].click();
    await fixture.whenStable();
    requested().flush({ ...PAGE, offset: 20 });
    await fixture.whenStable();

    await choose(root, '#filtro-kind', 'analysis');

    const request = requested();
    expect(request.request.params.get('kind')).toBe('analysis');
    expect(request.request.params.get('offset')).toBe('0');
    request.flush(PAGE);
  });

  // Sale de la respuesta y no de constantes de aquí: cableado, prometería 30
  // días el día que cambie el `.env`.
  //
  // Y `1000` sin punto no es un descuido: en es-ES la agrupación de millares
  // NO empieza hasta cinco dígitos (medido: 1000 -> "1000", 10000 -> "10.000").
  // En en-US sí se agrupa desde cuatro, que es de donde viene la costumbre.
  it('explains retention with the backend numbers', async () => {
    const root = await mount();

    expect(root.textContent).toContain('1000 entradas');
    expect(root.textContent).toContain('30 días');
  });

  it('without entries it says so, instead of leaving an empty table', async () => {
    const root = await mount(EMPTY);

    expect(root.querySelector('table')).toBeNull();
    expect(root.textContent).toContain('No hay ninguna entrada');
  });

  it('explains the failure when the history cannot be read', async () => {
    fixture = TestBed.createComponent(HistoryPage);
    requested().flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
    await fixture.whenStable();

    const root = fixture.nativeElement as HTMLElement;
    expect(root.textContent).toContain('La API falló al leer el historial');
  });

  // Las dos acciones de una fila hacen lo mismo —enseñar esa entrada— y se ven
  // igual. Lo que no comparten es la naturaleza, y es deliberado: una navega y
  // tiene que ser un enlace (otra pestaña, y el lector de pantalla lo anuncia
  // como tal), la otra despliega aquí y tiene que ser un botón.
  it('both actions share style without sharing nature', async () => {
    const root = await mount();

    const link = root.querySelector('tbody a');
    const button = root.querySelector('tbody button');

    expect(link?.classList).toContain('accion');
    expect(button?.classList).toContain('accion');
    expect(link?.tagName).toBe('A');
    expect(button?.tagName).toBe('BUTTON');
  });
});
