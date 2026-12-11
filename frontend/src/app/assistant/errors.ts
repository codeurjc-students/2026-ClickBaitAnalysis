import { HttpErrorResponse } from '@angular/common/http';

import { validationDetail, limitMessage, NO_RESPONSE } from '../api/errors';

/**
 * Traduce el fallo de una pregunta al asistente a algo que se pueda leer (R6.7).
 *
 * Los mensajes son de ESTA pantalla, como los de `analisis/errores.ts`: lo que
 * se lee del cuerpo, y el caso de que no conteste nadie, viven en
 * `api/errores.ts`.
 */
export function chatMessage(failure: HttpErrorResponse): string {
  if (failure.status === 0) return NO_RESPONSE;
  if (failure.status === 429) return limitMessage(failure);
  if (failure.status === 503) {
    // El backend ya redacta por qué: apagado, sin el modelo, o con la cola
    // llena. Es una frase para enseñar tal cual (#189).
    return (
      textDetail(failure.error) ?? 'El asistente no está disponible ahora mismo.'
    );
  }
  if (failure.status === 404) {
    // Las conversaciones viven en memoria: caducan, y se pierden si la API se
    // reinicia. No es una avería, y decirlo así evita buscar una.
    return 'La conversación ya no está en el servidor: caducó o el servidor se reinició. Vuelve a preguntar.';
  }
  if (failure.status === 422) {
    const detail = validationDetail(failure.error);
    return detail ? `La pregunta no es válida: ${detail}` : 'La pregunta no es válida.';
  }
  return `El asistente no pudo responder (${failure.status}). Vuelve a intentarlo.`;
}

/** El `detail` de un error cuando es una frase y no una lista de validación. */
function textDetail(body: unknown): string | null {
  if (typeof body !== 'object' || body === null) return null;
  const { detail } = body as { detail?: unknown };
  return typeof detail === 'string' ? detail : null;
}
