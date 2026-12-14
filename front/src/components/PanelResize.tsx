import { useRef, useState } from 'react';

export function usePanelWidth(key: string, initial: number, min: number, max: number) {
  const clamp = (size: number) => Math.max(min, Math.min(max, Math.round(size)));
  const [width, setWidth] = useState(() => {
    try {
      return clamp(Number(localStorage.getItem(key)) || initial);
    } catch {
      return initial;
    }
  });
  return {
    width,
    min,
    max,
    resize(size: number, save = false) {
      const next = clamp(size);
      setWidth(next);
      if (save) {
        try {
          localStorage.setItem(key, String(next));
        } catch {
          /* Storage is optional. */
        }
      }
    },
    reset: initial,
  };
}

export function PanelResize({
  panel,
  side,
  label,
}: {
  panel: ReturnType<typeof usePanelWidth>;
  side: 'left' | 'right';
  label: string;
}) {
  const drag = useRef<{ x: number; width: number } | null>(null);
  const sign = side === 'left' ? 1 : -1;
  const move = (x: number, save = false) => {
    if (drag.current) panel.resize(drag.current.width + sign * (x - drag.current.x), save);
  };
  return (
    <div
      role="separator"
      tabIndex={0}
      aria-label={label}
      aria-orientation="vertical"
      aria-valuemin={panel.min}
      aria-valuemax={panel.max}
      aria-valuenow={panel.width}
      aria-valuetext={panel.width + ' pixels'}
      className="panel-resize"
      title="Drag or use arrow keys to resize. Double-click to reset."
      onPointerDown={(event) => {
        if (event.button !== 0) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        drag.current = { x: event.clientX, width: panel.width };
      }}
      onPointerMove={(event) => move(event.clientX)}
      onPointerUp={(event) => {
        move(event.clientX, true);
        drag.current = null;
      }}
      onLostPointerCapture={() => {
        drag.current = null;
      }}
      onDoubleClick={() => panel.resize(panel.reset, true)}
      onKeyDown={(event) => {
        const steps: Record<string, number> = {
          ArrowLeft: panel.width - sign * 12,
          ArrowRight: panel.width + sign * 12,
          Home: panel.min,
          End: panel.max,
          Enter: panel.reset,
        };
        if (!Object.hasOwn(steps, event.key)) return;
        event.preventDefault();
        panel.resize(steps[event.key], true);
      }}
    />
  );
}
