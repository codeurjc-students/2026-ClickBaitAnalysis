import { HttpErrorResponse } from '@angular/common/http';

import { validationDetail, limitMessage, NO_RESPONSE } from '../api/errors';

/**
 * Traduce el fallo a algo que se pueda leer (R6.7).
 *
 * Los mensajes son de ESTA pantalla: hablan de analizar un titular. Lo que se
 * lee del cuerpo, y el caso de que no conteste nadie, viven en `api/errores.ts`
 * porque los comparte con el catálogo, que dice otras cosas de lo mismo.
 */
export function errorMessage(failure: HttpErrorResponse): string {
  if (failure.status === 0) return NO_RESPONSE;
  if (failure.status === 429) return limitMessage(failure);
  if (failure.status === 422) {
    const detail = validationDetail(failure.error);
    return detail
      ? `La petición no es válida: ${detail}`
      : 'La petición no es válida.';
  }
  if (failure.status >= 500) {
    return `La API falló al analizar (${failure.status}). Vuelve a intentarlo.`;
  }
  return `No se pudo analizar el titular (${failure.status}).`;
}
