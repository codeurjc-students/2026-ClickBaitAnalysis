import { HttpErrorResponse } from '@angular/common/http';
import { Component, computed, inject, signal } from '@angular/core';

import { validationDetail, limitMessage, NO_RESPONSE } from '../api/errors';
import type {
  Arguments,
  CatalogResult,
  ExecuteResult,
  ToolInfo,
} from '../api/models';
import { ToolsService } from '../api/tools.service';
import { dimensionName, languageName } from '../signals/vocabulary';
import { SchemaForm } from './schema-form';

/**
 * El resumen de una docstring: lo que hay hasta la primera línea en blanco.
 *
 * La `description` del catálogo es la docstring ENTERA, escrita para el LLM:
 * lleva sus secciones `Args:`, `Returns:` y `Raises:`. Volcada en la tarjeta,
 * las doce herramientas daban una página de 7.191 px, y además repetía lo que
 * el formulario generado ya dice campo por campo — hasta el punto de que el
 * `Raises:` del léxico avisa de un titular vacío que el validador impide.
 *
 * Se corta por la línea en blanco y no buscando `Args:` porque la convención de
 * Python es justo esa: primera frase de resumen, cuerpo después. Una tool que
 * no la siga se enseña entera, que es el fallo benigno.
 *
 * El resto NO se tira: se ve al desplegar la herramienta.
 */
function summary(description: string): string {
  return description.trim().split(/\n\s*\n/)[0];
}

/** El cuerpo de la docstring: todo lo que sigue al resumen. */
function body(description: string): string {
  const parts = description.trim().split(/\n\s*\n/);
  return parts.slice(1).join('\n\n');
}

/** Límites que se enseñan de una ficha antes de desplegarla. */
const VISIBLE_LIMITS = 2;

/** El catálogo no se pudo construir. */
function catalogMessage(failure: HttpErrorResponse): string {
  if (failure.status === 0) return NO_RESPONSE;
  if (failure.status === 429) return limitMessage(failure);
  if (failure.status >= 500) {
    return `La API falló al construir el catálogo (${failure.status}).`;
  }
  return `No se pudo cargar el catálogo (${failure.status}).`;
}

/**
 * La ejecución no llegó a producir un resultado.
 *
 * Los casos se separan porque el remedio es distinto en cada uno, y fundirlos
 * en «no se pudo ejecutar» los volvería inaccionables. El 504 es el que más
 * importa: **no dice que la herramienta fallara**, dice que se agotó la espera
 * — en #113 terminó bien a los 151 s con la API ya desistida. Y el 503 (#292)
 * es que el servidor de herramientas no responde: la API sí, así que el
 * mensaje genérico de los 5xx culparía a quien no es.
 */
function executionMessage(failure: HttpErrorResponse): string {
  if (failure.status === 0) return NO_RESPONSE;
  if (failure.status === 429) return limitMessage(failure);
  if (failure.status === 404) {
    return 'Esa herramienta ya no está en el catálogo. Recarga la lista.';
  }
  if (failure.status === 422) {
    const detail = validationDetail(failure.error);
    return detail
      ? `Los argumentos no encajan en el esquema: ${detail}`
      : 'Los argumentos no encajan en el esquema de la herramienta.';
  }
  if (failure.status === 503) {
    return 'El servidor de herramientas no responde ahora mismo. Vuelve a intentarlo en un momento.';
  }
  if (failure.status === 504) {
    return 'Se agotó la espera. La herramienta puede haber terminado igualmente, así que repetir la llamada la ejecutaría otra vez.';
  }
  if (failure.status >= 500) return `La API falló al ejecutar (${failure.status}).`;
  return `No se pudo ejecutar la herramienta (${failure.status}).`;
}

/**
 * Deja un texto listo para comparar en el buscador.
 *
 * Se aplica igual a lo escrito y a lo buscado, así que lo que decida esta
 * función ES lo que la búsqueda considera «igual». Por eso quitar diacríticos
 * sólo puede SUMAR coincidencias: lo que encajaba antes sigue encajando.
 */
function normalize(text: string): string {
  // Caen todos los diacríticos, la ñ INCLUIDA, y es a propósito: medido sobre
  // las docstrings del catálogo, ninguna palabra colisiona con otra al
  // perderlos (`señal`, `engaño`, `añadir`, `pestañas`). No es un descuido que
  // haya que arreglar.
  return text
    .trim()
    .normalize('NFD')
    .toLowerCase()
    .replace(/\p{Diacritic}/gu, '');
}

/**
 * Pantalla de Sistema: qué hay conectado, qué ofrece y con qué modelos.
 *
 * Tres secciones que responden tres preguntas distintas — servidores (R6.11),
 * catálogo con búsqueda y filtro (R6.2, R6.9) y fichas de modelo (R3.8)— y una
 * cuarta cosa que NO está aquí: la salud de las APIs externas, que sale de
 * `/health` y es otra pregunta (issue #147).
 *
 * **No es un lanzador.** Se puede ejecutar una herramienta suelta porque hace
 * falta para probar una señal sin pasar por el análisis completo, pero el
 * camino normal del producto es `/analyze`.
 */
@Component({
  selector: 'app-system-page',
  imports: [SchemaForm],
  templateUrl: './system-page.html',
  styleUrl: './system-page.scss',
})
export class SystemPage {
  private readonly tools = inject(ToolsService);

  readonly catalog = signal<CatalogResult | null>(null);
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);

  readonly searchText = signal('');
  readonly category = signal('');

  /**
   * Qué herramienta tiene el formulario desplegado. Una sola: con doce tools,
   * todas abiertas serían doce formularios y ninguna vista de conjunto.
   */
  readonly open = signal<string | null>(null);

  /**
   * Qué herramienta se está ejecutando, o `null`. Una a la vez a propósito: en
   * la máquina de despliegue no hay GPU, y dos señales pesadas en paralelo se
   * estorban.
   */
  readonly running = signal<string | null>(null);

  /**
   * Qué ficha de modelo tiene sus límites desplegados, por su clave
   * (`cardKey`): desde #230 una señal trae una por idioma, y cada una se
   * pliega por su lado.
   */
  readonly openCard = signal<string | null>(null);

  // Por nombre de herramienta, para que el resultado se quede donde se pidió al
  // desplegar otra.
  readonly results = signal<Record<string, ExecuteResult>>({});
  readonly failures = signal<Record<string, string>>({});

  readonly servers = computed(() => this.catalog()?.servers ?? []);
  readonly toolList = computed(() => this.catalog()?.tools ?? []);

  /**
   * Las categorías salen del catálogo, no de una lista escrita aquí.
   *
   * Es la misma razón que el formulario generado: el backend las declara en
   * `integrations/metadata.py`, y si aparece una quinta el filtro la ofrece sin
   * tocar el frontend (R1.9).
   */
  readonly categories = computed(() => {
    const seen = new Set<string>();
    for (const tool of this.toolList()) {
      if (tool.category) seen.add(tool.category);
    }
    return [...seen].sort((first, second) => first.localeCompare(second, 'es'));
  });

  /** Filtrado en cliente: son doce herramientas, no hace falta volver a pedir. */
  readonly filtered = computed(() => {
    const text = normalize(this.searchText());
    const category = this.category();

    return this.toolList().filter((tool) => {
      if (category && tool.category !== category) return false;
      if (!text) return true;
      return (
        normalize(tool.name).includes(text) ||
        normalize(tool.description ?? '').includes(text)
      );
    });
  });

  /** Las que llevan ficha son exactamente las señales de análisis. */
  readonly cards = computed(() =>
    this.toolList().filter((tool) => tool.model_cards.length > 0),
  );

  protected readonly dimension = dimensionName;
  protected readonly language = languageName;

  constructor() {
    this.load();
  }

  /**
   * Pide el catálogo. Se llama al montar y desde el botón de recargar, nunca en
   * bucle: cada llamada es un handshake contra cada servidor MCP.
   */
  load(): void {
    if (this.loading()) return;

    this.loading.set(true);
    this.error.set(null);

    this.tools.catalog().subscribe({
      next: (catalog) => {
        this.catalog.set(catalog);
        this.loading.set(false);
      },
      error: (failure: HttpErrorResponse) => {
        this.error.set(catalogMessage(failure));
        this.loading.set(false);
      },
    });
  }

  summaryOf(tool: ToolInfo): string {
    return tool.description ? summary(tool.description) : '';
  }

  detailOf(tool: ToolInfo): string {
    return tool.description ? body(tool.description) : '';
  }

  /**
   * Los límites que se pintan de una ficha.
   *
   * Los diez de `detect_clickbait` tapaban las otras cuatro señales. No se
   * recortan —son los límites MEDIDOS, que es el motivo de que la ficha
   * exista—, se pliegan: el mismo patrón que `signal-card` con las opacas.
   */
  limitsOf(key: string, limits: string[]): string[] {
    if (this.openCard() === key) return limits;
    return limits.slice(0, VISIBLE_LIMITS);
  }

  toggleCard(key: string): void {
    this.openCard.update((current) => (current === key ? null : key));
  }

  /** Una ficha es de una herramienta EN un idioma (#230). */
  cardKey(tool: string, language: string): string {
    return `${tool}:${language}`;
  }

  /** El commit de los pesos, con los 12 primeros caracteres, como lo cita el
   *  diario (#234). Entero sólo sirve a una máquina. */
  shortRevision(revision: string): string {
    return revision.slice(0, 12);
  }

  toggle(name: string): void {
    this.open.update((current) => (current === name ? null : name));
  }

  search(event: Event): void {
    this.searchText.set((event.target as HTMLInputElement).value);
  }

  filterByCategory(event: Event): void {
    this.category.set((event.target as HTMLSelectElement).value);
  }

  /**
   * Ejecuta la herramienta y guarda lo que conteste.
   *
   * **Un `status: 'error'` llega por `next`**, no por el canal de error: la
   * petición era válida y el servidor la atendió, lo que falló es la
   * herramienta. Se guarda igual que un resultado bueno, porque su `detail` es
   * lo único que explica qué pasó.
   */
  executeTool(name: string, args: Arguments): void {
    if (this.running()) return;

    this.running.set(name);
    this.failures.update((previous) => ({ ...previous, [name]: '' }));

    this.tools.execute(name, args).subscribe({
      next: (result) => {
        this.results.update((previous) => ({ ...previous, [name]: result }));
        this.running.set(null);
      },
      error: (failure: HttpErrorResponse) => {
        this.failures.update((previous) => ({
          ...previous,
          [name]: executionMessage(failure),
        }));
        this.running.set(null);
      },
    });
  }

  resultOf(name: string): ExecuteResult | null {
    return this.results()[name] ?? null;
  }

  failureOf(name: string): string {
    return this.failures()[name] ?? '';
  }

  /** La salida en crudo: no se sabe qué forma tiene cada herramienta. */
  rawOf(result: ExecuteResult): string {
    return JSON.stringify(result.data, null, 2);
  }
}
