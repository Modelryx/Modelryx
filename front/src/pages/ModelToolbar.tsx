import {
  Bookmark,
  Box,
  DraftingCompass,
  Eye,
  EyeOff,
  Focus,
  MapPin,
  Palette,
  PanelLeft,
  PanelRight,
  Ruler,
  Scan,
  SquaresIntersect,
  SquareSplitHorizontal,
  Trash2,
  Ungroup,
} from 'lucide-react';
import type { ViewTools } from './ModelViewTools';
import type { ModelryxViewer, Projection, RenderMode, StandardView, UpAxis } from '../viewer';
import { upAxisName } from '../viewer/upAxis';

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
export const projections: [Projection, string][] = [
  ['perspective', 'Perspective'],
  ['parallel', 'Parallel'],
];
/** Those to choose from, and the one that is there, which a view of the CAD file can have set. */
export const upAxes = (current: UpAxis) =>
  [...new Set<UpAxis>(['z', 'y', current])].map((up) => [up, upAxisName(up)] as const);
export function ModelToolbar({
  viewer,
  selected,
  refresh,
  changeMode,
  mode,
  projection,
  changeProjection,
  upAxis,
  changeUpAxis,
  tools,
  colors,
  clashes,
  pmi,
  writing,
  savedViews,
  notes,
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
  projection: Projection;
  changeProjection: (projection: Projection) => void;
  upAxis: UpAxis;
  changeUpAxis: (upAxis: UpAxis) => void;
  tools: ViewTools;
  colors?: { open: boolean; toggle: () => void };
  clashes?: { open: boolean; available: boolean; toggle: () => void };
  /** Missing when the model has no dimensions or tolerances. */
  pmi?: { open: boolean; toggle: () => void };
  /** A note is being written, and the picture must stay. */
  writing?: boolean;
  /** Missing when views cannot be saved here. */
  savedViews?: { open: boolean; toggle: () => void };
  /** Missing when this preview cannot have notes. */
  notes?: { open: boolean; count: number; toggle: () => void };
  structure: boolean;
  details: boolean;
  toggleStructure: () => void;
  toggleDetails: () => void;
}) {
  const valid =
    !!selected.length && selected.every((id) => viewer?.isOccurrenceVisible(id) !== undefined);
  const canExplode = !!viewer?.canExplode();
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
          <span className="minor-label">Fit all</span>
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
          onChange={(event) => {
            const [kind, value] = event.target.value.split(':');
            if (kind === 'projection') changeProjection(value as Projection);
            else if (kind === 'up') changeUpAxis(value as UpAxis);
            else viewer?.setView(kind as StandardView);
          }}
        >
          <option value="" disabled>
            View
          </option>
          {views.map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
          <optgroup label="Camera">
            {projections.map(([id, label]) => (
              <option key={id} value={`projection:${id}`}>
                {label + (id === projection ? ' ✓' : '')}
              </option>
            ))}
          </optgroup>
          <optgroup label="Up direction">
            {upAxes(upAxis).map(([id, label]) => (
              <option key={id} value={`up:${id}`}>
                {label + (id === upAxis ? ' ✓' : '')}
              </option>
            ))}
          </optgroup>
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
          <span className="minor-label">Isolate</span>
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
          <span className="minor-label">Show all</span>
        </button>
        <i />
        <button
          title="Section view: cut the model open"
          aria-label="Section view"
          aria-pressed={!!tools.section}
          disabled={!viewer}
          onClick={tools.toggleSection}
        >
          <SquareSplitHorizontal />
          <span>Section</span>
        </button>
        <button
          title={
            viewer && !canExplode
              ? 'This model has only one component'
              : 'Exploded view: move components apart'
          }
          aria-label="Exploded view"
          aria-pressed={tools.explosion !== undefined}
          disabled={!canExplode}
          onClick={tools.toggleExplosion}
        >
          <Ungroup />
          <span>Explode</span>
        </button>
        {colors && (
          <button
            title="Color parts by material, class or state"
            aria-label="Color parts by data"
            aria-pressed={colors.open}
            disabled={!viewer}
            onClick={colors.toggle}
          >
            <Palette />
            <span>Color</span>
          </button>
        )}
        {pmi && (
          <button
            title="PMI: dimensions, tolerances and notes on the model"
            aria-label="Dimensions and tolerances"
            aria-pressed={pmi.open}
            onClick={pmi.toggle}
          >
            <DraftingCompass />
            <span>PMI</span>
          </button>
        )}
        {clashes && (
          <button
            title={
              viewer && !clashes.available
                ? 'This model has only one part'
                : 'Clashes: find parts that take up the same space'
            }
            aria-label="Clashes"
            aria-pressed={clashes.open}
            disabled={!viewer || !clashes.available || (clashes.open && writing)}
            onClick={clashes.toggle}
          >
            <SquaresIntersect />
            <span>Clashes</span>
          </button>
        )}
        {savedViews && (
          <button
            title="3D views: save this picture or open a saved one"
            aria-label="3D views"
            aria-pressed={savedViews.open}
            disabled={!viewer}
            onClick={savedViews.toggle}
          >
            <Bookmark />
            <span>Views</span>
          </button>
        )}
        {notes && (
          <button
            title="Notes on places of the model"
            aria-label={`Notes${notes.count ? `, ${notes.count} open` : ''}`}
            aria-pressed={notes.open}
            disabled={!viewer}
            onClick={notes.toggle}
          >
            <MapPin />
            <span>Notes</span>
            {notes.count > 0 && <b className="note-count">{notes.count}</b>}
          </button>
        )}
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
              case 'diameter':
                viewer?.startDiameterMeasurement();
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
          <option value="diameter">Diameter or radius</option>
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
