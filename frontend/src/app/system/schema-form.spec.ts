import { TestBed, type ComponentFixture } from '@angular/core/testing';

import type { Arguments } from '../api/models';
import { SchemaForm } from './schema-form';

/**
 * Los esquemas son los que publican las tools de verdad. Uno inventado probaría
 * que el formulario funciona con lo que yo imagino.
 */
const CLICKBAIT = {
  type: 'object',
  properties: { headline: { type: 'string', title: 'Headline' } },
  required: ['headline'],
};

const NEWS = {
  type: 'object',
  properties: {
    topic: {
      anyOf: [{ type: 'string' }, { type: 'null' }],
      default: null,
      description: 'Tema a buscar.',
    },
    days: { type: 'integer', minimum: 1, maximum: 30, default: 7 },
  },
};

const WITHOUT_PARAMS = { type: 'object', properties: {} };

const WITH_ARRAY = {
  type: 'object',
  properties: { labels: { type: 'array', items: { type: 'string' } } },
  required: ['labels'],
};

describe('SchemaForm', () => {
  let fixture: ComponentFixture<SchemaForm>;
  let sent: Arguments[];

  const mount = async (tool: string, schema: unknown) => {
    fixture = TestBed.createComponent(SchemaForm);
    fixture.componentRef.setInput('tool', tool);
    fixture.componentRef.setInput('schema', schema);

    sent = [];
    fixture.componentInstance.execute.subscribe((args) => {
      sent.push(args);
    });

    await fixture.whenStable();
    return fixture.nativeElement as HTMLElement;
  };

  const execute = async (root: HTMLElement) => {
    root.querySelector<HTMLButtonElement>('button[type="submit"]')?.click();
    await fixture.whenStable();
  };

  // Lo que hace que añadir una tool no toque esto: nadie escribió «headline».
  it('renders the fields the schema declares', async () => {
    const root = await mount('detect_clickbait', CLICKBAIT);

    const label = root.querySelector('label');
    expect(label?.textContent).toContain('headline');
    expect(label?.getAttribute('for')).toBe('campo-detect_clickbait-headline');
  });

  it('starts with the default value of the schema', async () => {
    const root = await mount('get_nyt_news', NEWS);

    const days = root.querySelector<HTMLInputElement>('#campo-get_nyt_news-days');
    expect(days?.value).toBe('7');
    // Los topes también viajan al control, no sólo al validador.
    expect(days?.getAttribute('min')).toBe('1');
    expect(days?.getAttribute('max')).toBe('30');
  });

  // Omitir y mandar vacío NO es lo mismo: omitir deja que la herramienta use su
  // valor por defecto, y `""` es una búsqueda de la cadena vacía.
  it('does not send the optionals left blank', async () => {
    const root = await mount('get_nyt_news', NEWS);

    await execute(root);

    expect(sent).toEqual([{ days: 7 }]);
  });

  it('sends the optional when it is filled in', async () => {
    const root = await mount('get_nyt_news', NEWS);

    fixture.componentInstance.form().controls['topic'].setValue('clima');
    await execute(root);

    expect(sent).toEqual([{ topic: 'clima', days: 7 }]);
  });

  it('with the required one blank it does not execute, and says so', async () => {
    const root = await mount('detect_clickbait', CLICKBAIT);

    await execute(root);

    expect(sent).toEqual([]);
    expect(root.textContent).toContain('Este campo es obligatorio');
    const control = root.querySelector('#campo-detect_clickbait-headline');
    expect(control?.getAttribute('aria-invalid')).toBe('true');
  });

  // El mensaje dice el número del esquema, no uno escrito en la plantilla que
  // se quedaría viejo al cambiar la tool.
  it('respects the bound the schema declares', async () => {
    const root = await mount('get_nyt_news', NEWS);

    fixture.componentInstance.form().controls['days'].setValue(99);
    await execute(root);

    expect(sent).toEqual([]);
    expect(root.textContent).toContain('El valor máximo es 30.');
  });

  it('a tool without parameters executes with an empty body', async () => {
    const root = await mount('describe_models', WITHOUT_PARAMS);

    expect(root.textContent).toContain('no necesita parámetros');
    await execute(root);

    expect(sent).toEqual([{}]);
  });

  // R6.14: nada de controles que sólo pueden producir un 422. Y el esquema a la
  // vista, que es lo único que explica por qué no se puede.
  it('a required one that cannot be rendered disables Ejecutar', async () => {
    const root = await mount('tool_futura', WITH_ARRAY);

    const button = root.querySelector<HTMLButtonElement>('button[type="submit"]');
    expect(button?.disabled).toBe(true);
    expect(root.textContent).toContain('labels');
    expect(root.querySelector('pre')?.textContent).toContain('"type": "array"');
  });

  it('an optional one that cannot be rendered is shown, but allows executing', async () => {
    const root = await mount('tool_futura', {
      ...WITH_ARRAY,
      required: [],
    });

    const button = root.querySelector<HTMLButtonElement>('button[type="submit"]');
    expect(button?.disabled).toBe(false);
    expect(root.textContent).toContain('usará su valor por defecto');

    await execute(root);
    expect(sent).toEqual([{}]);
  });
});
