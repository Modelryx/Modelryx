import { useEffect, useMemo, useRef } from 'react';
import { cubeFaces, cubeTransform, FACE_NAMES } from './viewCubeModel';
import type { ModelryxViewer, UpAxis } from '../viewer';

/** Shows which way the model is turned. Click a face, edge or corner to look from there. */
export function ViewCube({ viewer, upAxis }: { viewer: ModelryxViewer | null; upAxis: UpAxis }) {
  const cube = useRef<HTMLDivElement>(null);
  const faces = useMemo(() => cubeFaces(upAxis), [upAxis]);
  useEffect(() => {
    if (!viewer) return;
    // Set directly, because this happens on every frame while the model is turned.
    const turn = ({ rotation }: { rotation: number[] }) => {
      if (cube.current) cube.current.style.transform = cubeTransform(rotation);
    };
    turn({ rotation: viewer.getViewRotation() });
    return viewer.on('cameraChanged', turn);
  }, [viewer]);
  if (!viewer) return null;
  return (
    <div className="view-cube" role="group" aria-label="View cube">
      <div ref={cube}>
        {faces.map((face) => (
          <div key={face.view} className="view-cube-face" style={{ transform: face.transform }}>
            {face.cells.map((cell) => (
              <button
                key={cell.label}
                aria-label={`${cell.label} view`}
                title={cell.label}
                // Edges and corners are for the pointer; the faces are enough for the keyboard.
                tabIndex={cell.isFace ? 0 : -1}
                onClick={() => viewer.setViewDirection(cell.direction)}
              >
                {cell.isFace && FACE_NAMES[face.view]}
              </button>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}
