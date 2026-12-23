import { useCallback, useEffect, useMemo, useState } from 'react';
import { X } from 'lucide-react';
import { useResource } from '../components/ResourceState';
import type { ModelryxViewer } from '../viewer';
import {
  colorChoices,
  groupShapes,
  hasValues,
  type ColorBy,
  type ColorGroup,
  type PreviewPartData,
} from './partColors';
import './ModelColors.css';

/** Colors the open model by what is known about its parts. */
export function useModelColors({
  viewer,
  revisionId,
  snapshotId,
}: {
  /** The viewer once its model is ready. */
  viewer: ModelryxViewer | null;
  revisionId: string;
  snapshotId?: string;
}) {
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState<ColorBy>();
  const query = snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : '';
  const data = useResource<PreviewPartData>(
    viewer && open ? `/revisions/${encodeURIComponent(revisionId)}/preview/part-data${query}` : null
  );
  const ready = open && !data.loading;
  const groups = useMemo(() => {
    if (!viewer || !ready) return undefined;
    const shapes = viewer.getColorShapes();
    return Object.fromEntries(
      colorChoices.map(([by]) => [by, groupShapes(shapes, data.data, by)])
    ) as Record<ColorBy, ColorGroup[]>;
  }, [viewer, ready, data.data]);
  // Start with something to see. A saved view has chosen already.
  const colorBy = chosen ?? (groups && colorChoices.find(([by]) => hasValues(groups[by]))?.[0]);

  useEffect(() => {
    if (!viewer) return;
    if (!open) viewer.colorParts(undefined);
    else if (groups && colorBy)
      viewer.colorParts(
        colorBy,
        new Map(groups[colorBy].flatMap(({ shapes, color }) => shapes.map((id) => [id, color])))
      );
  }, [viewer, open, groups, colorBy]);

  return {
    open,
    colorBy,
    groups,
    error: data.error,
    unlinkedLines: data.data?.unlinked ?? 0,
    choose: setChosen,
    toggle: () => {
      setOpen(!open);
      setChosen(undefined);
    },
    /** For a newly opened model, which has its own colors. */
    reset: useCallback(() => {
      setOpen(false);
      setChosen(undefined);
    }, []),
    /** For a saved view, which the viewer already shows. */
    adopt: (value: ColorBy | undefined) => {
      setOpen(!!value);
      setChosen(value);
    },
  };
}
export type ModelColors = ReturnType<typeof useModelColors>;

export function ModelColorsPanel({
  colors: { open, colorBy, groups, error, unlinkedLines, choose, toggle },
  viewer,
  selected,
  refresh,
}: {
  colors: ModelColors;
  viewer: ModelryxViewer | null;
  selected: string[];
  /** After parts were hidden or shown. */
  refresh: () => void;
}) {
  if (!viewer || !open) return null;
  const chosen = new Set(selected);
  const rows = (colorBy && groups?.[colorBy]) || [];
  return (
    <section className="model-colors" aria-label="Color by">
      <header>
        <strong>Color by</strong>
        <select
          aria-label="Color parts by"
          value={colorBy ?? ''}
          disabled={!groups}
          onChange={(event) => choose(event.target.value as ColorBy)}
        >
          {!colorBy && <option value="">{groups ? 'No data' : 'Loading…'}</option>}
          {colorChoices.map(([by, label]) => {
            const empty = !!groups && !hasValues(groups[by]);
            return (
              <option key={by} value={by} disabled={empty}>
                {label}
                {empty && ' (no data)'}
              </option>
            );
          })}
        </select>
        <button aria-label="Show CAD colors" title="Show CAD colors" onClick={toggle}>
          <X />
        </button>
      </header>
      {!groups && <p role="status">Loading data…</p>}
      {rows.length > 0 && (
        <ul>
          {rows.map(({ key, label, color, shapes, count }) => {
            const shown = viewer.isAnyShapeVisible(shapes);
            return (
              <li key={key} data-current={shapes.some((id) => chosen.has(id)) || undefined}>
                <input
                  type="checkbox"
                  aria-label={`Show ${label}`}
                  title={shown ? 'Hide these parts' : 'Show these parts'}
                  checked={shown}
                  onChange={() => {
                    viewer.showShapes(shapes, !shown);
                    refresh();
                  }}
                />
                <button title="Select these parts" onClick={() => viewer.selectShapes(shapes)}>
                  <i style={{ background: color }} />
                  <span>{label}</span>
                  <small>{count}</small>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {groups && !colorBy && (
        <p>There is no material, class or state for these parts, and none in the 3D file.</p>
      )}
      {error && (
        <p role="status">
          Only materials from the 3D file can be shown. The data of the items is not available:{' '}
          {error}
        </p>
      )}
      {unlinkedLines > 0 && (
        <p>
          {unlinkedLines === 1 ? '1 BOM line has' : `${unlinkedLines} BOM lines have`} no part in
          the 3D model.
        </p>
      )}
    </section>
  );
}
