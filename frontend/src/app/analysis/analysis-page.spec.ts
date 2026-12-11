import { provideHttpClient } from '@angular/common/http';
import {
  HttpTestingController,
  provideHttpClientTesting,
} from '@angular/common/http/testing';
import { TestBed, type ComponentFixture } from '@angular/core/testing';

import type { AnalyzeResponse, AnalyzeResult } from '../api/models';
import { AnalysisPage } from './analysis-page';

/** Un análisis con las tres naturalezas de señal y una que no pudo ejecutarse. */
const RESPONSE: AnalyzeResponse = {
  headline: "10 Amazing Things You Won't Believe",
  content: null,
  language: 'en',
  signals: [
    {
      name: 'detect_clickbait_lexical',
      label: 'Léxico por reglas (listas de cues de Chakraborty et al. 2016)',
      status: 'ok',
      dimension: 'form',
      type: 'interpretable',
      is_clickbait: true,
      data: {
        score: 2,
        matches: [
          { category: 'leading_number', cue: '10', span: [0, 2] },
          { category: 'hyperbole', cue: 'Amazing', span: [3, 10] },
        ],
      },
    },
    {
      name: 'detect_clickbait_incoherence',
      label: 'MiniLM-L6-v2 (embeddings de frase)',
      status: 'not_applicable',
      dimension: 'deception',
      type: 'hybrid',
      is_clickbait: null,
      detail: 'Requiere el cuerpo o teaser de la noticia.',
    },
    {
      name: 'analyze_sentiment',
      label: 'RoBERTa afinado en tuits (3 clases)',
      status: 'ok',
      dimension: 'tone',
      type: 'opaque',
      is_clickbait: null,
      data: { label: 'negative', score: 0.71 },
    },
  ],
  dimensions: [
    {
      dimension: 'form',
      is_clickbait: true,
      contributing: ['detect_clickbait_lexical'],
    },
  ],
  verdict: 'stylistic_clickbait',
};

/**
 * Lo que devuelve `/analyze` de verdad desde #133: el analisis envuelto, con el
 * id de su entrada del historial al lado. La pagina lo abre y guarda las dos
 * mitades por separado.
 */
const ENVELOPE: AnalyzeResult = { id: 7, analysis: RESPONSE };

/**
 * Un titular en español, como lo devuelve `/analyze` desde #229: ninguna señal
 * se ejecuta, y cada una dice por qué con la frase de la factoría (la de #230;
 * el léxico trae la suya, que aquí no hace falta).
 */
const IN_SPANISH: AnalyzeResponse = {
  headline: 'No vas a creer lo que hizo este perro cuando su dueño volvió a casa',
  content: null,
  language: 'es',
  signals: RESPONSE.signals.map((signal) => ({
    ...signal,
    status: 'not_applicable' as const,
    is_clickbait: null,
    data: null,
    detail: 'El titular parece estar en español: esta señal aún no lo analiza.',
  })),
  dimensions: [],
  verdict: 'no_data',
};

describe('AnalysisPage', () => {
  let fixture: ComponentFixture<AnalysisPage>;
  let page: AnalysisPage;
  let http: HttpTestingController;

  const html = () => fixture.nativeElement as HTMLElement;

  /** El `lang` del primer elemento que casa con el selector (#229). */
  const languageOf = (selector: string) => html().querySelector(selector)?.getAttribute('lang');

  /** El `(ngSubmit)` de Angular escucha el `submit` nativo del formulario. */
  const send = async () => {
    html().querySelector('form')!.dispatchEvent(new Event('submit'));
    await fixture.whenStable();
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [AnalysisPage],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();

    fixture = TestBed.createComponent(AnalysisPage);
    page = fixture.componentInstance;
    http = TestBed.inject(HttpTestingController);
    await fixture.whenStable();
  });

  afterEach(() => http.verify());

  it('starts by showing the form', () => {
    expect(html().querySelector('form')).not.toBeNull();
    expect(html().querySelector('.veredicto')).toBeNull();
  });

  // El caso que justifica `markAsTouched()`: sin él, pulsar Analizar con el
  // campo vacío no haría NADA visible y el botón parecería roto.
  it('with a blank headline it does not call the API and warns on screen', async () => {
    page.form.controls.headline.setValue('   ');
    await send();

    http.expectNone('/api/analyze');
    expect(html().querySelector('.error-campo')?.textContent).toContain(
      'no puede estar en blanco',
    );
    expect(html().querySelector('#headline')?.getAttribute('aria-invalid')).toBe(
      'true',
    );
  });

  it('renders the verdict and one pill per signal', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    http.expectOne('/api/analyze').flush(ENVELOPE);
    await fixture.whenStable();

    expect(html().querySelector('.veredicto h2')?.textContent).toContain(
      'Clickbait de forma',
    );
    const pills = html().querySelectorAll('.pastilla');
    expect(pills.length).toBe(3);
    // El tipo va al atributo, y de ahí sale el color.
    expect(pills[1].getAttribute('data-tipo')).toBe('hybrid');
  });

  it('highlights on the headline the cues the lexical signal found', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    http.expectOne('/api/analyze').flush(ENVELOPE);
    await fixture.whenStable();

    const marks = [...html().querySelectorAll('mark[data-categoria]')];
    const highlighted = marks.map((mark) => mark.textContent);
    expect(highlighted).toContain('10');
    expect(highlighted).toContain('Amazing');
  });

  // #229: el `lang` del titular es el idioma que detectó el análisis, no un
  // «en» fijo. Un titular en español no se analiza, pero se pinta, y el lector
  // de pantalla tiene que leerlo en castellano.
  it('the headline carries the language the analysis detected', async () => {
    page.form.controls.headline.setValue(IN_SPANISH.headline);
    await send();

    http.expectOne('/api/analyze').flush({ id: 8, analysis: IN_SPANISH });
    await fixture.whenStable();

    expect(languageOf('.barra__titular')).toBe('es');
    expect(languageOf('app-highlighted-headline .titular')).toBe('es');
    // Y cada tarjeta dice por qué no se analizó.
    expect(html().textContent).toContain('esta señal aún no lo analiza');
  });

  // #230: antes de analizar no se sabe el idioma. `lang=""` lo dice así; sin
  // el atributo, los campos heredarían el castellano de la página.
  it('the form fields do not assume a language', () => {
    expect(languageOf('#headline')).toBe('');
    expect(languageOf('#content')).toBe('');
  });

  // #234: desde v0.8 el español recibe veredicto, y hay un ejemplo para verlo.
  it('the Spanish example fills in the headline', () => {
    const buttons = Array.from(html().querySelectorAll<HTMLButtonElement>('.ejemplos button'));
    buttons.find((button) => button.textContent?.includes('en español'))?.click();

    expect(page.form.controls.headline.value).toBe(
      'No vas a creer lo que hizo este perro al ver a su dueño',
    );
  });

  // Una señal sin resultado no se esconde: se muestra diciendo por qué.
  it('shows the status of the signals that did not vote', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    http.expectOne('/api/analyze').flush(ENVELOPE);
    await fixture.whenStable();

    const texts = [...html().querySelectorAll('.pastilla')].map(
      (pill) => pill.textContent ?? '',
    );
    expect(texts[1]).toContain('no aplicable');
    expect(texts[2]).toContain('no vota');
  });

  it('explains the failure when the API does not respond', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    // `status 0` no es HTTP: es que no contestó nadie.
    http
      .expectOne('/api/analyze')
      .error(new ProgressEvent('error'), { status: 0 });
    await fixture.whenStable();

    expect(html().querySelector('.error')?.textContent).toContain(
      'No se pudo contactar con la API',
    );
    expect(html().querySelector('form')).not.toBeNull();
  });

  // R12.4 (#169): la API rechaza con 429 cuando llegan demasiadas seguidas.
  // Sin este caso la pantalla diría «No se pudo analizar el titular (429)», que
  // no cuenta ni qué ha pasado ni qué hacer — justo lo que R6.7 quiere evitar.
  it('explains the rate limit and says how long to wait', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    http.expectOne('/api/analyze').flush(
      { detail: 'Demasiadas peticiones. Vuelve a intentarlo en 42 s.' },
      {
        status: 429,
        statusText: 'Too Many Requests',
        headers: { 'Retry-After': '42' },
      },
    );
    await fixture.whenStable();

    expect(html().querySelector('.error')?.textContent).toContain(
      'Demasiadas peticiones',
    );
    expect(html().querySelector('.error')?.textContent).toContain('42 s');
    // Y el formulario sigue ahí: el titular escrito no se pierde por esperar.
    expect(html().querySelector('form')).not.toBeNull();
  });

  it('«Nuevo análisis» brings back the empty form', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();
    http.expectOne('/api/analyze').flush(ENVELOPE);
    await fixture.whenStable();

    page.newAnalysis();
    await fixture.whenStable();

    expect(html().querySelector('.veredicto')).toBeNull();
    expect(html().querySelector('form')).not.toBeNull();
    expect(page.form.controls.headline.value).toBe('');
  });

  // ----- Recuperar un análisis guardado (/analisis/:id) -----

  /**
   * La entrada tal como la sirve `GET /history/{id}`: el payload es la
   * respuesta ENTERA de entonces, que es lo que permite no reejecutar.
   */
  const savedEntry = (payload: unknown) => ({
    id: 29,
    created_at: '2026-09-03T09:10:53.904600Z',
    kind: 'analysis',
    origin: 'form',
    headline: RESPONSE.headline,
    verdict: RESPONSE.verdict,
    status: 'ok',
    payload,
  });

  const openSaved = async (payload: unknown, id = '29') => {
    fixture.componentRef.setInput('id', id);
    await fixture.whenStable();
    http.expectOne(`/api/history/${id}`).flush(savedEntry(payload));
    await fixture.whenStable();
  };

  it('with an id in the route it retrieves the analysis instead of rerunning it', async () => {
    await openSaved(RESPONSE);

    // Lo importante es lo que NO pasa: nadie ha llamado a /analyze.
    http.expectNone('/api/analyze');
    expect(html().querySelector('.veredicto')?.textContent).toContain(
      'Clickbait de forma',
    );
    expect(html().querySelectorAll('app-signal-card').length).toBe(3);
  });

  it('says that what is shown comes from the history, and when it was saved', async () => {
    await openSaved(RESPONSE);

    expect(html().querySelector('.barra__etiqueta')?.textContent).toContain(
      'Recuperado del historial',
    );
    expect(html().querySelector('.barra__etiqueta')?.textContent).toContain(
      '2026',
    );
  });

  // Una entrada de antes de #133 no trae `label`, y una de antes de #134 trae
  // el veredicto en castellano. Se pinta igual: esconder el análisis entero por
  // una etiqueta sería peor que enseñar la palabra vieja.
  it('renders an analysis saved with the previous contract', async () => {
    await openSaved({
      headline: 'Un titular de antes',
      signals: [
        {
          name: 'detect_clickbait_lexical',
          status: 'ok',
          dimension: 'forma',
          type: 'interpretable',
          is_clickbait: true,
        },
      ],
      dimensions: [{ dimension: 'forma', is_clickbait: true }],
      verdict: 'ambiguo',
    });

    // Sin `label`, el nombre cae al identificador de la herramienta.
    expect(html().textContent).toContain('detect_clickbait_lexical');
    expect(html().querySelector('.veredicto')?.textContent).toContain('ambiguo');
  });

  // Lo guardado antes de #229 no trae `language`, y entonces el contrato decía
  // que el titular era inglés.
  it('an analysis saved without a language renders the headline in English', async () => {
    const withoutLanguage = Object.fromEntries(
      Object.entries(RESPONSE).filter(([key]) => key !== 'language'),
    );
    await openSaved(withoutLanguage);

    expect(languageOf('.barra__titular')).toBe('en');
    expect(languageOf('app-highlighted-headline .titular')).toBe('en');
  });

  // El 404 aquí no es una avería: la retención borra las entradas viejas, así
  // que un enlace guardado deja de existir por funcionamiento normal.
  it('explains the 404 by retention, not as a failure', async () => {
    fixture.componentRef.setInput('id', '999999');
    await fixture.whenStable();
    http
      .expectOne('/api/history/999999')
      .flush({ detail: 'no existe' }, { status: 404, statusText: 'Not Found' });
    await fixture.whenStable();

    expect(html().querySelector('.error')?.textContent).toContain('retenci');
    expect(html().querySelector('.veredicto')).toBeNull();
  });

  it('an entry that is not an analysis is reported, not half rendered', async () => {
    await openSaved({ tool: 'get_nyt_news', status: 'ok', data: {} });

    expect(html().querySelector('.error')?.textContent).toContain(
      'no tiene forma de an',
    );
    expect(html().querySelector('.veredicto')).toBeNull();
  });

  // El índice compacto tiene que decir de un vistazo cuáles votaron. La segunda
  // señal del fixture es `not_applicable` (la incoherencia sin cuerpo), que es
  // el caso real de un análisis sin contenido.
  it('the pills of the signals that did not vote are dimmed', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    http.expectOne('/api/analyze').flush(ENVELOPE);
    await fixture.whenStable();

    const off = [...html().querySelectorAll('.pastilla')]
      .filter((pill) => pill.classList.contains('atenuada'))
      .map((pill) => pill.querySelector('strong')?.textContent);

    expect(off).toEqual(['MiniLM-L6-v2']);
  });

  // Medido en #130: con el `label` entero una sola pastilla ocupaba 531 px de
  // 1024, y el comentario de la plantilla seguía prometiendo un índice compacto.
  // La precisión entre paréntesis es de la ficha, no del indice.
  it('the index uses the short name and the card the full one', async () => {
    page.form.controls.headline.setValue('Un titular');
    await send();

    http.expectOne('/api/analyze').flush(ENVELOPE);
    await fixture.whenStable();

    const pill = html().querySelector('.pastilla strong')?.textContent;
    expect(pill).toBe('Léxico por reglas');

    const card = html().querySelector('app-signal-card strong')?.textContent;
    expect(card).toContain('Chakraborty et al. 2016');
  });
});
