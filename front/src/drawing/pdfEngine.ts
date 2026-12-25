/// <reference types="vite/client" />
/*
 * PDF.js setup for drawing previews. Import this module on demand: it brings in PDF.js and its
 * worker. The legacy build is used because the standard one needs very recent browsers.
 */
import { AnnotationMode, getDocument, PDFWorker, version } from 'pdfjs-dist/legacy/build/pdf.mjs';
// The viewer reads the PDF.js library that the import above registers, so it must come second.
import {
  EventBus,
  FindState,
  LinkTarget,
  PDFFindController,
  PDFLinkService,
  PDFViewer,
} from 'pdfjs-dist/legacy/web/pdf_viewer.mjs';
import 'pdfjs-dist/legacy/web/pdf_viewer.css';
// Bundled as .js: many web servers do not send a JavaScript type for .mjs files.
import PdfJsWorker from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?worker';
import type { DrawingFit, DrawingTool, DrawingView, DrawingViewState } from './types';

const fitValues: Record<DrawingFit, string> = { page: 'page-fit', width: 'page-width' };

/** Fonts, character maps and image decoders that PDF.js loads when a drawing needs them. */
function assetUrl(folder: string) {
  const base = new URL(import.meta.env.BASE_URL, document.baseURI);
  return new URL(`assets/pdfjs-${version}/${folder}/`, base).href;
}

/** Opens a PDF with its own worker. Both are released when the signal aborts. */
async function loadPdf(file: Blob, signal: AbortSignal) {
  const data = new Uint8Array(await file.arrayBuffer());
  signal.throwIfAborted();
  const port = new PdfJsWorker();
  const worker = PDFWorker.create({ port } as unknown as Parameters<typeof PDFWorker.create>[0]);
  const loading = getDocument({
    data,
    worker,
    cMapUrl: assetUrl('cmaps'),
    standardFontDataUrl: assetUrl('standard_fonts'),
    wasmUrl: assetUrl('wasm'),
    iccUrl: assetUrl('iccs'),
  });
  const release = () => {
    void loading
      .destroy()
      .catch(() => undefined)
      .finally(() => {
        worker.destroy();
        port.terminate();
      });
  };
  signal.addEventListener('abort', release, { once: true });
  const pdf = await loading.promise.catch((error: unknown) => {
    if (!signal.aborted) {
      signal.removeEventListener('abort', release);
      release();
    }
    throw error;
  });
  signal.throwIfAborted();
  return pdf;
}

/** A PNG picture of the first page, with its longer side `size` pixels long. */
export async function renderFirstPage(
  file: Blob,
  size: number,
  signal: AbortSignal
): Promise<Blob> {
  // Release PDF.js as soon as the picture is made, or when the caller stops.
  const done = new AbortController();
  const stop = () => done.abort();
  signal.throwIfAborted();
  signal.addEventListener('abort', stop, { once: true });
  try {
    const pdf = await loadPdf(file, done.signal);
    const page = await pdf.getPage(1);
    signal.throwIfAborted();
    const natural = page.getViewport({ scale: 1 });
    const viewport = page.getViewport({ scale: size / Math.max(natural.width, natural.height) });
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(viewport.width));
    canvas.height = Math.max(1, Math.round(viewport.height));
    await page.render({ canvas, viewport, annotationMode: AnnotationMode.ENABLE }).promise;
    signal.throwIfAborted();
    return await new Promise<Blob>((resolve, reject) =>
      canvas.toBlob(
        (image) => (image ? resolve(image) : reject(new Error('The page could not be drawn.'))),
        'image/png'
      )
    );
  } finally {
    signal.removeEventListener('abort', stop);
    stop();
  }
}

export async function openDrawing(
  container: HTMLDivElement,
  file: Blob,
  onChange: (state: DrawingViewState) => void,
  signal: AbortSignal
): Promise<DrawingView> {
  const pdf = await loadPdf(file, signal);

  const pages = document.createElement('div');
  pages.className = 'pdfViewer';
  container.replaceChildren(pages);
  const eventBus = new EventBus();
  const linkService = new PDFLinkService({ eventBus, externalLinkTarget: LinkTarget.BLANK });
  const findController = new PDFFindController({ eventBus, linkService });
  const viewer = new PDFViewer({
    container,
    viewer: pages,
    eventBus,
    linkService,
    findController,
    annotationMode: AnnotationMode.ENABLE,
    // Missing from the published types.
    ...{ abortSignal: signal },
  });
  linkService.setViewer(viewer);

  let state: DrawingViewState = {
    page: 1,
    pageCount: pdf.numPages,
    zoom: 1,
    fit: 'page',
    search: null,
  };
  const update = (change: Partial<DrawingViewState>) => {
    if (signal.aborted) return;
    state = { ...state, ...change };
    onChange(state);
  };
  const fitTo = (fit: DrawingFit) => {
    viewer.currentScaleValue = fitValues[fit];
    update({ fit });
  };
  const zoomBy = (scaleFactor: number, origin?: [number, number]) => {
    viewer.updateScale({ scaleFactor, origin, drawingDelay: 200 });
    update({ fit: null });
  };

  const ready = new Promise<void>((resolve) =>
    eventBus.on(
      'pagesinit',
      () => {
        fitTo('page');
        resolve();
      },
      { once: true }
    )
  );
  eventBus.on('pagechanging', ({ pageNumber }: { pageNumber: number }) =>
    update({ page: pageNumber })
  );
  eventBus.on('scalechanging', ({ scale }: { scale: number }) => update({ zoom: scale }));
  const count = ({ current, total }: { current: number; total: number }) => {
    if (state.search) update({ search: { ...state.search, current, total } });
  };
  eventBus.on('updatefindmatchescount', (event: { matchesCount: SearchCount }) =>
    count(event.matchesCount)
  );
  eventBus.on('updatefindcontrolstate', (event: { state: number; matchesCount: SearchCount }) => {
    if (state.search)
      update({
        search: { ...event.matchesCount, pending: event.state === FindState.PENDING },
      });
  });

  // Keep "fit" while the panel, window or full screen size changes.
  const resize = new ResizeObserver(() => {
    if (state.fit && viewer.pagesCount && container.clientWidth)
      viewer.currentScaleValue = fitValues[state.fit];
    viewer.update();
  });
  resize.observe(container);

  // Ctrl+wheel (also a trackpad pinch) zooms at the pointer. A plain wheel scrolls.
  container.addEventListener(
    'wheel',
    (event) => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const pixels =
        event.deltaMode === WheelEvent.DOM_DELTA_PIXEL ? event.deltaY : event.deltaY * 30;
      const factor = Math.exp(-Math.max(-120, Math.min(120, pixels)) / 400);
      zoomBy(factor, [event.clientX, event.clientY]);
    },
    { passive: false, signal }
  );

  // Drag with the pan tool, or with the middle button in either tool. Touch scrolls natively.
  let tool: DrawingTool = 'pan';
  let drag: { id: number; x: number; y: number } | null = null;
  container.addEventListener(
    'pointerdown',
    (event) => {
      if (event.pointerType === 'touch') return;
      const pan = event.button === 1 || (event.button === 0 && tool === 'pan');
      if (!pan || (event.target as Element).closest('a, button, input')) return;
      // The scrollbars belong to the container but lie outside its client area.
      const box = container.getBoundingClientRect();
      if (
        event.clientX - box.left >= container.clientWidth ||
        event.clientY - box.top >= container.clientHeight
      )
        return;
      event.preventDefault();
      container.focus({ preventScroll: true });
      container.setPointerCapture(event.pointerId);
      container.dataset.dragging = 'true';
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
    },
    { signal }
  );
  container.addEventListener(
    'pointermove',
    (event) => {
      if (drag?.id !== event.pointerId) return;
      container.scrollLeft -= event.clientX - drag.x;
      container.scrollTop -= event.clientY - drag.y;
      drag = { ...drag, x: event.clientX, y: event.clientY };
    },
    { signal }
  );
  const endDrag = () => {
    drag = null;
    delete container.dataset.dragging;
  };
  container.addEventListener('pointerup', endDrag, { signal });
  container.addEventListener('pointercancel', endDrag, { signal });

  signal.addEventListener(
    'abort',
    () => {
      resize.disconnect();
      endDrag();
      container.replaceChildren();
    },
    { once: true }
  );

  viewer.setDocument(pdf);
  linkService.setDocument(pdf);
  await ready;
  signal.throwIfAborted();

  return {
    goToPage: (page) => {
      viewer.currentPageNumber = Math.max(1, Math.min(pdf.numPages, Math.trunc(page)));
    },
    zoomIn: () => zoomBy(1.25),
    zoomOut: () => zoomBy(1 / 1.25),
    fit: fitTo,
    rotate: () => {
      viewer.pagesRotation = (viewer.pagesRotation + 90) % 360;
      if (state.fit) fitTo(state.fit);
    },
    setTool: (next) => {
      tool = next;
    },
    search: (query, step) => {
      update({ search: query ? (state.search ?? { current: 0, total: 0, pending: true }) : null });
      eventBus.dispatch('find', {
        source: container,
        type: step ? 'again' : '',
        query,
        caseSensitive: false,
        entireWord: false,
        highlightAll: true,
        findPrevious: step === 'previous',
        matchDiacritics: false,
      });
    },
  };
}

type SearchCount = { current: number; total: number };
