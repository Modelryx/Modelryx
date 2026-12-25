import { useEffect, useMemo, useRef, useState } from 'react';
import { readUpAxis } from '../viewer/upAxisPreference';
import type { ComparisonMode, ModelryxViewer, PartChange, PartStatus } from '../viewer';
import { authorizedFetch, serverApiUrl, type ComparisonChange } from '../workflow-api';
import './Comparison.css';

const modes: [ComparisonMode, string][] = [
  ['changes', 'Changes'],
  ['from', 'Before'],
  ['overlay', 'Overlay'],
  ['to', 'After'],
];
const statuses: [PartStatus, string][] = [
  ['added', 'Added'],
  ['removed', 'Removed'],
  ['changed', 'Changed'],
  ['moved', 'Moved'],
  ['similar', 'Nearly the same'],
  ['unchanged', 'Unchanged'],
];
/** More rows than this do not help anyone, and are slow to draw. */
const LIST_LIMIT = 200;

export function bomOccurrenceIds(changes: ComparisonChange[]): string[] {
  const keys = [
    'from_occurrence_key',
    'to_occurrence_key',
    'from_native_occurrence_key',
    'to_native_occurrence_key',
    'occurrence_key',
  ];
  return [
    ...new Set(
      changes
        .flatMap((change) => keys.map((key) => change.metadata[key]))
        .filter((value): value is string => typeof value === 'string' && value.length > 0)
    ),
  ];
}

type Side = { revisionId: string; snapshotId?: string };

/** The packaged preview brings its part names. A plain model needs its structure file for them. */
async function fetchModel({ revisionId, snapshotId }: Side, signal: AbortSignal) {
  const query = snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : '';
  const get = (path: string) =>
    authorizedFetch(serverApiUrl(`/revisions/${encodeURIComponent(revisionId)}/${path}`), {
      signal,
    });
  if (!snapshotId) {
    const response = await get('preview');
    if (response.ok) {
      const blob = await response.blob();
      return { model: new File([blob], `revision-${revisionId}.pfg`, { type: blob.type }) };
    }
  }
  const response = await get(`preview/model${query}`);
  if (!response.ok)
    throw new Error('A 3D preview is unavailable for one or both selected versions');
  const structure = await get(`preview/metadata${query}`)
    .then((result) => (result.ok ? result.text() : undefined))
    .catch(() => undefined);
  return { model: await response.blob(), structure };
}

function summaryOf(changes: PartChange[]): string {
  const same = (status: PartStatus) => status === 'unchanged' || status === 'similar';
  if (!changes.length) return 'There are no parts to compare.';
  if (changes.every(({ status }) => status === 'unchanged'))
    return 'The two 3D models are the same.';
  if (changes.every(({ status }) => same(status)))
    return 'No clear differences. The small ones can come from previews made with a different detail.';
  return '';
}

export function ComparisonViewer({
  fromId,
  toId,
  bomChanges,
  fromSnapshotId,
  toSnapshotId,
}: {
  fromId: string;
  toId: string;
  bomChanges: ComparisonChange[];
  fromSnapshotId?: string;
  toSnapshotId?: string;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<ModelryxViewer | undefined>(undefined);
  const [mode, setMode] = useState<ComparisonMode>('changes');
  const [message, setMessage] = useState('Loading 3D comparison…');
  const [changes, setChanges] = useState<PartChange[]>([]);
  const [hidden, setHidden] = useState<PartStatus[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const controller = new AbortController();
    const { signal } = controller;
    setMode('changes');
    setMessage('Loading 3D comparison…');
    setChanges([]);
    setHidden([]);
    const load = async () => {
      try {
        const { ModelryxViewer } = await import('../viewer');
        // Only sets which way is up, so a failure here must not stop the comparison.
        const cadSystem = await authorizedFetch(serverApiUrl(`/revisions/${toId}`), { signal })
          .then(async (response) =>
            response.ok
              ? ((await response.json()) as { cad_system?: string }).cad_system
              : undefined
          )
          .catch(() => undefined);
        if (signal.aborted) return;
        const viewer = new ModelryxViewer(container, { upAxis: readUpAxis(cadSystem) });
        viewerRef.current = viewer;
        // The usual orange would look like a changed part.
        viewer.setSelectionColor('#7c3aed');
        viewer.on('selectionChanged', ({ occurrenceIds }) => setSelected(occurrenceIds));
        const [from, to] = await Promise.all([
          fetchModel({ revisionId: fromId, snapshotId: fromSnapshotId }, signal),
          fetchModel({ revisionId: toId, snapshotId: toSnapshotId }, signal),
        ]);
        if (signal.aborted) return;
        setMessage('Comparing the parts…');
        // Let the message appear first; comparing large models keeps the page busy for a moment.
        await new Promise((resolve) => window.setTimeout(resolve, 30));
        await viewer.loadComparison(from.model, to.model, {
          signal,
          structures: [from.structure, to.structure],
        });
        if (signal.aborted) return;
        setChanges(viewer.getPartChanges());
        setMessage('');
      } catch (reason) {
        if (!signal.aborted)
          setMessage(reason instanceof Error ? reason.message : 'Unable to load 3D comparison');
      }
    };
    void load();
    return () => {
      controller.abort();
      viewerRef.current?.dispose();
      viewerRef.current = undefined;
    };
  }, [fromId, toId, fromSnapshotId, toSnapshotId]);
  const changeMode = (next: ComparisonMode) => {
    setMode(next);
    viewerRef.current?.setComparisonMode(next);
  };
  const toggle = (status: PartStatus) => {
    const next = hidden.includes(status)
      ? hidden.filter((entry) => entry !== status)
      : [...hidden, status];
    setHidden(next);
    viewerRef.current?.setShownStatuses(
      statuses.map(([entry]) => entry).filter((entry) => !next.includes(entry))
    );
  };
  const counts = useMemo(() => {
    const result = new Map<PartStatus, number>();
    changes.forEach(({ status }) => result.set(status, (result.get(status) ?? 0) + 1));
    return result;
  }, [changes]);
  const rows = useMemo(
    () =>
      statuses
        .filter(([status]) => status !== 'unchanged')
        .flatMap(([status, label]) =>
          changes.flatMap((change, index) =>
            change.status === status ? [{ change, index, label }] : []
          )
        ),
    [changes]
  );
  const affected = bomOccurrenceIds(bomChanges);
  const ready = !message;
  const colored = mode === 'changes';
  return (
    <section className="comparison-viewer-panel">
      <div className="comparison-viewer-toolbar">
        <div>
          <p className="eyebrow">Loaded on demand</p>
          <h2>3D comparison</h2>
        </div>
        <div role="group" aria-label="3D comparison mode">
          {modes.map(([value, label]) => (
            <button
              className={mode === value ? 'active' : ''}
              aria-pressed={mode === value}
              disabled={!ready}
              key={value}
              onClick={() => changeMode(value)}
            >
              {label}
            </button>
          ))}
        </div>
        {affected.length > 0 && (
          <button disabled={!ready} onClick={() => viewerRef.current?.selectOccurrences(affected)}>
            Highlight changed BOM occurrences
          </button>
        )}
      </div>
      {ready && summaryOf(changes) && <p role="status">{summaryOf(changes)}</p>}
      <div className="comparison-viewer-body" data-list={rows.length > 0}>
        <div className="comparison-viewer">
          <div ref={containerRef} className="comparison-viewer-canvas" />
          {message && (
            <div className="comparison-viewer-message" role="status">
              {message}
            </div>
          )}
        </div>
        {rows.length > 0 && (
          <div className="comparison-parts">
            <h3>Differences ({rows.length})</h3>
            <ul>
              {rows.slice(0, LIST_LIMIT).map(({ change, index, label }) => (
                <li key={index}>
                  <button
                    aria-pressed={change.occurrenceIds.some((id) => selected.includes(id))}
                    onClick={() => viewerRef.current?.showPartChange(index)}
                  >
                    <span className="status-swatch" data-status={change.status} />
                    <span>{change.name}</span>
                    <small>
                      {label}
                      {change.within !== undefined &&
                        ` (within ${Number((change.within * 1000).toPrecision(2))} mm)`}
                    </small>
                  </button>
                </li>
              ))}
            </ul>
            {rows.length > LIST_LIMIT && (
              <p>
                The first {LIST_LIMIT} are listed. All {rows.length} are colored in the model.
              </p>
            )}
          </div>
        )}
      </div>
      {colored ? (
        <fieldset className="comparison-statuses" disabled={!ready}>
          <legend>Show</legend>
          {statuses
            .filter(([status]) => counts.has(status))
            .map(([status, label]) => (
              <label key={status}>
                <input
                  type="checkbox"
                  checked={!hidden.includes(status)}
                  onChange={() => toggle(status)}
                />
                <span className="status-swatch" data-status={status} />
                {label} ({counts.get(status)})
              </label>
            ))}
          {counts.has('changed') && (
            <small>
              On a changed part, orange is new surface and see-through red is surface that is gone.
            </small>
          )}
        </fieldset>
      ) : (
        <p className="comparison-legend">
          <span className="removed-swatch" />
          Before {fromSnapshotId ? 'version' : 'revision'} <span className="added-swatch" />
          After {toSnapshotId ? 'version' : 'revision'}
        </p>
      )}
    </section>
  );
}
