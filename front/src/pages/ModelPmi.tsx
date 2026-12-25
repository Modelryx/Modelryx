import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Search, X } from 'lucide-react';
import { fetchPreviewBlob } from '../api';
import { useResource } from '../components/ResourceState';
import type { AnnotationMode, ModelryxViewer } from '../viewer';
import { PMI_GROUPS, pmiLine, pmiText, type PmiAnnotation, type PmiView } from './pmiText';
import type { CadViews } from './useCadViews';
import './ModelPmi.css';

const MOST_ROWS = 300;

/**
 * The annotations that an answer of Ask Modelryx is about, or the name of a view of the CAD file,
 * which shows its own. With both, only these of the view. Without either, all.
 */
type Asked = { ids?: ReadonlySet<string>; view?: string };
const NONE: never[] = [];

/** Dimensions, tolerances and notes that the CAD system placed on the open model. */
export function useModelPmi({
  viewer,
  revisionId,
  snapshotId,
}: {
  /** The viewer once its model is ready. */
  viewer: ModelryxViewer | null;
  revisionId: string;
  snapshotId?: string;
}) {
  const [mode, setMode] = useState<AnnotationMode>();
  const [selected, setSelected] = useState<string>();
  const [asked, setAsked] = useState<Asked>();
  /** The viewer that has the pictures. */
  const [loaded, setLoaded] = useState<ModelryxViewer>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const path = `/revisions/${encodeURIComponent(revisionId)}/preview/pmi`;
  const query = snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : '';
  const { data, error: missing } = useResource<{
    annotations: PmiAnnotation[];
    views?: PmiView[];
    pictures: boolean;
  }>(viewer ? path + query : null);
  const all = data?.annotations ?? NONE;
  const views = data?.views ?? (NONE as PmiView[]);
  /** A saved view can name one that another version does not have. */
  const view = asked?.view === undefined ? undefined : views.find((v) => v.name === asked.view);
  const annotations = useMemo(() => {
    const ids = asked?.ids ?? (view && new Set(view.annotations));
    return ids ? all.filter(({ stable_id }) => ids.has(stable_id)) : all;
  }, [all, asked, view]);
  const open = !!mode && all.length > 0;
  const ready = !!viewer && loaded === viewer;
  /** They were turned on, so the pictures around the model, or this one, should be visible at once. */
  const fit = useRef<boolean | string>(false);
  /** To be called when the picture has its size. */
  const fitted = useRef<() => void>();
  const fitLater = (what: boolean | string, then?: () => void) => {
    fit.current = what;
    fitted.current = then;
  };
  const panel = useRef<HTMLElement>(null);

  const wanted = open && !!data?.pictures && !ready;
  useEffect(() => {
    if (!viewer || !wanted) return;
    const controller = new AbortController();
    setError('');
    fetchPreviewBlob(`${path}/model${query}`, controller.signal)
      .then((blob) => viewer.loadAnnotations(blob))
      .then(() => !controller.signal.aborted && setLoaded(viewer))
      .catch((reason) => {
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : 'Something went wrong.');
      });
    return () => controller.abort();
  }, [viewer, wanted, path, query, attempt]);

  useEffect(() => {
    if (!viewer) return;
    if (!open) {
      // Not known yet, or this version has none. What a saved view asked for stays in the state.
      if (mode) viewer.showAnnotations(mode, [], asked?.view);
      else viewer.showAnnotations(undefined);
      return;
    }
    // Hidden ones that were asked for are shown if there are no others. A view shows all of its own:
    // a CAD system hides those of the views that are not open.
    const every = mode === 'all' || !!view || annotations.every(({ hidden }) => hidden);
    const pictures = annotations
      .filter(({ picture, hidden }) => picture && (every || !hidden))
      .map(({ picture }) => picture!);
    viewer.showAnnotations(mode, ready ? pictures : [], asked?.view);
    if ((ready || !data?.pictures) && fit.current) {
      const one = annotations.find(({ stable_id }) => stable_id === fit.current);
      fit.current = false;
      if (one) viewer.lookAtAnnotation(targetOf(one), coveredBy(panel.current));
      else viewer.fitAll(coveredBy(panel.current), !!view?.hidden_parts);
      fitted.current?.();
      fitted.current = undefined;
    }
  }, [viewer, open, mode, ready, annotations, asked, view, data]);

  const entry = open ? annotations.find(({ stable_id }) => stable_id === selected) : undefined;
  useEffect(() => {
    if (!viewer || !ready) return;
    viewer.selectAnnotation(entry && targetOf(entry));
  }, [viewer, ready, entry]);

  useEffect(
    () =>
      viewer?.on('annotationPicked', ({ picture }) =>
        // A second click goes on to the next annotation of the same picture.
        setSelected((current) => {
          const ids = annotations
            .filter((candidate) => candidate.picture === picture)
            .map(({ stable_id }) => stable_id);
          return ids[(ids.indexOf(current ?? '') + 1) % ids.length];
        })
      ),
    [viewer, annotations]
  );

  return {
    panel,
    available: all.length > 0,
    /** Whether it is known by now what this version has. */
    known: !!data,
    /** The same, or it cannot be known. */
    settled: !!data || !!missing,
    views,
    /** Name of the view of the CAD file, if all of its annotations are shown. */
    view: asked?.ids ? undefined : view?.name,
    /** These belong to such a view, which also shows those that are hidden elsewhere. */
    inView: !!view,
    /** Name of one that was saved with a picture, but is not in this version. */
    missingView: data && !view ? asked?.view : undefined,
    /** Those in the list: all, or those that were asked for. */
    annotations,
    total: all.length,
    open,
    all: mode === 'all',
    loading: wanted && !error,
    error,
    retry: () => setAttempt((value) => value + 1),
    selected: entry?.stable_id,
    /** Turns the model to the annotation. A second time, it is not marked any more. */
    select: (chosen: PmiAnnotation) => {
      const again = chosen.stable_id === selected;
      setSelected(again ? undefined : chosen.stable_id);
      if (!again && viewer && ready)
        viewer.lookAtAnnotation(targetOf(chosen), coveredBy(panel.current));
    },
    showHidden: (value: boolean) => setMode(value ? 'all' : 'shown'),
    /** No longer only those that were asked for. */
    showAll: () => {
      setAsked(undefined);
      fitLater(true);
    },
    /**
     * Shows these, or all. `look` also turns the model to a single one, `fit` only makes room.
     * With the name of a view of the CAD file, they are some of that view.
     * Answers with false if none of them is on the model, as far as that is known already.
     */
    ask: (ids: string[], camera?: 'look' | 'fit', cadView?: string) => {
      if (data && !(ids.length ? all.some(({ stable_id }) => ids.includes(stable_id)) : all.length))
        return false;
      const one = ids.length === 1 ? ids[0] : undefined;
      setAsked({ ids: ids.length ? new Set(ids) : undefined, view: cadView });
      setMode((current) => current ?? 'shown');
      setSelected(one);
      fitLater(camera === 'look' && one ? one : !!camera);
      return true;
    },
    /** Turns the model as in this view, and shows its annotations. `then` comes when that is done. */
    showView: (chosen: PmiView, then: () => void) => {
      viewer?.showAnnotationView(chosen);
      setAsked({ view: chosen.name });
      setMode('shown');
      setSelected(undefined);
      fitLater(true, then);
    },
    asked,
    /** What `asked` was before, after the view was put back to that time. */
    restoreAsked: setAsked,
    toggle: () => {
      setSelected(undefined);
      setAsked(undefined);
      fitLater(!mode);
      setMode(mode ? undefined : 'shown');
    },
    /** For a newly opened model. */
    reset: useCallback(() => {
      setMode(undefined);
      setSelected(undefined);
      setAsked(undefined);
      setLoaded(undefined);
      setError('');
      fitLater(false);
    }, []),
    /** For a saved view, which the viewer already shows. */
    adopt: (value: AnnotationMode | undefined, cadView?: string) => {
      setMode(value);
      setSelected(undefined);
      setAsked(value && cadView !== undefined ? { view: cadView } : undefined);
      fitLater(false);
    },
  };
}
export type ModelPmi = ReturnType<typeof useModelPmi>;

/** The share of the 3D view that the panel covers. On a small screen it is nearly everything. */
function coveredBy(panel: HTMLElement | null): number {
  const stage = panel?.closest('.model-stage')?.getBoundingClientRect();
  if (!panel || !stage?.width) return 0;
  const share = (panel.getBoundingClientRect().right - stage.left) / stage.width;
  return share > 0 && share < 0.6 ? share : 0;
}

const targetOf = (entry: PmiAnnotation) => ({
  id: entry.stable_id,
  picture: entry.picture,
  label: pmiLine(entry),
});

function Row({ entry, pmi }: { entry: PmiAnnotation; pmi: ModelPmi }) {
  const { kind, text, datums } = pmiText(entry);
  const current = pmi.selected === entry.stable_id;
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // It can have been clicked on in the model.
    if (current) button.current?.scrollIntoView?.({ block: 'nearest' });
  }, [current]);
  return (
    <li>
      <button
        ref={button}
        aria-pressed={current}
        title={[
          entry.type !== 'OTHER' && entry.name,
          entry.picture ? 'Show it on the model' : 'Show the faces that it applies to',
        ]
          .filter(Boolean)
          .join(': ')}
        onClick={() => pmi.select(entry)}
      >
        <span>
          {kind && <em>{kind} </em>}
          <b className={entry.basic ? 'pmi-basic' : undefined}>{text}</b>
          {datums.map((datum, i) => (
            <i key={i}>{datum}</i>
          ))}
        </span>
        {entry.hidden && !pmi.inView && (
          <small title="The CAD system hides it at first">hidden</small>
        )}
      </button>
    </li>
  );
}

export function ModelPmiPanel({
  pmi,
  cadViews,
  exploded,
}: {
  pmi: ModelPmi;
  cadViews: Pick<CadViews, 'list' | 'select' | 'showAll'>;
  exploded: boolean;
}) {
  const [filter, setFilter] = useState('');
  if (!pmi.open) return null;
  const wanted = filter.trim().toLowerCase();
  const found = pmi.annotations.filter(
    (entry) => !wanted || `${pmiLine(entry)} ${entry.name ?? ''}`.toLowerCase().includes(wanted)
  );
  const rows = found.slice(0, MOST_ROWS);
  const hidden = pmi.annotations.filter((entry) => entry.hidden).length;
  return (
    <section className="model-pmi" aria-label="Dimensions and tolerances" ref={pmi.panel}>
      <header>
        <strong>PMI</strong>
        <label className="model-filter">
          <Search />
          <input
            type="search"
            aria-label="Find a dimension, tolerance or note"
            placeholder={`Find in ${pmi.annotations.length.toLocaleString()}`}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
        </label>
        <button
          aria-label="Hide dimensions and tolerances"
          title="Hide dimensions and tolerances"
          onClick={pmi.toggle}
        >
          <X />
        </button>
      </header>
      {cadViews.list.length > 0 && (
        <label className="pmi-views">
          View
          <select
            value={pmi.view ?? ''}
            onChange={(event) => {
              const view = cadViews.list.find(({ name }) => name === event.target.value);
              if (view) cadViews.select(view);
              else cadViews.showAll();
            }}
          >
            <option value="">{pmi.asked?.ids ? 'As asked' : 'All'}</option>
            {cadViews.list.map(({ name, annotations }) => (
              <option key={name} value={name}>
                {name} ({annotations.length})
              </option>
            ))}
          </select>
        </label>
      )}
      {pmi.loading && <p role="status">Loading the pictures…</p>}
      {pmi.error && (
        <p role="alert" className="pmi-warning">
          The pictures could not be loaded. {pmi.error}{' '}
          <button onClick={pmi.retry}>Try again</button>
        </p>
      )}
      {exploded && <p>Not shown on the model while it is exploded.</p>}
      {pmi.annotations.length < pmi.total && (
        <p>
          {pmi.annotations.length.toLocaleString()} of {pmi.total.toLocaleString()},{' '}
          {pmi.view ? 'in this view' : 'as asked'}.{' '}
          <button onClick={cadViews.showAll}>Show all</button>
        </p>
      )}
      {hidden > 0 &&
        !pmi.inView &&
        (hidden < pmi.annotations.length || pmi.annotations.length === pmi.total) && (
          <label>
            <input
              type="checkbox"
              checked={pmi.all}
              onChange={(event) => pmi.showHidden(event.target.checked)}
            />
            Also show {hidden === 1 ? '1 that is' : `${hidden.toLocaleString()} that are`} hidden in
            the CAD system
          </label>
        )}
      <div>
        {PMI_GROUPS.map(([type, label]) => {
          const entries = rows.filter((entry) => entry.type === type);
          return (
            entries.length > 0 && (
              <section key={type}>
                <h4>
                  {label} <small>{entries.length}</small>
                </h4>
                <ul aria-label={label}>
                  {entries.map((entry) => (
                    <Row key={entry.stable_id} entry={entry} pmi={pmi} />
                  ))}
                </ul>
              </section>
            )
          );
        })}
        {!found.length && <p role="status">Nothing found.</p>}
        {found.length > MOST_ROWS && (
          <p>{(found.length - MOST_ROWS).toLocaleString()} more. Search to find them.</p>
        )}
      </div>
    </section>
  );
}
