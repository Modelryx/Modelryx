import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import {
  ChevronDown,
  ChevronUp,
  Download,
  ExternalLink,
  Hand,
  MoveHorizontal,
  RotateCw,
  Scan,
  TextSelect,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { Button } from '../components/Button';
import type { DrawingTool, DrawingView, DrawingViewState } from './types';
import './DrawingViewer.css';

function openError(reason: unknown) {
  const name = reason instanceof Error ? reason.name : '';
  if (name === 'PasswordException')
    return 'This PDF is protected by a password. Open the original to view it.';
  if (name === 'InvalidPDFException') return 'This file is damaged or is not a valid PDF.';
  return 'The drawing could not be displayed here. Try again or open the original.';
}

/** Shows a drawing PDF with PDF.js. `url` is an object URL of the same file. */
export function DrawingViewer({
  file,
  url,
  filename,
}: {
  file: Blob;
  url: string;
  filename: string;
}) {
  const stage = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<DrawingView | null>(null);
  const [state, setState] = useState<DrawingViewState | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [tool, setTool] = useState<DrawingTool>('pan');
  const [pageText, setPageText] = useState('1');
  const [query, setQuery] = useState('');
  const page = state?.page ?? 1;
  const pageCount = state?.pageCount ?? 1;

  useEffect(() => {
    const controller = new AbortController();
    setView(null);
    setState(null);
    setError('');
    setQuery('');
    const open = async () => {
      try {
        const { openDrawing } = await import('./pdfEngine');
        if (controller.signal.aborted || !stage.current) return;
        const next = await openDrawing(stage.current, file, setState, controller.signal);
        if (!controller.signal.aborted) setView(next);
      } catch (reason) {
        if (!controller.signal.aborted) setError(openError(reason));
      }
    };
    void open();
    return () => controller.abort();
  }, [file, attempt]);
  useEffect(() => setPageText(String(page)), [page]);
  useEffect(() => view?.setTool(tool), [view, tool]);
  useEffect(() => {
    if (!view) return;
    const timer = setTimeout(() => view.search(query.trim()), 250);
    return () => clearTimeout(timer);
  }, [view, query]);

  const goToTypedPage = () => {
    const next = Number(pageText);
    if (pageText.trim() && Number.isFinite(next)) view?.goToPage(next);
    setPageText(String(page));
  };
  const stageKey = (event: KeyboardEvent) => {
    if (!view || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === '+' || event.key === '=') view.zoomIn();
    else if (event.key === '-') view.zoomOut();
    else if (event.key === '0') view.fit('page');
    else return;
    event.preventDefault();
  };
  const search = state?.search;
  const searchStatus = !search
    ? ''
    : search.total
      ? `${search.current} of ${search.total}`
      : search.pending
        ? 'Searching…'
        : 'No matches';

  return (
    <div className="drawing-viewer">
      <div className="model-tools" role="group" aria-label="Drawing controls">
        <div className="tool-strip">
          <button
            type="button"
            title="Previous page"
            aria-label="Previous page"
            disabled={!view || page <= 1}
            onClick={() => view?.goToPage(page - 1)}
          >
            <ChevronUp />
          </button>
          <button
            type="button"
            title="Next page"
            aria-label="Next page"
            disabled={!view || page >= pageCount}
            onClick={() => view?.goToPage(page + 1)}
          >
            <ChevronDown />
          </button>
          <label className="drawing-page">
            <input
              aria-label="Page number"
              inputMode="numeric"
              value={pageText}
              disabled={!view}
              onChange={(event) => setPageText(event.target.value)}
              onBlur={goToTypedPage}
              onKeyDown={(event) => {
                if (event.key === 'Enter') goToTypedPage();
              }}
            />
            of {pageCount}
          </label>
          <i />
          <button
            type="button"
            title="Zoom out"
            aria-label="Zoom out"
            disabled={!view}
            onClick={() => view?.zoomOut()}
          >
            <ZoomOut />
          </button>
          <output className="drawing-zoom" aria-label="Zoom">
            {Math.round((state?.zoom ?? 1) * 100)}%
          </output>
          <button
            type="button"
            title="Zoom in"
            aria-label="Zoom in"
            disabled={!view}
            onClick={() => view?.zoomIn()}
          >
            <ZoomIn />
          </button>
          <button
            type="button"
            title="Fit page"
            aria-label="Fit page"
            aria-pressed={state?.fit === 'page'}
            disabled={!view}
            onClick={() => view?.fit('page')}
          >
            <Scan />
          </button>
          <button
            type="button"
            title="Fit width"
            aria-label="Fit width"
            aria-pressed={state?.fit === 'width'}
            disabled={!view}
            onClick={() => view?.fit('width')}
          >
            <MoveHorizontal />
          </button>
          <button
            type="button"
            title="Rotate clockwise"
            aria-label="Rotate clockwise"
            disabled={!view}
            onClick={() => view?.rotate()}
          >
            <RotateCw />
          </button>
          <i />
          <button
            type="button"
            title="Pan"
            aria-label="Pan"
            aria-pressed={tool === 'pan'}
            onClick={() => setTool('pan')}
          >
            <Hand />
          </button>
          <button
            type="button"
            title="Select text"
            aria-label="Select text"
            aria-pressed={tool === 'select'}
            onClick={() => setTool('select')}
          >
            <TextSelect />
          </button>
          <i />
          <input
            type="search"
            className="drawing-search"
            aria-label="Search text in drawing"
            placeholder="Search text"
            value={query}
            disabled={!view}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && query.trim())
                view?.search(query.trim(), event.shiftKey ? 'previous' : 'next');
            }}
          />
          {!!search?.total && (
            <>
              <button
                type="button"
                title="Previous match"
                aria-label="Previous match"
                onClick={() => view?.search(query.trim(), 'previous')}
              >
                <ChevronUp />
              </button>
              <button
                type="button"
                title="Next match"
                aria-label="Next match"
                onClick={() => view?.search(query.trim(), 'next')}
              >
                <ChevronDown />
              </button>
            </>
          )}
          <span className="drawing-matches" role="status">
            {searchStatus}
          </span>
        </div>
        <a
          href={url}
          target="_blank"
          rel="noreferrer"
          title="Open original to print"
          aria-label="Open original to print"
        >
          <ExternalLink />
        </a>
        <a href={url} download={filename} title="Download PDF" aria-label="Download PDF">
          <Download />
        </a>
      </div>
      <div className="drawing-stage">
        <div
          ref={stage}
          className="drawing-pages"
          data-tool={tool}
          role="region"
          aria-label={`Drawing ${filename}`}
          tabIndex={0}
          onKeyDown={stageKey}
        />
        {!view && !error && (
          <p className="model-message" role="status">
            Opening drawing…
          </p>
        )}
        {error && (
          <div className="model-message" role="alert">
            {error}
            <Button variant="secondary" onClick={() => setAttempt((value) => value + 1)}>
              Retry
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}
