import { fieldsOf } from './fields';

/**
 * Los esquemas de aquí son los REALES, copiados de lo que publican las tools
 * (comprobado contra `mcp.list_tools()` al planificar #128). Inventarlos
 * probaría que el lector funciona con lo que yo imagino, no con lo que llega.
 */

describe('fieldsOf', () => {
  it('reads a required text field', () => {
    const [field] = fieldsOf({
      type: 'object',
      properties: { headline: { type: 'string', title: 'Headline' } },
      required: ['headline'],
    });

    expect(field.name).toBe('headline');
    expect(field.kind).toBe('texto');
    expect(field.required).toBe(true);
  });

  it('resolves the optional that FastAPI publishes as anyOf with null', () => {
    // `topic: str | None = None` en Python NO llega como `type: "string"`. Sin
    // resolver este caso, los tres campos opcionales del catálogo saldrían como
    // desconocidos y la pantalla los pintaría en crudo sin motivo.
    const [field] = fieldsOf({
      type: 'object',
      properties: {
        topic: {
          anyOf: [{ type: 'string' }, { type: 'null' }],
          default: null,
          description: 'Tema a buscar.',
        },
      },
    });

    expect(field.kind).toBe('texto');
    expect(field.required).toBe(false);
    expect(field.description).toBe('Tema a buscar.');
  });

  it('keeps the bounds and the default value of an integer', () => {
    // Es la razón de que el catálogo publique el esquema CRUDO en vez de
    // aplanarlo: sin esto la interfaz no puede validar antes de enviar.
    const [field] = fieldsOf({
      type: 'object',
      properties: {
        days: { type: 'integer', minimum: 1, maximum: 30, default: 7 },
      },
    });

    expect(field.kind).toBe('numero');
    expect(field.minimum).toBe(1);
    expect(field.maximum).toBe(30);
    expect(field.initialValue).toBe(7);
  });

  it('a tool without parameters has no fields', () => {
    // `describe_models` y `health_check` son así: sólo un botón.
    expect(fieldsOf({ type: 'object', properties: {} })).toEqual([]);
  });

  it('marks as unknown what it cannot render, and keeps the fragment', () => {
    // Omitirlo mandaría un cuerpo incompleto y el 422 llegaría sin explicación.
    // Enseñarlo en crudo es feo y dice la verdad.
    const [field] = fieldsOf({
      type: 'object',
      properties: { labels: { type: 'array', items: { type: 'string' } } },
      required: ['labels'],
    });

    expect(field.kind).toBe('desconocido');
    expect(field.required).toBe(true);
    expect(field.raw).toEqual({ type: 'array', items: { type: 'string' } });
  });

  it('a real union cannot be rendered either', () => {
    // El `anyOf` sólo se resuelve cuando queda UN tipo al quitar el null.
    const [field] = fieldsOf({
      type: 'object',
      properties: { value: { anyOf: [{ type: 'string' }, { type: 'integer' }] } },
    });

    expect(field.kind).toBe('desconocido');
  });

  it('does not blow up on a schema without the expected shape', () => {
    // Llega de un servidor MCP ajeno: puede ser cualquier cosa.
    expect(fieldsOf(null)).toEqual([]);
    expect(fieldsOf({ type: 'object' })).toEqual([]);
    expect(fieldsOf('no soy un esquema')).toEqual([]);
  });
});
