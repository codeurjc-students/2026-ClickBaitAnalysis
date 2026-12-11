/**
 * Formulario de una herramienta, construido desde su esquema (R6.3).
 *
 * No conoce ninguna herramienta: recibe el `input_schema` que publica el
 * catálogo, se lo da a `fieldsOf` y pinta lo que salga. **Ése es el punto de
 * #128** — añadir una tool al backend no debe tocar el frontend (R1.9).
 *
 * Lo que no se sabe pintar se enseña en crudo en vez de omitirlo, y si además
 * es obligatorio se desactiva el botón: R6.14 dice que la interfaz no debe
 * dejar controles que no funcionen, y un «Ejecutar» que sólo puede producir un
 * 422 es exactamente eso.
 */
import { Component, computed, input, output } from '@angular/core';
import {
  FormControl,
  FormGroup,
  ReactiveFormsModule,
  Validators,
  type AbstractControl,
  type ValidationErrors,
  type ValidatorFn,
} from '@angular/forms';

import type { Arguments } from '../api/models';
import { fieldsOf, type Field } from './fields';

/** Lo que puede valer un control de este formulario. */
type Value = string | number | boolean | null;

/**
 * Obligatorio, recortando antes de medir: un campo con espacios está vacío para
 * quien lo lee. Es el mismo criterio que el titular de `/analyze`.
 *
 * Escrito aquí y no `Validators.required` por dos razones: aquel da por bueno
 * un campo con espacios, y pasarlo suelto es un método estático sin ligar —lo
 * canta ESLint con tipos (`unbound-method`), y tiene razón: nada garantiza que
 * un día deje de ser independiente de su `this`.
 */
function required(control: AbstractControl<Value>): ValidationErrors | null {
  const value = control.value;
  if (value === null || value === '') return { required: true };
  if (typeof value === 'string' && !value.trim()) return { required: true };
  return null;
}

function validatorsOf(field: Field): ValidatorFn[] {
  const validators: ValidatorFn[] = [];

  // En un booleano `required` significaría «tiene que estar marcado», que no es
  // lo que dice el esquema: dice que la clave tiene que viajar, y un `false`
  // viaja igual.
  if (field.required && field.kind !== 'booleano') {
    validators.push(required);
  }
  if (field.minimum !== null) validators.push(Validators.min(field.minimum));
  if (field.maximum !== null) validators.push(Validators.max(field.maximum));

  return validators;
}

/**
 * Valor de arranque: el `default` del esquema si lo hay.
 *
 * Cuando no lo hay, el vacío de cada tipo — y son distintos a propósito: un
 * `null` en una caja de texto pinta la palabra «null».
 */
function initialOf(field: Field): Value {
  if (field.initialValue !== null) return field.initialValue;
  if (field.kind === 'booleano') return false;
  if (field.kind === 'numero') return null;
  return '';
}

@Component({
  selector: 'app-schema-form',
  imports: [ReactiveFormsModule],
  templateUrl: './schema-form.html',
  styleUrl: './schema-form.scss',
})
export class SchemaForm {
  /** Nombre de la herramienta. Sólo se usa para que los `id` sean únicos: la
   * pantalla monta un formulario por herramienta y los `label` tienen que
   * apuntar al control correcto. */
  readonly tool = input.required<string>();

  /**
   * El `input_schema` del catálogo, CRUDO.
   *
   * Entra como `unknown` porque lo publica un servidor MCP que puede no ser el
   * nuestro. Comprobarlo es trabajo de `fieldsOf`.
   */
  readonly schema = input.required<unknown>();

  /** Mientras la ejecución está en vuelo, para no lanzar dos. */
  readonly running = input(false);

  readonly execute = output<Arguments>();

  readonly fields = computed(() => fieldsOf(this.schema()));

  /**
   * El formulario se REHACE cuando cambia el esquema, que es lo que se quiere:
   * son controles distintos, no los mismos con otro valor. Recargar el catálogo
   * borra lo escrito, y es correcto — lo escrito era para otros campos.
   */
  readonly form = computed(() => {
    const controls: Record<string, FormControl<Value>> = {};
    for (const field of this.fields()) {
      if (field.kind === 'desconocido') continue;
      controls[field.name] = new FormControl<Value>(initialOf(field), {
        nonNullable: false,
        validators: validatorsOf(field),
      });
    }
    return new FormGroup(controls);
  });

  /**
   * Un campo obligatorio que no se sabe pintar impide construir una petición
   * válida: sin él el backend responde 422, y el mensaje hablaría de un campo
   * que el formulario nunca dibujó.
   *
   * Uno OPCIONAL desconocido no bloquea: la herramienta funciona con sus
   * valores por defecto y lo único que se pierde es poder tocar ese parámetro.
   * Se dice en pantalla, que es distinto de esconderlo.
   */
  readonly blocked = computed(() =>
    this.fields().some((field) => field.kind === 'desconocido' && field.required),
  );

  idOf(field: Field): string {
    return `${this.tool()}-${field.name}`;
  }

  /** Ayuda y error van los dos al `aria-describedby`, en ese orden. */
  describedBy(field: Field): string {
    const identifier = this.idOf(field);
    return field.description
      ? `ayuda-${identifier} error-${identifier}`
      : `error-${identifier}`;
  }

  rawOf(field: Field): string {
    return JSON.stringify(field.raw, null, 2);
  }

  hasError(field: Field): boolean {
    const control = this.control(field);
    return control.touched && control.invalid;
  }

  errorMessage(field: Field): string {
    const control = this.control(field);
    if (control.hasError('required')) {
      return 'Este campo es obligatorio.';
    }
    // Los topes salen del esquema, así que el mensaje dice el número de verdad
    // en vez de uno escrito aquí que podría quedarse viejo.
    if (control.hasError('min')) return `El valor mínimo es ${field.minimum}.`;
    if (control.hasError('max')) return `El valor máximo es ${field.maximum}.`;
    return 'El valor no es válido.';
  }

  send(): void {
    if (this.running() || this.blocked()) return;

    const form = this.form();
    if (form.invalid) {
      // Sin esto, pulsar Ejecutar con un obligatorio vacío no haría nada
      // visible: los mensajes sólo salen cuando el control se ha tocado.
      form.markAllAsTouched();
      return;
    }

    this.execute.emit(this.args());
  }

  /**
   * Los valores que van en la petición.
   *
   * **Lo vacío se OMITE, no se manda como cadena vacía.** No es lo mismo: en
   * `/analyze` mandar `content: ""` es mandar un cuerpo vacío, y omitirlo es no
   * tener cuerpo — con veredictos distintos. Aquí es igual: omitir deja que la
   * herramienta use su valor por defecto.
   *
   * Un booleano nunca está vacío, así que siempre viaja.
   */
  private args(): Arguments {
    const values = this.form().getRawValue();
    const args: Arguments = {};

    for (const [name, value] of Object.entries(values)) {
      if (value === null || value === '') continue;
      args[name] = value;
    }

    return args;
  }

  /** El control existe porque el grupo se construye de los mismos campos. */
  private control(field: Field): FormControl<Value> {
    return this.form().controls[field.name];
  }
}
