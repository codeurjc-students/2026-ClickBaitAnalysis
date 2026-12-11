import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed, type ComponentFixture } from '@angular/core/testing';

import type { CatalogResult } from '../api/models';
import { SystemPage } from './system-page';

/**
 * Un catálogo con las tres cosas que la pantalla tiene que saber contar: un
 * servidor caído, herramientas de categorías distintas y una señal con ficha.
 */
const CATALOG: CatalogResult = {
  servers: [
    { url: 'http://127.0.0.1:8010/mcp', name: 'tfg', status: 'ok', tool_count: 3 },
    {
      url: 'http://127.0.0.1:8011/mcp',
      status: 'unreachable',
      tool_count: 0,
      detail: 'ConnectError: All connection attempts failed',
    },
  ],
  tools: [
    {
      name: 'detect_clickbait_lexical',
      // Una docstring REAL, con sus secciones para el LLM: es lo que
      // publica el catálogo y lo que hacía ilegible la tarjeta.
      description:
        'Detecta clickbait por vocabulario, con reglas visibles.' +
        '\n\nArgs:\n  headline (str): titular a evaluar (en inglés).' +
        '\n\nRaises:\n  Si el titular está vacío.',
      input_schema: {
        type: 'object',
        properties: { headline: { type: 'string' } },
        required: ['headline'],
      },
      category: 'Señales de análisis',
      integration: 'nlp',
      server: 'tfg',
      model_cards: [
        {
          name: 'Léxico por reglas',
          task: 'Marca los cues de clickbait que aparecen en el titular.',
          model_id: null,
          type: 'interpretable',
          dimension: 'form',
          limitations: ['Sólo inglés.', 'No entiende el contexto.'],
          language: 'en',
        },
      ],
    },
    {
      name: 'get_nyt_news',
      description: 'Trae titulares del New York Times.',
      input_schema: {
        type: 'object',
        properties: {
          days: { type: 'integer', minimum: 1, maximum: 30, default: 7 },
        },
      },
      category: 'Fuentes de contenido',
      integration: 'nyt',
      server: 'tfg',
      model_cards: [],
    },
    {
      name: 'detect_clickbait',
      description: 'Clasifica el titular con un modelo afinado para la tarea.',
      input_schema: {
        type: 'object',
        properties: { headline: { type: 'string' } },
        required: ['headline'],
      },
      category: 'Señales de análisis',
      integration: 'nlp',
      server: 'tfg',
      model_cards: [
        {
          name: 'RoBERTa dedicado',
          task: 'Clickbait vs factual, con supervisión humana.',
          model_id: 'Stremie/roberta-base-clickbait',
          revision: '517de05db9ba2bf977c6c653d2f03265b74317a8',
          type: 'opaque',
          dimension: 'form',
          limitations: [
            'Caja negra: sin explicación intrínseca.',
            'Sólo inglés, y entrenado sobre tuits.',
            'Independencia desconocida respecto del léxico.',
            'Split de entrenamiento desconocido.',
          ],
          language: 'en',
        },
        // Un zero-shot puesto por configuración para el español (#230): la
        // misma señal, otro modelo, con sus propios límites.
        {
          name: 'otra/multilingue (zero-shot, puesto por configuración)',
          task: 'Clasifica el titular con un modelo zero-shot.',
          model_id: 'otra/multilingue',
          type: 'opaque',
          dimension: 'form',
          limitations: [
            'SIN EVALUAR EN ESTE PROYECTO.',
            'Pregunta entre dos etiquetas.',
            'Sin medidas en español.',
          ],
          language: 'es',
        },
      ],
    },
    {
      name: 'describe_models',
      description: 'Devuelve las fichas de los modelos.',
      input_schema: { type: 'object', properties: {} },
      category: 'Utilidades',
      integration: 'nlp',
      server: 'tfg',
      model_cards: [],
    },
  ],
  degraded: true,
};

describe('SystemPage', () => {
  let fixture: ComponentFixture<SystemPage>;
  let http: HttpTestingController;

  const mount = async (catalog: CatalogResult = CATALOG) => {
    fixture = TestBed.createComponent(SystemPage);
    // La petición sale en el constructor: la pantalla no sirve de nada vacía.
    http.expectOne('/api/tools').flush(catalog);
    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  };

  const write = async (root: HTMLElement, selector: string, value: string) => {
    const control = root.querySelector<HTMLInputElement | HTMLSelectElement>(selector);
    if (control) {
      control.value = value;
      const event = control instanceof HTMLSelectElement ? 'change' : 'input';
      control.dispatchEvent(new Event(event));
    }
    await fixture.whenStable();
  };

  const expand = async (root: HTMLElement, index: number) => {
    root.querySelectorAll<HTMLButtonElement>('.tool__cabecera')[index]?.click();
    await fixture.whenStable();
  };

  const execute = async (root: HTMLElement) => {
    const button = root.querySelector<HTMLButtonElement>(
      'app-schema-form button[type="submit"]',
    );
    button?.click();
    await fixture.whenStable();
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  // Un servidor caído sale en la lista con su motivo: la alternativa —una lista
  // más corta— no distingue «no hay» de «no contestó».
  it('shows the servers, including the one that did not respond', async () => {
    const root = await mount();

    expect(root.textContent).toContain('tfg');
    expect(root.textContent).toContain('no responde');
    expect(root.textContent).toContain('ConnectError');
    expect(root.querySelector('[data-estado="unreachable"]')).not.toBeNull();
  });

  it('warns that the catalog is incomplete', async () => {
    const root = await mount();

    expect(root.textContent).toContain('el catálogo está incompleto');
  });

  // Las categorías del desplegable salen del catálogo. Una tool con una
  // categoría nueva la ofrecería sin tocar esta pantalla (R1.9).
  it('offers as a filter the categories the catalog brings', async () => {
    const root = await mount();

    const options = [...root.querySelectorAll('#categoria option')].map((option) =>
      option.textContent?.trim(),
    );
    expect(options).toEqual([
      'Todas',
      'Fuentes de contenido',
      'Señales de análisis',
      'Utilidades',
    ]);
  });

  it('filters by category', async () => {
    const root = await mount();

    await write(root, '#categoria', 'Utilidades');

    expect(root.querySelectorAll('.tool').length).toBe(1);
    expect(root.textContent).toContain('describe_models');
  });

  it('searches by tool name', async () => {
    const root = await mount();

    await write(root, '#busqueda', 'nyt');

    expect(root.querySelectorAll('.tool').length).toBe(1);
    expect(root.textContent).toContain('get_nyt_news');
  });

  // La descripción es la docstring que lee el LLM, y ahí está lo que la
  // herramienta hace de verdad: buscar sólo por nombre dejaría fuera lo útil.
  it('also searches in the description, ignoring case', async () => {
    const root = await mount();

    await write(root, '#busqueda', 'VOCABULARIO');

    expect(root.querySelectorAll('.tool').length).toBe(1);
    expect(root.textContent).toContain('detect_clickbait_lexical');
  });

  it('executes the expanded tool and shows its output', async () => {
    const root = await mount();

    await expand(root, 1);
    await execute(root);

    const request = http.expectOne('/api/tools/get_nyt_news/execute');
    // El `days: 7` no lo escribió nadie: sale del `default` del esquema.
    expect(request.request.body).toEqual({ arguments: { days: 7 } });

    request.flush({
      tool: 'get_nyt_news',
      server: 'tfg',
      status: 'ok',
      data: { articles: [] },
    });
    await fixture.whenStable();

    expect(root.querySelector('.crudo')?.textContent).toContain('articles');
  });

  // 200 con `status: error`: la herramienta falló, la petición no. Se enseña su
  // motivo, que es lo único accionable.
  it('shows the reason when the tool fails', async () => {
    const root = await mount();

    await expand(root, 1);
    await execute(root);

    http.expectOne('/api/tools/get_nyt_news/execute').flush({
      tool: 'get_nyt_news',
      server: 'tfg',
      status: 'error',
      detail: 'La API de NYT respondió 503.',
    });
    await fixture.whenStable();

    expect(root.textContent).toContain('La herramienta falló');
    expect(root.textContent).toContain('503');
  });

  // El 504 NO dice que la herramienta fallara: dice que se agotó la espera, y
  // puede haber terminado bien (#113). El mensaje tiene que distinguirlo.
  it('explains the 504 as a timeout, not as a failure', async () => {
    const root = await mount();

    await expand(root, 1);
    await execute(root);

    http
      .expectOne('/api/tools/get_nyt_news/execute')
      .flush({ detail: 'timeout' }, { status: 504, statusText: 'Gateway Timeout' });
    await fixture.whenStable();

    expect(root.textContent).toContain('Se agotó la espera');
  });

  // El 503 (#292) es que el servidor MCP no responde: la API sí. Sin su caso,
  // caía en «La API falló al ejecutar (503)», que culpa a quien no es.
  it('explains the 503 as the tool server being down, not as an API failure', async () => {
    const root = await mount();

    await expand(root, 1);
    await execute(root);

    http
      .expectOne('/api/tools/get_nyt_news/execute')
      .flush({ detail: 'no responde' }, { status: 503, statusText: 'Service Unavailable' });
    await fixture.whenStable();

    expect(root.textContent).toContain('El servidor de herramientas no responde');
    expect(root.textContent).not.toContain('La API falló');
  });

  it('shows the model card of the signals, with their limits', async () => {
    const root = await mount();

    const card = root.querySelector('.ficha');
    expect(card?.textContent).toContain('Léxico por reglas');
    expect(card?.textContent).toContain('Forma');
    // El `null` del `model_id` es información, no un hueco.
    expect(card?.textContent).toContain('código propio');
    expect(card?.textContent).toContain('Titulares en inglés');
    expect(card?.querySelectorAll('li').length).toBe(2);
  });

  // #234: el commit de los pesos, corto, y sólo en la ficha que lo trae. El
  // léxico no tiene modelo, y el zero-shot puesto por configuración no se fija.
  it('shows the model revision only if the card brings it', async () => {
    const root = await mount();

    const [lexical, english, spanish] = root.querySelectorAll('.ficha');
    expect(english.textContent).toContain('revisión 517de05db9ba');
    expect(english.textContent).not.toContain('517de05db9ba2bf9');
    expect(lexical.textContent).not.toContain('revisión');
    expect(spanish.textContent).not.toContain('revisión');
  });

  // #230: una señal trae una ficha por idioma que analiza, y cada una dice el
  // suyo y se pliega por su lado.
  it('a signal with two languages shows one card per language', async () => {
    const root = await mount();

    const [, english, spanish] = root.querySelectorAll('.ficha');
    expect(english.textContent).toContain('Titulares en inglés');
    expect(spanish.textContent).toContain('Titulares en español');
    expect(spanish.textContent).toContain('otra/multilingue');

    spanish.querySelector<HTMLButtonElement>('button')?.click();
    await fixture.whenStable();

    expect(root.querySelectorAll('.ficha')[2].querySelectorAll('li').length).toBe(3);
    expect(root.querySelectorAll('.ficha')[1].querySelectorAll('li').length).toBe(2);
  });

  it('explains the failure when the catalog cannot be loaded', async () => {
    fixture = TestBed.createComponent(SystemPage);
    http
      .expectOne('/api/tools')
      .flush({ detail: 'boom' }, { status: 500, statusText: 'Server Error' });
    await fixture.whenStable();

    const root = fixture.nativeElement as HTMLElement;
    expect(root.textContent).toContain('La API falló al construir el catálogo');
  });

  // ----- Lo que se ve de cada herramienta -----

  // La `description` es la docstring entera, escrita para el LLM. Volcada en la
  // tarjeta daba una página de 7.191 px y repetía, campo por campo, lo que el
  // formulario generado ya dice.
  it('in the list only the docstring summary is read', async () => {
    const root = await mount();

    expect(root.querySelector('.tool__descripcion')?.textContent).toContain(
      'Detecta clickbait por vocabulario',
    );
    expect(root.textContent).not.toContain('Args:');
  });

  // No se tira: se ve al desplegar, que es cuando alguien quiere el detalle.
  it('the rest of the docstring appears when the tool is expanded', async () => {
    const root = await mount();

    await expand(root, 0);

    expect(root.querySelector('.tool__detalle')?.textContent).toContain('Args:');
    expect(root.textContent).toContain('Raises:');
  });

  // Los diez límites de la ficha opaca tapaban las otras cuatro señales. Se
  // pliegan y no se recortan: son los límites MEDIDOS, que es el motivo de que
  // la ficha exista.
  it('a card with many limits is collapsed, and says how many there are', async () => {
    const root = await mount();

    const long = root.querySelectorAll('.ficha')[1];
    expect(long.querySelectorAll('li').length).toBe(2);
    expect(long.textContent).toContain('Ver los 4 límites');
  });

  it('and it expands fully on request', async () => {
    const root = await mount();

    root
      .querySelectorAll('.ficha')[1]
      .querySelector<HTMLButtonElement>('button')
      ?.click();
    await fixture.whenStable();

    expect(root.querySelectorAll('.ficha')[1].querySelectorAll('li').length).toBe(4);
    expect(root.textContent).toContain('Split de entrenamiento');
  });
});
