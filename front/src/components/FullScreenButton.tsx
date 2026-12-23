import { Maximize2, Minimize2 } from 'lucide-react';
import { createContext, useContext } from 'react';

/** Full screen state of the surrounding preview, shared by all its full screen buttons. */
export const FullScreenContext = createContext<{ expanded: boolean; toggle: () => void } | null>(
  null
);

export function FullScreenButton({ className }: { className: string }) {
  const context = useContext(FullScreenContext);
  if (!context) return null;
  const { expanded, toggle } = context;
  const label = expanded ? 'Exit full screen' : 'Full screen';
  return (
    <button
      className={className}
      type="button"
      title={label}
      aria-label={label}
      aria-pressed={expanded}
      onClick={toggle}
    >
      {expanded ? <Minimize2 /> : <Maximize2 />}
    </button>
  );
}
