import { Maximize2, Minimize2 } from 'lucide-react';

export function FullScreenButton({
  className,
  expanded,
  toggle,
}: {
  className: string;
  expanded: boolean;
  toggle: () => void;
}) {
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
