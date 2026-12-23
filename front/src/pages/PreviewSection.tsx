import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Box, FileImage } from 'lucide-react';
import { FullScreenButton, FullScreenContext } from '../components/FullScreenButton';
import { api, fetchPreviewBlob, type AssistantViewerCommand, type Item } from '../api';
import { Button } from '../components/Button';
import { ResourceState, useResource } from '../components/ResourceState';
import { DrawingViewer } from '../drawing/DrawingViewer';
import { ModelPreview } from './ModelPreview';
import type { PreviewVersions } from './useModelViews';
import { revisionLink, type Bom } from './RevisionViews';
import './Preview.css';

type Representation = {
  id: string;
  kind: '2D' | '3D';
  filename: string;
  media_type: string;
  preview_url: string | null;
  display_name?: string;
  source_artifact_id?: string | null;
  state?: 'READY' | 'FAILED';
  error?: string | null;
  warnings?: string[];
  retry_url?: string | null;
};
function RepresentationViewer({ representation }: { representation: Representation }) {
  const [file, setFile] = useState<Blob>();
  const [url, setUrl] = useState<string>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;
    setUrl(undefined);
    setError('');
    setLoading(true);
    const run = async () => {
      try {
        if (!representation.preview_url) throw new Error('Preview is unavailable.');
        const blob = await fetchPreviewBlob(representation.preview_url, controller.signal);
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setFile(blob);
        setUrl(objectUrl);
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
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [representation.id, representation.preview_url, attempt]);
  return (
    <>
      {loading && <p role="status">Loading preview…</p>}
      {error && (
        <div className="section-error" role="alert">
          {error}
          <Button variant="secondary" onClick={() => setAttempt((value) => value + 1)}>
            Retry
          </Button>
        </div>
      )}
      {url && file && representation.media_type === 'application/pdf' ? (
        <DrawingViewer file={file} url={url} filename={representation.filename} />
      ) : url && representation.media_type === 'image/png' ? (
        <img
          onError={() => {
            setUrl(undefined);
            setError('The preview image could not be displayed.');
          }}
          className="image-preview"
          alt={`Preview of ${representation.filename}`}
          src={url}
        />
      ) : url ? (
        <p className="empty-panel">This representation format cannot be displayed here.</p>
      ) : null}
    </>
  );
}
function AssemblyModelPreview({
  item,
  revisionId,
  revisionCode,
  cadSystem,
  representation,
  snapshotId,
  versions,
  onManagedSelection,
  viewerCommand,
}: {
  item: Item;
  revisionId: string;
  revisionCode: string;
  cadSystem?: string | null;
  representation: Representation;
  snapshotId?: string;
  versions?: PreviewVersions;
  onManagedSelection?: (id?: string) => void;
  viewerCommand?: AssistantViewerCommand;
}) {
  const suffix = snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : '';
  const [selectedPreviewIds, setSelectedPreviewIds] = useState<string[]>([]);
  const structure = useResource<Bom>(
    `/items/${encodeURIComponent(item.id)}/revisions/${encodeURIComponent(revisionId)}/bom?depth=1${snapshotId ? `&snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`
  );
  const mapping = useResource<{
    matches: Record<string, string>;
    by_name?: string[];
    ambiguous: string[];
    unmapped: string[];
  }>(
    `/items/${encodeURIComponent(item.id)}/revisions/${encodeURIComponent(revisionId)}/preview/occurrence-map${suffix}`
  );
  const selectedManagedId =
    selectedPreviewIds.length === 1
      ? Object.entries(mapping.data?.matches ?? {}).find(
          ([, previewId]) => previewId === selectedPreviewIds[0]
        )?.[0]
      : undefined;
  useEffect(() => {
    onManagedSelection?.(selectedManagedId);
  }, [onManagedSelection, selectedManagedId]);
  useEffect(() => () => onManagedSelection?.(undefined), [onManagedSelection]);
  const mappedIds =
    viewerCommand?.occurrence_ids
      .map((id) => mapping.data?.matches[id])
      .filter((id): id is string => !!id) ?? [];
  const mappedCommand =
    viewerCommand && mapping.data && mappedIds.length
      ? { ...viewerCommand, occurrence_ids: mappedIds }
      : undefined;
  const unmappedCommandCount =
    viewerCommand && mapping.data ? viewerCommand.occurrence_ids.length - mappedIds.length : 0;
  const records = useMemo(() => {
    const ambiguous = new Set(mapping.data?.ambiguous);
    const byName = new Set(mapping.data?.by_name);
    return (structure.data?.occurrences ?? []).map((node) => ({
      node,
      previewId: mapping.data?.matches[node.id],
      ambiguous: ambiguous.has(node.id),
      byName: byName.has(node.id),
    }));
  }, [structure.data, mapping.data]);
  return (
    <>
      {mapping.error && (
        <p className="mapping-notice" role="alert">
          Model links unavailable.{' '}
          <button type="button" onClick={mapping.retry}>
            Retry mapping
          </button>
        </p>
      )}
      {structure.error && (
        <p className="mapping-notice" role="alert">
          BOM unavailable.{' '}
          <button type="button" onClick={structure.retry}>
            Retry BOM
          </button>
        </p>
      )}
      {unmappedCommandCount > 0 && (
        <p className="section-description" role="status">
          {unmappedCommandCount} suggested occurrence{unmappedCommandCount === 1 ? '' : 's'} cannot
          be linked to this preview.
        </p>
      )}
      <ModelPreview
        revisionId={revisionId}
        revisionCode={revisionCode}
        cadSystem={cadSystem}
        filename={representation.filename}
        modelName={item.name}
        revisionPath={revisionLink(item.id, revisionId)}
        itemNumber={item.item_number}
        modelUrl={representation.preview_url!}
        snapshotId={snapshotId}
        versions={versions}
        onSelectionChange={setSelectedPreviewIds}
        viewerCommand={mappedCommand}
        assembly={{
          records,
          pending: mapping.loading || structure.loading,
          unavailable: !!mapping.error || !!structure.error,
        }}
      />
    </>
  );
}

export function PreviewSection({
  version,
  revisionId,
  revisionCode,
  cadSystem,
  item,
  snapshotId,
  versions,
  onManagedSelection,
  viewerCommand,
}: {
  version?: number;
  revisionId: string;
  revisionCode: string;
  cadSystem?: string | null;
  item: Item;
  snapshotId?: string;
  versions?: PreviewVersions;
  onManagedSelection?: (id?: string) => void;
  viewerCommand?: AssistantViewerCommand;
}) {
  const state = useResource<Representation[]>(
    `/revisions/${encodeURIComponent(revisionId)}/preview/representations${snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`
  );
  const [selected, setSelected] = useState('');
  const [retrying, setRetrying] = useState('');
  const [retryError, setRetryError] = useState('');
  const ready = (state.data ?? []).filter((item) => item.state !== 'FAILED' && item.preview_url);
  const current = ready.find((item) => item.id === selected) ?? ready[0];
  const failed = (state.data ?? []).filter((item) => item.state === 'FAILED');
  useEffect(() => {
    if (current?.kind !== '3D') onManagedSelection?.(undefined);
  }, [current?.kind, onManagedSelection]);
  return (
    <section className="preview-section" aria-label="Preview">
      <ResourceState state={state} />
      {!state.loading && !state.error && state.data && (
        <>
          {retryError && (
            <p role="alert" className="error">
              {retryError}
            </p>
          )}
          {failed.map((entry) => (
            <p className="warning" key={entry.id}>
              {entry.display_name || entry.filename}: {entry.error || 'Preview generation failed.'}{' '}
              {!snapshotId && entry.retry_url && (
                <Button
                  variant="secondary"
                  disabled={!!retrying}
                  onClick={async () => {
                    setRetrying(entry.id);
                    setRetryError('');
                    try {
                      await api(entry.retry_url!.replace(/^\/api\/v1(?=\/)/, ''), 'POST');
                      state.retry();
                    } catch (reason) {
                      setRetryError(
                        reason instanceof Error ? reason.message : 'Unable to retry preview'
                      );
                    } finally {
                      setRetrying('');
                    }
                  }}
                >
                  {retrying === entry.id ? 'Queueing…' : 'Retry preview'}
                </Button>
              )}
            </p>
          ))}
          {current ? (
            <PreviewFrame
              item={item}
              revisionCode={revisionCode}
              version={version}
              historical={!!snapshotId}
              ready={ready}
              current={current}
              select={setSelected}
            >
              {current.kind === '3D' && current.preview_url ? (
                item.item_type === 'ASSEMBLY' ? (
                  <AssemblyModelPreview
                    key={current.id}
                    item={item}
                    revisionId={revisionId}
                    revisionCode={revisionCode}
                    cadSystem={cadSystem}
                    representation={current}
                    snapshotId={snapshotId}
                    versions={versions}
                    onManagedSelection={onManagedSelection}
                    viewerCommand={viewerCommand}
                  />
                ) : (
                  <ModelPreview
                    key={current.id}
                    revisionId={revisionId}
                    revisionCode={revisionCode}
                    cadSystem={cadSystem}
                    filename={current.filename}
                    modelName={item.name}
                    revisionPath={revisionLink(item.id, revisionId)}
                    itemNumber={item.item_number}
                    modelUrl={current.preview_url}
                    snapshotId={snapshotId}
                    versions={versions}
                  />
                )
              ) : (
                <RepresentationViewer key={current.id} representation={current} />
              )}
            </PreviewFrame>
          ) : (
            <p className="empty-panel">
              No ready preview representation is available for this version.
            </p>
          )}
        </>
      )}
    </section>
  );
}

function PreviewFrame({
  item,
  revisionCode,
  version,
  historical,
  current,
  ready,
  select,
  children,
}: {
  item: Item;
  revisionCode: string;
  version?: number;
  historical: boolean;
  current: Representation;
  ready: Representation[];
  select: (id: string) => void;
  children: ReactNode;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [focus, setFocus] = useState(false);
  const expanded = fullscreen || focus;
  useEffect(() => {
    const update = () => setFullscreen(document.fullscreenElement === frame.current);
    document.addEventListener('fullscreenchange', update);
    return () => document.removeEventListener('fullscreenchange', update);
  }, []);
  useEffect(() => {
    const root = frame.current;
    if (!focus || !root) return;
    const outside: HTMLElement[] = [];
    for (
      let el: HTMLElement | null = root;
      el?.parentElement && el !== document.body;
      el = el.parentElement
    ) {
      for (const sibling of el.parentElement.children) {
        if (sibling !== el && sibling instanceof HTMLElement && !sibling.inert) {
          sibling.inert = true;
          outside.push(sibling);
        }
      }
    }
    const escape = (event: KeyboardEvent) => {
      if (
        event.key === 'Escape' &&
        !event.defaultPrevented &&
        !root.querySelector('dialog[open], [role="menu"]')
      )
        setFocus(false);
    };
    window.addEventListener('keydown', escape);
    return () => {
      outside.forEach((el) => {
        el.inert = false;
      });
      window.removeEventListener('keydown', escape);
    };
  }, [focus]);
  const toggle = async () => {
    if (focus) return setFocus(false);
    if (fullscreen) return document.exitFullscreen();
    try {
      if (frame.current?.requestFullscreen && document.fullscreenEnabled) {
        await frame.current.requestFullscreen();
        return;
      }
    } catch {
      /* Embedded browsers can restrict native fullscreen. */
    }
    setFocus(true);
  };
  return (
    <FullScreenContext.Provider value={{ expanded, toggle: () => void toggle() }}>
      <div className="preview-frame" ref={frame} data-focus={focus}>
        <header className="preview-title">
          {current.kind === '3D' ? <Box size={17} /> : <FileImage size={17} />}
          <strong>{item.item_number}</strong>
          <span>Rev {revisionCode}</span>
          {version != null && (
            <span className="preview-version" data-historical={historical}>
              {historical ? 'Historical ' : ''}v{version}
            </span>
          )}
          <select
            aria-label="Representation"
            title={current.filename}
            value={current.id}
            onChange={(event) => select(event.target.value)}
          >
            {ready.map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.kind} · {entry.display_name || entry.filename}
              </option>
            ))}
          </select>
          <FullScreenButton className="preview-expand" />
        </header>
        {current.warnings?.map((warning, index) => (
          <p className="mapping-notice" key={index}>
            {warning}
          </p>
        ))}
        {children}
      </div>
    </FullScreenContext.Provider>
  );
}
