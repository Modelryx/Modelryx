import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { PanelResize, usePanelWidth } from '../components/PanelResize';
import { missingShapeReason, ModelStructure } from './ModelStructure';
import {
  ComponentPanel,
  PreviewDock,
  engineeringDetails,
  type AssemblyLinks,
} from './PreviewPanels';
import { ViewCube } from './ViewCube';
import { ClashPanel } from './ClashPanel';
import { useClashAnswer } from './useClashAnswer';
import { useClashes } from './useClashes';
import { useClashMarks } from './useClashMarks';
import { useResource } from '../components/ResourceState';
import { ModelColorsPanel, useModelColors } from './ModelColors';
import { kindOfName, type PartName } from '../clash/clashParts';
import { ModelNotesPanel, ModelPins } from './ModelNotes';
import { ModelPmiPanel, useModelPmi } from './ModelPmi';
import { ModelViewsPanel } from './ModelViews';
import { useModelNotes } from './useModelNotes';
import type { ColorBy, PreviewPartData } from './partColors';
import { useModelViews, type PreviewVersions } from './useModelViews';
import { ModelViewTools, useViewTools } from './ModelViewTools';
import { ModelToolbar, modes, projections, upAxes, views } from './ModelToolbar';
import { readUpAxis, saveUpAxis } from '../viewer/upAxisPreference';
import { fetchPreviewBlob } from '../api';
import { useAssistantSteps } from './useAssistantSteps';
import { useCadViews } from './useCadViews';
import { Button } from '../components/Button';
import { FullScreenButton } from '../components/FullScreenButton';
import { Link } from 'react-router-dom';
import type {
  ModelryxBom,
  ModelryxBomItem,
  ModelryxViewer,
  ModelViewState,
  Projection,
  RenderMode,
  UpAxis,
} from '../viewer';

type ViewerMenu = {
  kind: 'canvas' | 'tree';
  x: number;
  y: number;
  ids: string[];
  trigger: HTMLElement | null;
};
type LoadProgress = { step: string; percent?: number; size?: string };
const megabytes = (bytes: number) => `${(bytes / 1_048_576).toFixed(1)} MB`;

export function ModelPreview({
  revisionId,
  revisionCode,
  cadSystem,
  filename,
  modelName,
  modelUrl,
  snapshotId,
  versions,
  onBomChange,
  onSelectionChange,
  assembly,
  itemNumber,
  revisionPath,
}: {
  revisionId: string;
  revisionCode: string;
  cadSystem?: string | null;
  filename: string;
  modelName: string;
  modelUrl: string;
  snapshotId?: string;
  /** Needed to save and open 3D views. */
  versions?: PreviewVersions;
  onBomChange?: (bom: ModelryxBom | undefined) => void;
  onSelectionChange?: (occurrenceIds: string[]) => void;
  assembly?: AssemblyLinks;
  itemNumber: string;
  revisionPath: string;
}) {
  const canvasRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<ModelryxViewer | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const submenuRef = useRef<HTMLDivElement>(null);
  const propertiesDialogRef = useRef<HTMLDialogElement>(null);
  const propertiesReturnFocusRef = useRef<HTMLElement | null>(null);
  const selectedRef = useRef<string[]>([]);
  const callbacks = useRef({ onBomChange, onSelectionChange });
  callbacks.current = { onBomChange, onSelectionChange };
  const [bom, setBom] = useState<ModelryxBom>();

  const [selected, setSelected] = useState<string[]>([]);
  const [visibilityVersion, setVisibilityVersion] = useState(0);
  const [menu, setMenu] = useState<ViewerMenu | null>(null);
  const [submenu, setSubmenu] = useState<
    'selection' | 'model' | 'view' | 'display' | 'measure' | null
  >(null);
  const [transparency, setTransparency] = useState(0);
  const [mode, setMode] = useState<RenderMode>('shaded');
  const changeMode = (value: RenderMode) => {
    viewerRef.current?.setRenderMode(value);
    setMode(value);
  };
  const [projection, setProjection] = useState<Projection>('perspective');
  const changeProjection = (value: Projection) => {
    viewerRef.current?.setProjection(value);
    setProjection(value);
  };
  const [upAxis, setUpAxis] = useState<UpAxis>(() => readUpAxis(cadSystem));
  const changeUpAxis = (value: UpAxis) => {
    viewerRef.current?.setUpAxis(value);
    setUpAxis(value);
    saveUpAxis(cadSystem, value);
  };
  const tools = useViewTools(() => viewerRef.current);
  const resetTools = useRef(tools.reset);
  const left = usePanelWidth('front-model-left', 242, 200, 380);
  const right = usePanelWidth('front-model-right', 252, 220, 420);
  const layout = useRef<HTMLDivElement>(null);
  const [compact, setCompact] = useState(false);
  const [drawer, setDrawer] = useState<'structure' | 'details'>();
  const [showTree, setShowTree] = useState(true);
  const [showDetails, setShowDetails] = useState(true);
  const treeVisible = compact ? drawer === 'structure' : showTree;
  const detailsVisible = compact ? drawer === 'details' : showDetails;
  const toggleTree = () =>
    compact ? setDrawer(treeVisible ? undefined : 'structure') : setShowTree(!showTree);
  const toggleDetails = () =>
    compact ? setDrawer(detailsVisible ? undefined : 'details') : setShowDetails(!showDetails);
  useEffect(() => {
    const element = layout.current;
    if (!element || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => setCompact(entry.contentRect.width < 840));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const [measurement, setMeasurement] = useState('');
  const [measuring, setMeasuring] = useState(false);
  const [propertiesItem, setPropertiesItem] = useState<ModelryxBomItem>();
  const [loading, setLoading] = useState(true);
  const [progress, setProgress] = useState<LoadProgress>({ step: 'Loading' });
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const refreshVisibility = () => setVisibilityVersion((value) => value + 1);
  const ready = !loading && !error;
  const viewer = ready ? viewerRef.current : null;
  const colors = useModelColors({ viewer, revisionId, snapshotId });
  const resetColors = colors.reset;
  const pmi = useModelPmi({ viewer, revisionId, snapshotId });
  const resetPmi = pmi.reset;
  const adopt = (state: ModelViewState) => {
    setMode(state.display.mode);
    setTransparency(state.display.transparency);
    setProjection(state.camera.projection);
    // Only for this picture; the user's own choice for this CAD system stays.
    setUpAxis(state.camera.up);
    tools.adopt(state);
    colors.adopt(state.colorBy as ColorBy | undefined);
    pmi.adopt(state.pmi, state.cadView);
    setMeasurement('');
    refreshVisibility();
  };
  const pictures = {
    viewer,
    revisionId,
    versions,
    compact,
    missingCadView: pmi.missingView,
    adopt,
  };
  const savedViews = useModelViews(pictures);
  const notes = useModelNotes(pictures);
  const cadViews = useCadViews({
    viewer,
    versions,
    pmi,
    compact: compact ? () => savedViews.setListOpen(false) : undefined,
    adopt: (state) => {
      setUpAxis(state.camera.up);
      tools.adopt(state);
      refreshVisibility();
    },
  });
  const clashes = useClashes({ viewer, adopt });
  const clashMarks = useClashMarks(revisionId, clashes.open);
  // Unlike the links around the model, it also knows the parts of subassemblies.
  const partData = useResource<PreviewPartData>(
    clashes.open
      ? `/revisions/${encodeURIComponent(revisionId)}/preview/part-data${snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`
      : null
  ).data;
  const { listOpen, setListOpen } = savedViews;
  const notesOpen = notes.listOpen || !!notes.open || !!notes.draft;
  const closeNotes = () => {
    notes.setListOpen(false);
    if (notes.open) notes.close();
  };
  const placing = !!notes.draft && !notes.draft.target;
  useAssistantSteps({
    // An answer can ask for a view of the CAD file, so these have to be known.
    viewer: pmi.settled ? viewer : null,
    revisionId,
    snapshotId,
    shownVersion: versions?.shown,
    busy: measuring || !!notes.draft,
    adopt,
    adoptCut: tools.adopt,
    color: colors.adopt,
    refresh: refreshVisibility,
    clashes,
    pmi,
    cadViews,
  });
  const { stopWriting } = notes;
  useEffect(() => {
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || menu || propertiesItem) return;
      if (measurement) {
        event.preventDefault();
        viewerRef.current?.cancelMeasurement();
        setMeasurement('');
      } else if (placing) {
        event.preventDefault();
        stopWriting();
      } else if (listOpen && !document.querySelector('dialog[open]')) {
        event.preventDefault();
        setListOpen(false);
      } else if (compact && drawer) {
        event.preventDefault();
        setDrawer(undefined);
      }
    };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [
    compact,
    drawer,
    listOpen,
    measurement,
    menu,
    placing,
    propertiesItem,
    setListOpen,
    stopWriting,
  ]);
  useEffect(() => {
    const controller = new AbortController();
    let viewer: ModelryxViewer | undefined;
    const container = canvasRef.current;
    setBom(undefined);
    setSelected([]);
    selectedRef.current = [];
    setError('');
    setLoading(true);
    setProgress({ step: 'Loading' });
    setTransparency(0);
    setMode('shaded');
    setProjection('perspective');
    resetTools.current();
    resetColors();
    resetPmi();
    const initialUpAxis = readUpAxis(cadSystem);
    setUpAxis(initialUpAxis);
    setMeasurement('');
    setMeasuring(false);
    setMenu(null);
    setPropertiesItem(undefined);
    callbacks.current.onBomChange?.(undefined);
    callbacks.current.onSelectionChange?.([]);
    const context = (event: Event) => {
      const position = (event as CustomEvent<{ x: number; y: number }>).detail;
      if (viewerRef.current && position)
        setMenu({ kind: 'canvas', ...position, ids: [...selectedRef.current], trigger: container });
    };
    container?.addEventListener('modelryx-contextmenu', context);
    const run = async () => {
      try {
        const { ModelryxViewer } = await import('../viewer');
        if (controller.signal.aborted || !container) return;
        viewer = new ModelryxViewer(container, { renderMode: 'shaded', upAxis: initialUpAxis });
        viewerRef.current = viewer;
        const app = container.closest('[data-theme]');
        if (app) {
          const syncTheme = () =>
            viewer?.setDisplayProfile(app.getAttribute('data-theme') === 'dark' ? 'studio' : 'cad');
          if (app.getAttribute('data-theme') === 'dark') syncTheme();
          const observer = new MutationObserver(syncTheme);
          observer.observe(app, { attributes: true, attributeFilter: ['data-theme'] });
          controller.signal.addEventListener('abort', () => observer.disconnect(), { once: true });
        }
        viewer.on('measurementChanged', (event) => {
          setMeasuring(['started', 'point-picked', 'not-found'].includes(event.state));
          if (event.state === 'started' || event.state === 'point-picked') {
            const count =
              event.measurementType === 'angle' ? 3 : event.measurementType === 'point' ? 1 : 2;
            setMeasurement(
              event.measurementType === 'edge'
                ? 'Select an edge'
                : event.measurementType === 'diameter'
                  ? 'Select a hole, shaft or rounded edge'
                  : 'Pick point ' + ((event.pointCount ?? 0) + 1) + ' of ' + count
            );
          } else if (event.state === 'not-found')
            setMeasurement(
              event.measurementType === 'diameter'
                ? 'No round edge found here. Try another place'
                : 'No edge found here. Try another place'
            );
          else if (event.state === 'completed')
            setMeasurement(
              event.formattedValue || event.formattedDistance || 'Measurement complete.'
            );
          else if (event.state === 'cancelled' || event.state === 'cleared') setMeasurement('');
        });
        viewer.on('bomLoaded', () => {
          const tree = viewer?.getBom();
          setBom(tree);
          callbacks.current.onBomChange?.(tree);
        });
        viewer.on('bomCleared', () => {
          setBom(undefined);

          callbacks.current.onBomChange?.(undefined);
        });
        viewer.on('selectionChanged', (event) => {
          selectedRef.current = event.occurrenceIds;
          setSelected(event.occurrenceIds);
          callbacks.current.onSelectionChange?.(event.occurrenceIds);
        });
        let lastError: unknown;
        let loaded = false;
        let packaged = false;
        for (const candidate of snapshotId
          ? [modelUrl]
          : [`/revisions/${encodeURIComponent(revisionId)}/preview`, modelUrl]) {
          try {
            let shown = '';
            const blob = await fetchPreviewBlob(candidate, controller.signal, (loaded, total) => {
              const percent = total && Math.floor((loaded / total) * 100);
              const size = total
                ? `${megabytes(loaded)} of ${megabytes(total)}`
                : megabytes(loaded);
              // Data arrives in many small pieces; redraw only when the text changes.
              if (shown === `${percent} ${size}` || controller.signal.aborted) return;
              shown = `${percent} ${size}`;
              setProgress({ step: 'Downloading', percent, size });
            });
            if (controller.signal.aborted) return;
            setProgress({ step: 'Preparing' });
            await viewer.load(
              new File(
                [blob],
                candidate.endsWith('/preview') ? `revision-${revisionCode}.pfg` : filename,
                { type: blob.type }
              ),
              { signal: controller.signal }
            );
            loaded = true;
            packaged = candidate.endsWith('/preview');
            lastError = undefined;
            break;
          } catch (reason) {
            if (controller.signal.aborted) return;
            lastError = reason;
          }
        }
        if (!loaded) throw lastError ?? new Error('Unable to load the model.');
        if (viewer.canShowEdgesQuickly()) {
          viewer.setRenderMode('shaded-edges');
          setMode('shaded-edges');
        }
        // A standalone GLB, as for an older version, cannot read its matching structure from a
        // browser File. Its own hierarchy has no names.
        if (!packaged || !viewer.getBom()) {
          try {
            const metadata = await fetchPreviewBlob(
              `/revisions/${encodeURIComponent(revisionId)}/preview/metadata${snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`,
              controller.signal
            );
            await viewer.loadBom(metadata);
          } catch {
            /* Navigation data is optional; the model remains available. */
          }
        }
      } catch (reason) {
        if (!controller.signal.aborted)
          setError(reason instanceof Error ? reason.message : 'Unable to load preview');
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void run();
    return () => {
      controller.abort();
      container?.removeEventListener('modelryx-contextmenu', context);
      viewer?.dispose();
      if (viewerRef.current === viewer) viewerRef.current = null;
    };
  }, [
    revisionId,
    revisionCode,
    cadSystem,
    filename,
    modelUrl,
    snapshotId,
    attempt,
    resetColors,
    resetPmi,
  ]);
  useEffect(() => {
    const dialog = propertiesDialogRef.current;
    if (propertiesItem && !dialog?.open) dialog?.showModal();
    else if (!propertiesItem && dialog?.open) dialog.close();
  }, [propertiesItem]);
  useEffect(() => {
    if (!menu) return;
    const panel = menuRef.current;
    setSubmenu(null);
    if (panel) {
      panel.style.left = `${Math.max(8, Math.min(menu.x, innerWidth - panel.offsetWidth - 8))}px`;
      panel.style.top = `${Math.max(8, Math.min(menu.y, innerHeight - panel.offsetHeight - 8))}px`;
      panel.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus();
    }
    const outside = (event: PointerEvent) => {
      if (!panel?.contains(event.target as Node)) setMenu(null);
    };
    const key = (event: globalThis.KeyboardEvent) => {
      const target = event.target as HTMLElement;
      if (target instanceof HTMLInputElement && event.key !== 'Escape') return;
      const child = submenuRef.current;
      const inChild = !!child?.contains(target);
      if (event.key === 'Escape') {
        event.preventDefault();
        if (inChild) {
          if (child?.previousElementSibling instanceof HTMLElement) {
            child.previousElementSibling.focus();
          }
          setSubmenu(null);
        } else {
          setMenu(null);
          menu.trigger?.focus();
        }
      } else if (event.key === 'ArrowLeft' && inChild) {
        event.preventDefault();
        if (child?.previousElementSibling instanceof HTMLElement) {
          child.previousElementSibling.focus();
        }
        setSubmenu(null);
      } else if (event.key === 'ArrowRight' && !inChild && target.dataset.submenu) {
        event.preventDefault();
        target.click();
        window.requestAnimationFrame(() =>
          submenuRef.current?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus()
        );
      } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        const buttons = Array.from(
          inChild
            ? (child?.querySelectorAll<HTMLButtonElement>(':scope > button:not(:disabled)') ?? [])
            : (panel?.querySelectorAll<HTMLButtonElement>(
                ':scope > button:not(:disabled), :scope > .preview-menu-group > button:not(:disabled)'
              ) ?? [])
        );
        if (!buttons.length) return;
        event.preventDefault();
        const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
        buttons[
          (index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length
        ]?.focus();
      }
    };
    const close = () => setMenu(null);
    const scroll = (event: Event) => {
      if (!panel?.contains(event.target as Node)) close();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', key);
    window.addEventListener('resize', close);
    window.addEventListener('scroll', scroll, true);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', key);
      window.removeEventListener('resize', close);
      window.removeEventListener('scroll', scroll, true);
    };
  }, [menu]);
  useEffect(() => {
    const child = submenuRef.current;
    const parent = child?.previousElementSibling;
    if (!child || !(parent instanceof HTMLElement)) return;
    const bounds = parent.getBoundingClientRect();
    const right = bounds.right + child.offsetWidth <= window.innerWidth - 8;
    const x = right ? bounds.right : bounds.left - child.offsetWidth;
    child.style.left = `${Math.max(8, Math.min(x, window.innerWidth - child.offsetWidth - 8))}px`;
    child.style.top = `${Math.max(8, Math.min(bounds.top, window.innerHeight - child.offsetHeight - 8))}px`;
  }, [submenu]);
  const nodes = useMemo(() => new Map(bom?.items.map((item) => [item.occurrenceId, item])), [bom]);
  const links = useMemo(
    () =>
      new Map(
        assembly?.records.flatMap((record) =>
          record.previewId && !record.ambiguous ? [[record.previewId, record] as const] : []
        )
      ),
    [assembly?.records]
  );
  const itemOf = useMemo(() => {
    const parts = new Map(partData?.parts.map((part) => [part.revision_id, part]));
    return new Map(
      partData?.links.map(({ preview_id, revision_id }) => [preview_id, parts.get(revision_id)])
    );
  }, [partData]);
  const clashName = useCallback(
    (component: string): PartName => {
      const name = nodes.get(component)?.name || component;
      const item = itemOf.get(component);
      return item
        ? {
            kind: item.item_id,
            item: item.item_id,
            kindName: item.item_name,
            name: `${item.item_name} · ${name}`,
          }
        : { kind: kindOfName(name), kindName: kindOfName(name), name };
    },
    [nodes, itemOf]
  );
  useClashAnswer(clashes, clashMarks, clashName);
  const openForItem = (item: ModelryxBomItem, x: number, y: number, trigger: HTMLElement) => {
    const ids = selectedRef.current.includes(item.occurrenceId)
      ? selectedRef.current
      : [item.occurrenceId];
    if (!selectedRef.current.includes(item.occurrenceId))
      viewerRef.current?.selectOccurrence(item.occurrenceId);
    setMenu({ kind: 'tree', x, y, ids: [...ids], trigger });
  };
  const validSelection =
    !!menu?.ids.length &&
    menu.ids.every((id) => viewerRef.current?.isOccurrenceVisible(id) !== undefined);
  const perform = (action: () => void) => {
    action();
    refreshVisibility();
    const trigger = menu?.trigger;
    setMenu(null);
    trigger?.focus();
  };
  const openCanvasMenu = (trigger: HTMLElement) => {
    if (!viewerRef.current || loading || error) return;
    const rect = trigger.getBoundingClientRect();
    setMenu({
      kind: 'canvas',
      x: rect.left,
      y: rect.bottom,
      ids: [...selectedRef.current],
      trigger,
    });
  };
  const record = propertiesItem && links.get(propertiesItem.occurrenceId);
  const selectedEngineeringDetails = record && engineeringDetails(record.node);
  return (
    <>
      <div className="viewer-workspace">
        <ModelToolbar
          viewer={viewer}
          selected={selected}
          refresh={refreshVisibility}
          mode={mode}
          changeMode={changeMode}
          projection={projection}
          changeProjection={changeProjection}
          upAxis={upAxis}
          changeUpAxis={changeUpAxis}
          tools={tools}
          colors={colors}
          clashes={clashes}
          pmi={pmi.available ? pmi : undefined}
          writing={!!notes.draft}
          savedViews={
            savedViews.available
              ? {
                  open: listOpen,
                  toggle: () => {
                    setListOpen(!listOpen);
                    // Both lists take the same place.
                    if (!listOpen) notes.setListOpen(false);
                  },
                }
              : undefined
          }
          notes={
            notes.available
              ? {
                  open: notesOpen,
                  count: notes.openCount,
                  toggle: () => {
                    if (notesOpen) return closeNotes();
                    setListOpen(false);
                    notes.setListOpen(true);
                  },
                }
              : undefined
          }
          structure={treeVisible}
          details={detailsVisible}
          toggleStructure={toggleTree}
          toggleDetails={toggleDetails}
        />
        <div
          className="model-layout"
          ref={layout}
          data-compact={compact}
          data-visibility-version={visibilityVersion}
        >
          {treeVisible && (
            <>
              <div className="structure-slot" style={{ width: left.width }}>
                <ModelStructure
                  nodes={nodes}
                  links={links}
                  viewer={viewer}
                  selected={selected}
                  modelName={modelName || filename}
                  close={toggleTree}
                  openMenu={openForItem}
                  refresh={refreshVisibility}
                />
              </div>
              {!compact && <PanelResize panel={left} side="left" label="Resize model structure" />}
            </>
          )}
          <div className="model-stage">
            <div
              className="model-preview"
              ref={canvasRef}
              tabIndex={0}
              aria-label="3D model preview"
              onKeyDown={(event) => {
                if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
                  event.preventDefault();
                  openCanvasMenu(event.currentTarget);
                }
              }}
            />
            {viewer && <ModelPins notes={notes} />}
            <div className="stage-panels">
              <ModelViewTools viewer={viewer} tools={tools} />
              <ModelColorsPanel
                colors={colors}
                viewer={viewer}
                selected={selected}
                refresh={refreshVisibility}
              />
              <ModelPmiPanel pmi={pmi} cadViews={cadViews} exploded={!!tools.explosion} />
              <ClashPanel
                clashes={clashes}
                marks={clashMarks}
                nameOf={clashName}
                selected={selected}
                notes={notes}
              />
              {viewer && <ModelViewsPanel views={savedViews} cadViews={cadViews} />}
              {viewer && <ModelNotesPanel notes={notes} revisionPath={revisionPath} />}
            </div>
            <ViewCube viewer={viewer} upAxis={upAxis} />
            {loading && (
              <div className="model-message">
                <span role="status">{progress.step} model…</span>
                {progress.size && (
                  <>
                    <progress aria-label="Download progress" max={100} value={progress.percent} />
                    <small>
                      {progress.percent !== undefined && `${progress.percent}% · `}
                      {progress.size}
                    </small>
                  </>
                )}
              </div>
            )}
            {error && (
              <div role="alert" className="model-message">
                {error}
                <Button variant="secondary" onClick={() => setAttempt((value) => value + 1)}>
                  Retry
                </Button>
              </div>
            )}
            <FullScreenButton className="model-full-screen" />
            {ready && (
              <div className="model-status" role="status">
                {placing ? (
                  <>
                    Click the place for the note
                    <button onClick={stopWriting}>Cancel</button>
                  </>
                ) : measurement ? (
                  <>
                    {measurement}
                    <button onClick={() => viewer?.clearMeasurements()}>Clear</button>
                  </>
                ) : selected.length ? (
                  <>
                    {selected.length === 1
                      ? nodes.get(selected[0])?.name || '1 selected'
                      : selected.length + ' selected'}
                    <button onClick={() => viewer?.selectOccurrences([])}>Clear</button>
                  </>
                ) : (
                  'Drag to orbit · Scroll to zoom'
                )}
              </div>
            )}
          </div>
          {detailsVisible && (
            <>
              {!compact && (
                <PanelResize panel={right} side="right" label="Resize component details" />
              )}
              <div className="details-slot" style={{ width: right.width }}>
                <ComponentPanel
                  selected={selected}
                  nodes={nodes}
                  links={links}
                  path={revisionPath}
                  snapshotId={snapshotId}
                  number={itemNumber}
                  name={modelName}
                  revision={revisionCode}
                  close={toggleDetails}
                  clear={() => viewer?.selectOccurrences([])}
                  openProperties={(node, trigger) => {
                    propertiesReturnFocusRef.current = trigger;
                    setPropertiesItem(node);
                  }}
                />
              </div>
            </>
          )}
        </div>
        <PreviewDock
          revisionId={revisionId}
          assembly={assembly}
          nodes={nodes}
          selected={selected}
          select={(ids) => {
            setDrawer(undefined);
            viewer?.selectOccurrences(ids);
          }}
          path={revisionPath}
          snapshotId={snapshotId}
          ready={ready}
        />
      </div>
      {menu && (
        <div
          ref={menuRef}
          className="preview-context-menu"
          role="menu"
          aria-describedby="preview-menu-note"
          aria-label={menu.kind === 'canvas' ? '3D display actions' : 'Model navigation actions'}
        >
          {menu.kind === 'canvas' ? (
            <>
              <div className="preview-menu-group">
                <button
                  type="button"
                  role="menuitem"
                  data-submenu="view"
                  aria-haspopup="menu"
                  aria-expanded={submenu === 'view'}
                  onMouseEnter={() => setSubmenu('view')}
                  onClick={() => setSubmenu('view')}
                >
                  View<span aria-hidden="true">▸</span>
                </button>
                {submenu === 'view' && (
                  <div
                    ref={submenuRef}
                    className="preview-context-submenu"
                    role="menu"
                    aria-label="View actions"
                  >
                    {views.map(([view, name]) => (
                      <button
                        type="button"
                        role="menuitem"
                        key={view}
                        onClick={() => perform(() => viewerRef.current?.setView(view))}
                      >
                        {name}
                      </button>
                    ))}
                    <span className="preview-menu-label preview-menu-divider">Camera</span>
                    {projections.map(([value, name]) => (
                      <button
                        type="button"
                        role="menuitemradio"
                        aria-checked={projection === value}
                        key={value}
                        onClick={() => perform(() => changeProjection(value))}
                      >
                        {name}
                        {projection === value && <span aria-hidden="true">&nbsp;✓</span>}
                      </button>
                    ))}
                    {upAxes(upAxis).map(([value, name]) => (
                      <button
                        type="button"
                        role="menuitemradio"
                        aria-checked={upAxis === value}
                        key={value}
                        onClick={() => perform(() => changeUpAxis(value))}
                      >
                        {name}
                        {upAxis === value && <span aria-hidden="true">&nbsp;✓</span>}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <span className="preview-menu-label">Display</span>
              {modes.map(([value, label]) => (
                <button
                  key={value}
                  role="menuitem"
                  type="button"
                  onMouseEnter={() => setSubmenu(null)}
                  onClick={() => perform(() => changeMode(value))}
                >
                  {label}
                </button>
              ))}
              <label className="preview-transparency" onMouseEnter={() => setSubmenu(null)}>
                Transparency{' '}
                <span>
                  <input
                    type="range"
                    min="0"
                    max="100"
                    value={transparency}
                    onChange={(event) => {
                      const value = Number(event.target.value);
                      setTransparency(value);
                      viewerRef.current?.setTransparency(value);
                    }}
                  />
                  <output>{transparency}%</output>
                </span>
              </label>
              <div className="preview-menu-group">
                <button
                  type="button"
                  role="menuitem"
                  data-submenu="measure"
                  aria-haspopup="menu"
                  aria-expanded={submenu === 'measure'}
                  onMouseEnter={() => setSubmenu('measure')}
                  onClick={() => setSubmenu('measure')}
                >
                  Measure<span aria-hidden="true">▸</span>
                </button>
                {submenu === 'measure' && (
                  <div
                    ref={submenuRef}
                    className="preview-context-submenu"
                    role="menu"
                    aria-label="Measurement actions"
                  >
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => perform(() => viewerRef.current?.startDistanceMeasurement())}
                    >
                      Distance
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => perform(() => viewerRef.current?.startEdgeMeasurement())}
                    >
                      Edge length
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => perform(() => viewerRef.current?.startDiameterMeasurement())}
                    >
                      Diameter or radius
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => perform(() => viewerRef.current?.startAngleMeasurement())}
                    >
                      Angle
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => perform(() => viewerRef.current?.startPointMeasurement())}
                    >
                      Point coordinates
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => perform(() => viewerRef.current?.clearMeasurements())}
                    >
                      Clear measurements
                    </button>
                  </div>
                )}
              </div>
              <span className="preview-menu-label preview-menu-divider">Model</span>
              <button
                type="button"
                role="menuitem"
                onClick={() => perform(() => viewerRef.current?.fitAll())}
              >
                Fit model
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => perform(() => viewerRef.current?.fitVisible())}
              >
                Fit visible
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!validSelection}
                onClick={() => perform(() => viewerRef.current?.fitSelection())}
              >
                Fit selection
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => perform(() => viewerRef.current?.showAll())}
              >
                Show all
              </button>
              <button
                type="button"
                role="menuitemcheckbox"
                aria-checked={!!tools.section}
                onClick={() => perform(tools.toggleSection)}
              >
                Section view{tools.section && <span aria-hidden="true">&nbsp;✓</span>}
              </button>
              <button
                type="button"
                role="menuitemcheckbox"
                aria-checked={tools.explosion !== undefined}
                disabled={!viewer?.canExplode()}
                onClick={() => perform(tools.toggleExplosion)}
              >
                Exploded view
                {tools.explosion !== undefined && <span aria-hidden="true">&nbsp;✓</span>}
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                role="menuitem"
                disabled={menu.ids.length !== 1 || !viewerRef.current?.getBomItem(menu.ids[0])}
                onClick={() => {
                  propertiesReturnFocusRef.current = menu.trigger;
                  setPropertiesItem(viewerRef.current?.getBomItem(menu.ids[0]));
                  setMenu(null);
                }}
              >
                Properties
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!validSelection}
                onClick={() => perform(() => viewerRef.current?.hideOccurrences(menu.ids))}
              >
                Hide
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!validSelection}
                onClick={() => perform(() => viewerRef.current?.showOccurrences(menu.ids))}
              >
                Show
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!validSelection}
                onClick={() => perform(() => viewerRef.current?.isolateOccurrences(menu.ids))}
              >
                Show only selections
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!validSelection}
                onClick={() => perform(() => viewerRef.current?.fitSelection())}
              >
                Fit selection
              </button>
              {!validSelection && !!menu.ids.length && (
                <p id="preview-menu-note" className="preview-menu-note">
                  {menu.ids.length === 1
                    ? missingShapeReason(viewerRef.current?.getBomItem(menu.ids[0]))
                    : 'The selection includes items without a 3D shape'}
                </p>
              )}
            </>
          )}
        </div>
      )}
      <dialog
        ref={propertiesDialogRef}
        className="preview-properties-dialog"
        aria-labelledby="preview-properties-title"
        onClose={() => {
          setPropertiesItem(undefined);
          propertiesReturnFocusRef.current?.focus();
          propertiesReturnFocusRef.current = null;
        }}
        onClick={(event) => {
          if (event.target === event.currentTarget) event.currentTarget.close();
        }}
      >
        {propertiesItem && (
          <>
            <div className="preview-properties-heading">
              <h3 id="preview-properties-title">{propertiesItem.name}</h3>
              <button
                type="button"
                onClick={() => propertiesDialogRef.current?.close()}
                aria-label="Close properties"
              >
                ×
              </button>
            </div>
            {selectedEngineeringDetails && (
              <>
                <h4>Engineering occurrence</h4>
                <dl>
                  <div>
                    <dt>Item</dt>
                    <dd>
                      <Link to={selectedEngineeringDetails.revisionPath}>
                        {selectedEngineeringDetails.itemNumber}
                      </Link>{' '}
                      · {selectedEngineeringDetails.itemName}
                    </dd>
                  </div>
                  <div>
                    <dt>Referenced revision</dt>
                    <dd>{selectedEngineeringDetails.revisionCode}</dd>
                  </div>
                  <div>
                    <dt>Reference designator</dt>
                    <dd>{selectedEngineeringDetails.referenceDesignator || '—'}</dd>
                  </div>
                  <div>
                    <dt>Quantity</dt>
                    <dd>{selectedEngineeringDetails.quantity}</dd>
                  </div>
                  <div>
                    <dt>Suppression</dt>
                    <dd>
                      {selectedEngineeringDetails.isSuppressed ? 'Suppressed' : 'Not suppressed'}
                    </dd>
                  </div>
                  <div>
                    <dt>Recorded visibility</dt>
                    <dd>{selectedEngineeringDetails.isVisible ? 'Visible' : 'Hidden'}</dd>
                  </div>
                  <div>
                    <dt>Occurrence key</dt>
                    <dd>{selectedEngineeringDetails.occurrenceKey}</dd>
                  </div>
                  <div>
                    <dt>Source reference</dt>
                    <dd>{selectedEngineeringDetails.sourceReference || '—'}</dd>
                  </div>
                </dl>
              </>
            )}
            <h4>Preview node</h4>
            <dl>
              <div>
                <dt>Type</dt>
                <dd>{propertiesItem.nodeType ?? '—'}</dd>
              </div>
              <div>
                <dt>Revision</dt>
                <dd>{propertiesItem.revision ?? '—'}</dd>
              </div>
              {propertiesItem.cadType && (
                <div>
                  <dt>CAD type</dt>
                  <dd>{propertiesItem.cadType}</dd>
                </div>
              )}
              {propertiesItem.material && (
                <div>
                  <dt>Material</dt>
                  <dd>{propertiesItem.material}</dd>
                </div>
              )}
              {propertiesItem.finish && (
                <div>
                  <dt>Finish</dt>
                  <dd>{propertiesItem.finish}</dd>
                </div>
              )}
              {Object.entries(propertiesItem.properties ?? {}).map(([key, value]) => (
                <div key={key}>
                  <dt>{key}</dt>
                  <dd>
                    {typeof value === 'object' ? JSON.stringify(value) : String(value ?? '—')}
                  </dd>
                </div>
              ))}
            </dl>
          </>
        )}
      </dialog>
    </>
  );
}
