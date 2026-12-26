import { useCallback, useEffect } from 'react';
import { PageErrorBoundary } from '../components/PageLoader';
import { AssistantConversation } from './AssistantConversation';
import { AssistantGuide } from './AssistantGuide';
import { AssistantHistory } from './AssistantHistory';
import { useAssistant, type AssistantView } from './AssistantProvider';
import { PreviewBadge } from './PreviewBadge';
import './Assistant.css';

/** The body for the current view: conversation, history or the "What can I ask?" guide. */
export function AssistantBody({ view }: { view: AssistantView }) {
  if (view === 'history') return <AssistantHistory />;
  if (view === 'guide') return <AssistantGuide />;
  return <AssistantConversation autoFocus />;
}

/** Title bar actions shared by the drawer and the full page: guide, history, new conversation. */
export function AssistantToolbar({ onClose }: { onClose?: () => void }) {
  const { view, setView, newConversation, busy, exchanges } = useAssistant();
  return (
    <div className="assistant-header-actions">
      {view === 'chat' ? (
        <>
          <button
            type="button"
            className="assistant-text-button"
            title="What can I ask?"
            onClick={() => setView('guide')}
          >
            Guide
          </button>
          <button
            type="button"
            className="assistant-text-button"
            onClick={() => setView('history')}
          >
            History
          </button>
        </>
      ) : (
        <button type="button" className="assistant-text-button" onClick={() => setView('chat')}>
          Back
        </button>
      )}
      <button
        type="button"
        className="assistant-text-button"
        disabled={busy || (view === 'chat' && exchanges.length === 0)}
        onClick={newConversation}
      >
        New
      </button>
      {onClose && (
        <button type="button" aria-label="Close Ask Modelryx" onClick={onClose}>
          ×
        </button>
      )}
    </div>
  );
}

function focusQuestion() {
  window.requestAnimationFrame(() => document.getElementById('assistant-question')?.focus());
}

/**
 * The one Ask Modelryx entry point: an ask box in the top bar of every page, also reached with
 * Ctrl+K (Cmd+K on a Mac). It opens the assistant pane, or moves focus to its question box when
 * the pane, or the full-size /ai page, is already showing.
 */
export function AssistantLauncher({ fullPage = false }: { fullPage?: boolean }) {
  const { open, setOpen, setView } = useAssistant();
  const showing = fullPage || open;
  const launch = useCallback(() => {
    if (!showing) setOpen(true);
    setView('chat');
    focusQuestion();
  }, [showing, setOpen, setView]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        launch();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [launch]);
  return (
    <button
      id="assistant-launcher"
      className="assistant-launcher"
      type="button"
      aria-expanded={fullPage ? undefined : open}
      aria-controls={fullPage || !open ? undefined : 'assistant-panel'}
      aria-keyshortcuts="Control+K Meta+K"
      onClick={launch}
    >
      <span className="assistant-launcher-mark" aria-hidden="true">
        ✦
      </span>
      <span className="assistant-launcher-label">Ask Modelryx</span>
      <span className="assistant-launcher-hint" aria-hidden="true">
        about parts, changes and documents
      </span>
      <kbd aria-hidden="true">Ctrl K</kbd>
    </button>
  );
}

/**
 * The Ask Modelryx pane. Pages add what they show through useAssistantPage. On wide screens it is
 * docked beside the page, which narrows to fit; on narrower screens it opens over the page. The
 * /ai page shows the same conversation full size, so the pane is hidden there.
 */
export function AssistantPanel({ hidden = false }: { hidden?: boolean }) {
  const { page, open, setOpen, view, exchanges } = useAssistant();
  if (hidden || !open) return null;
  const close = () => {
    setOpen(false);
    window.requestAnimationFrame(() => document.getElementById('assistant-launcher')?.focus());
  };
  return (
    <aside
      id="assistant-panel"
      className="assistant-panel"
      aria-label="Ask Modelryx"
      onKeyDown={(event) => {
        if (event.key === 'Escape') close();
      }}
    >
      <header className="assistant-header">
        <div>
          <strong>
            Ask Modelryx <PreviewBadge />
          </strong>
          <span>{page?.label ?? 'All authorized Modelryx data'}</span>
        </div>
        <AssistantToolbar onClose={close} />
      </header>
      {/* The pane is outside the page, so without this its errors would blank the whole app. */}
      <PageErrorBoundary resetKey={`${view}-${exchanges.length}`}>
        <AssistantBody view={view} />
      </PageErrorBoundary>
    </aside>
  );
}
