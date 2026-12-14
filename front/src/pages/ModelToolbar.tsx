import { Box, Eye, EyeOff, Focus, PanelLeft, PanelRight, Ruler, Scan, Trash2 } from 'lucide-react';
import type { ModelryxViewer, RenderMode, StandardView } from '../viewer';

export const views: [StandardView, string][] = [
  ['iso', 'Isometric'],
  ['front', 'Front'],
  ['back', 'Back'],
  ['left', 'Left'],
  ['right', 'Right'],
  ['top', 'Top'],
  ['bottom', 'Bottom'],
];
export const modes: [RenderMode, string][] = [
  ['shaded', 'Shaded'],
  ['shaded-edges', 'Shaded + edges'],
  ['metal', 'Metal'],
  ['wireframe', 'Wireframe'],
];
export function ModelToolbar({
  viewer,
  selected,
  refresh,
  changeMode,
  mode,
  structure,
  details,
  toggleStructure,
  toggleDetails,
}: {
  viewer: ModelryxViewer | null;
  selected: string[];
  refresh: () => void;
  changeMode: (mode: RenderMode) => void;
  mode: RenderMode;
  structure: boolean;
  details: boolean;
  toggleStructure: () => void;
  toggleDetails: () => void;
}) {
  const valid =
    !!selected.length && selected.every((id) => viewer?.isOccurrenceVisible(id) !== undefined);
  return (
    <div className="model-tools" role="group" aria-label="Model controls">
      <button
        aria-pressed={structure}
        aria-label="Structure"
        title="Structure"
        onClick={toggleStructure}
      >
        <PanelLeft />
      </button>
      <div className="tool-strip">
        <button
          title="Fit all"
          aria-label="Fit all"
          disabled={!viewer}
          onClick={() => viewer?.fitAll()}
        >
          <Scan />
          <span>Fit all</span>
        </button>
        <button
          title="Fit selection"
          aria-label="Fit selection"
          disabled={!valid}
          onClick={() => viewer?.fitSelection()}
        >
          <Focus />
        </button>
        <select
          aria-label="Standard view"
          title="Standard view"
          value=""
          disabled={!viewer}
          onChange={(event) => viewer?.setView(event.target.value as StandardView)}
        >
          <option value="" disabled>
            View
          </option>
          {views.map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <select
          aria-label="Display style"
          value={mode}
          disabled={!viewer}
          onChange={(event) => changeMode(event.target.value as RenderMode)}
        >
          {modes.map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <i />
        <button
          title="Isolate selection"
          aria-label="Isolate"
          disabled={!valid}
          onClick={() => {
            viewer?.isolateOccurrences(selected);
            refresh();
          }}
        >
          <Box />
          <span>Isolate</span>
        </button>
        <button
          title="Hide selection"
          aria-label="Hide selection"
          disabled={!valid}
          onClick={() => {
            viewer?.hideOccurrences(selected);
            refresh();
          }}
        >
          <EyeOff />
        </button>
        <button
          title="Show all"
          aria-label="Show all"
          disabled={!viewer}
          onClick={() => {
            viewer?.showAll();
            refresh();
          }}
        >
          <Eye />
          <span>Show all</span>
        </button>
        <i />
        <button
          title="Measure distance"
          aria-label="Distance"
          disabled={!viewer}
          onClick={() => viewer?.startDistanceMeasurement()}
        >
          <Ruler />
        </button>
        <select
          aria-label="Measurement tool"
          value=""
          disabled={!viewer}
          onChange={(event) => {
            switch (event.target.value) {
              case 'distance':
                viewer?.startDistanceMeasurement();
                break;
              case 'edge':
                viewer?.startEdgeMeasurement();
                break;
              case 'angle':
                viewer?.startAngleMeasurement();
                break;
              case 'point':
                viewer?.startPointMeasurement();
                break;
            }
          }}
        >
          <option value="" disabled>
            Measure
          </option>
          <option value="distance">Distance</option>
          <option value="edge">Edge length</option>
          <option value="angle">Angle</option>
          <option value="point">Point coordinates</option>
        </select>
        <button
          title="Clear measurements"
          aria-label="Clear measurements"
          disabled={!viewer}
          onClick={() => viewer?.clearMeasurements()}
        >
          <Trash2 />
        </button>
      </div>
      <button
        aria-pressed={details}
        aria-label="Component details"
        title="Component details"
        onClick={toggleDetails}
      >
        <PanelRight />
      </button>
    </div>
  );
}
