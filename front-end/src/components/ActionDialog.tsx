import { useEffect, useRef, type ReactNode } from 'react';

type ActionDialogProps = {
  title: string;
  onClose: () => void;
  children: ReactNode;
  /** Extra class, e.g. a wider variant. */
  className?: string;
  /** Hide the dialog's own heading when the content brings one. */
  showTitle?: boolean;
};

export function ActionDialog({
  title,
  onClose,
  children,
  className,
  showTitle = true,
}: ActionDialogProps) {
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
      className={className ? `action-dialog ${className}` : 'action-dialog'}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      {showTitle && <h2>{title}</h2>}
      {children}
    </dialog>
  );
}
