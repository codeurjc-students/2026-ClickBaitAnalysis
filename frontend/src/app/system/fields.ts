/**
 * Lee el `input_schema` de una herramienta y dice qué campos pintar.
 *
 * **Es la pieza que hace que añadir una tool no toque el frontend** (R6.3, y por
 * detrás R1.9). El catálogo publica el esquema JSON CRUDO —sin aplanar, para no
 * perder mínimos, máximos ni valores por defecto— y esto lo traduce a una lista
 * de descriptores que el formulario sabe pintar.
 *
 * Vive aparte del componente y sin depender de Angular a propósito: es la parte
 * con decisiones, y así se prueba con datos y sin montar nada.
 *
 * **Lo que NO reconoce se marca `desconocido` y se enseña en crudo**, en vez de
 * omitirlo. Omitir un campo mandaría un cuerpo incompleto y el 422 llegaría sin
 * explicación posible; enseñarlo feo dice la verdad — la misma regla que el
 * `@default` de `signal-card` con las señales que no conoce.
 *
 * El subconjunto cubre lo que publican las doce tools de hoy, comprobado contra
 * los esquemas reales: ocho `string`, tres opcionales como
 * `anyOf: [string, null]`, dos `integer` con `minimum`/`maximum`/`default` y dos
 * `number`. Ni enums, ni arrays, ni objetos anidados.
 */

export type FieldKind = 'texto' | 'numero' | 'booleano' | 'desconocido';

export interface Field {
  name: string;
  kind: FieldKind;
  required: boolean;
  /** La descripción del esquema, que es la ayuda que escribió quien hizo la tool. */
  description: string | null;
  /** `default` del esquema. `null` significa «sin valor inicial», no «vacío». */
  initialValue: string | number | boolean | null;
  minimum: number | null;
  maximum: number | null;
  /** El fragmento tal cual, para poder enseñarlo cuando el tipo es desconocido. */
  raw: unknown;
}

/** Un objeto cualquiera, para mirar dentro sin castear a una forma concreta. */
type Dictionary = Record<string, unknown>;

function isObject(value: unknown): value is Dictionary {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * El tipo declarado, resolviendo el `anyOf` con `null` que produce FastAPI.
 *
 * Un parámetro opcional de Python (`topic: str | None = None`) no llega como
 * `type: "string"` sino como `anyOf: [{type: "string"}, {type: "null"}]`. Sin
 * resolverlo, los tres campos opcionales del catálogo saldrían como
 * desconocidos.
 */
function declaredType(definition: Dictionary): string | null {
  if (typeof definition['type'] === 'string') return definition['type'];

  const alternatives = definition['anyOf'];
  if (!Array.isArray(alternatives)) return null;

  const kinds = alternatives
    .filter(isObject)
    .map((alternative) => alternative['type'])
    .filter((kind): kind is string => typeof kind === 'string' && kind !== 'null');

  // Sólo se resuelve si queda UN tipo tras descartar el null. Una unión de
  // verdad —`str | int`— no se sabe pintar, y sale como desconocida.
  return kinds.length === 1 ? kinds[0] : null;
}

function translate(kind: string | null): FieldKind {
  if (kind === 'string') return 'texto';
  if (kind === 'integer' || kind === 'number') return 'numero';
  if (kind === 'boolean') return 'booleano';
  return 'desconocido';
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' ? value : null;
}

export function fieldsOf(schema: unknown): Field[] {
  if (!isObject(schema)) return [];

  const properties = schema['properties'];
  if (!isObject(properties)) return [];

  // `required` puede no venir: una tool sin parámetros obligatorios lo omite.
  const required = Array.isArray(schema['required'])
    ? schema['required'].filter((name): name is string => typeof name === 'string')
    : [];

  return Object.entries(properties).map(([name, definition]) => {
    if (!isObject(definition)) {
      return {
        name,
        kind: 'desconocido' as const,
        required: required.includes(name),
        description: null,
        initialValue: null,
        minimum: null,
        maximum: null,
        raw: definition,
      };
    }

    const initial = definition['default'];

    return {
      name,
      kind: translate(declaredType(definition)),
      required: required.includes(name),
      description:
        typeof definition['description'] === 'string' ? definition['description'] : null,
      initialValue:
        typeof initial === 'string' ||
        typeof initial === 'number' ||
        typeof initial === 'boolean'
          ? initial
          : null,
      minimum: numberOrNull(definition['minimum']),
      maximum: numberOrNull(definition['maximum']),
      raw: definition,
    };
  });
}
