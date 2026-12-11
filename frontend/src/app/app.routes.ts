import { Routes } from '@angular/router';

/**
 * UNA sola ruta de análisis, no dos.
 *
 * El prototipo dibuja «Analizar» y «Resultados» como pantallas separadas, pero
 * como RUTAS no se sostienen hoy: `POST /analyze` no devuelve ningún id
 * (issue #133), así que `/resultados` no sería enlazable ni sobreviviría a una
 * recarga, y obligaría a un servicio de estado cuyo único cometido sería cruzar
 * la navegación. El formulario se pliega en su sitio y el «Nuevo análisis» pasa
 * de navegar a restablecer.
 *
 * Con #133 hecha, `/analysis/:id` se AÑADIÓ sin tocar nada de lo demás, como
 * estaba previsto: resuelve la entrada del historial y alimenta al mismo
 * componente, que ya recibía el análisis como estado. Las dos rutas comparten
 * pantalla a propósito — lo único distinto es de dónde sale el resultado.
 */
export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'analyze' },
  {
    path: 'analyze',
    title: 'Analizar un titular · ClickBait Analysis',
    // `loadComponent` y no un import normal: la pantalla se descarga cuando se
    // visita. Con una sola ruta daba igual; con la de Sistema detrás ya no, y
    // se ve en el empaquetado (21,69 kB en su propio fragmento).
    loadComponent: () =>
      import('./analysis/analysis-page').then((module) => module.AnalysisPage),
  },
  {
    // El id llega como `input()` de `AnalysisPage`, no como parámetro leído
    // a mano. La pantalla es la MISMA: sólo cambia de dónde sale el
    // análisis, y por eso #127 la dejó recibiendo el resultado como estado
    // en vez de calcularlo en el sitio.
    path: 'analysis/:id',
    title: 'Análisis guardado · ClickBait Analysis',
    loadComponent: () =>
      import('./analysis/analysis-page').then((module) => module.AnalysisPage),
  },
  {
    // Existe aunque no haya asistente configurado: quien llegue por la URL
    // encuentra la explicación de por qué no está, no un 404 (R6.14). El
    // enlace de la cabecera, en cambio, sólo aparece si está configurado.
    path: 'assistant',
    title: 'Asistente · ClickBait Analysis',
    loadComponent: () =>
      import('./assistant/assistant-page').then((module) => module.AssistantPage),
  },
  {
    path: 'history',
    title: 'Historial · ClickBait Analysis',
    loadComponent: () =>
      import('./history/history-page').then(
        (module) => module.HistoryPage,
      ),
  },
  {
    path: 'system',
    title: 'Sistema · ClickBait Analysis',
    // Aquí sí se nota la carga diferida que #126 dejó preparada: esta pantalla
    // arrastra el formulario generado y no la necesita quien sólo analiza.
    loadComponent: () =>
      import('./system/system-page').then((module) => module.SystemPage),
  },
  // Cualquier otra cosa a la pantalla que existe. Cuando haya más rutas esto
  // debería ser un 404 de verdad, que es información; hoy sería una pantalla
  // vacía para decir lo mismo.
  { path: '**', redirectTo: 'analyze' },
];
