import { useRef } from 'react';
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

/**
 * The one Ask Modelryx entry point: a button on every page that opens the same conversation in
 * a drawer. Pages add what they show through useAssistantPage. The /ai page shows the same
 * conversation full size, so the drawer is hidden there.
 */
export function AssistantPanel({ hidden = false }: { hidden?: boolean }) {
  const { page, open, setOpen, view } = useAssistant();
  const triggerRef = useRef<HTMLButtonElement>(null);
  if (hidden) return null;
  const close = () => {
    setOpen(false);
    window.requestAnimationFrame(() => triggerRef.current?.focus());
  };
  return (
    <>
      <button
        ref={triggerRef}
        className="assistant-trigger"
        type="button"
        aria-expanded={open}
        aria-controls="assistant-panel"
        onClick={() => setOpen(!open)}
      >
        <span aria-hidden="true">✦</span> Ask Modelryx
      </button>
      {open && (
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
          <AssistantBody view={view} />
        </aside>
      )}
    </>
  );
}
