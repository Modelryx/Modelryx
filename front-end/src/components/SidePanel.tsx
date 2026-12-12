import { useEffect, useRef, type ReactNode } from 'react';

type SidePanelProps = {
  /** Accessible name; the content usually shows its own heading. */
  title: string;
  onClose: () => void;
  children: ReactNode;
  /** Wider panel for side-by-side content such as comparisons. */
  wide?: boolean;
};

/**
 * A modal panel that slides in from the right over the current page, for longer tasks
 * (edit, generate, compare) that should not replace the page the person is looking at.
 */
export function SidePanel({ title, onClose, children, wide = false }: SidePanelProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    returnFocus.current = document.activeElement as HTMLElement | null;
    dialog.showModal();
    return () => {
      dialog.close();
      returnFocus.current?.focus();
    };
  }, []);

  return (
    <dialog
      ref={ref}
      className={wide ? 'side-panel side-panel--wide' : 'side-panel'}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        // A click on the backdrop lands on the dialog element itself.
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="side-panel-body">
        <button
          type="button"
          className="button button--ghost side-panel-close"
          aria-label={`Close ${title}`}
          onClick={onClose}
        >
          ×
        </button>
        {children}
      </div>
    </dialog>
  );
}
