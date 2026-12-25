import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, fetchPreviewBlob } from '../api';
import { Button } from '../components/Button';

type Representation = {
  kind: '2D' | '3D';
  media_type: string;
  preview_url: string | null;
  state?: 'READY' | 'FAILED';
};

/** The first drawing of a revision that has no 3D model, or null. */
async function drawingImage(
  revisionId: string,
  snapshotId: string | undefined,
  signal: AbortSignal
) {
  const all = await api<Representation[]>(
    `/revisions/${encodeURIComponent(revisionId)}/preview/representations${snapshotId ? `?snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`
  );
  signal.throwIfAborted();
  if (all.some((entry) => entry.kind === '3D')) return null;
  const ready = all.filter((entry) => entry.state !== 'FAILED' && entry.preview_url);
  const drawing =
    ready.find((entry) => entry.media_type === 'application/pdf') ??
    ready.find((entry) => entry.media_type === 'image/png');
  if (!drawing?.preview_url) return null;
  const file = await fetchPreviewBlob(drawing.preview_url, signal);
  if (drawing.media_type === 'image/png') return file;
  const { renderFirstPage } = await import('../drawing/pdfEngine');
  return renderFirstPage(file, 1600, signal);
}

type GenerationJob = {
  type: string;
  state: 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED';
  snapshot_id: string | null;
  error_detail: string | null;
  diagnostics_json: { warnings?: unknown } | null;
};
const waiting = 'An image appears after processing completes.';

/** Why processing left no image, in the words of the worker where it gave a reason. */
async function missingImageReason(revisionId: string, snapshotId: string | undefined) {
  // The newest job comes first.
  const jobs = await api<GenerationJob[]>(
    `/revisions/${encodeURIComponent(revisionId)}/processing-jobs`
  );
  const job = jobs.find(
    (entry) =>
      entry.type.endsWith('_TO_MODELRYX') && (!snapshotId || entry.snapshot_id === snapshotId)
  );
  if (job?.state === 'FAILED')
    return `Processing failed${job.error_detail ? `: ${job.error_detail}` : '.'}`;
  if (job?.state !== 'SUCCEEDED') return waiting;
  const warnings = job.diagnostics_json?.warnings;
  const warning = (Array.isArray(warnings) ? warnings : []).find(
    (value): value is string =>
      typeof value === 'string' && /^Preferred output '(glb|drawing-pdf)'/.test(value)
  );
  return (
    warning
      ?.replace("Preferred output 'glb'", 'The 3D model')
      .replace("Preferred output 'drawing-pdf'", 'The drawing') ??
    'Processing completed without an image.'
  );
}

export function RevisionThumbnail({
  revisionId,
  itemNumber,
  revisionCode,
  previewPath,
  snapshotId,
}: {
  revisionId: string;
  itemNumber: string;
  revisionCode: string;
  previewPath: string;
  snapshotId?: string;
}) {
  const [url, setUrl] = useState('');
  const [status, setStatus] = useState<'loading' | 'ready' | 'unavailable' | 'error'>('loading');
  const [isDrawing, setIsDrawing] = useState(false);
  const [reason, setReason] = useState(waiting);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = '';
    setUrl('');
    setStatus('loading');
    setIsDrawing(false);
    const show = (blob: Blob, drawing: boolean) => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setUrl(objectUrl);
      setIsDrawing(drawing);
      setStatus('ready');
    };
    void fetchPreviewBlob(
      `/revisions/${encodeURIComponent(revisionId)}/preview/thumbnail?appearance=2${snapshotId ? `&snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`,
      controller.signal
    )
      .then((blob) => show(blob, false))
      .catch(async (reason) => {
        if (controller.signal.aborted) return;
        if (!(reason instanceof Error && reason.message === 'Revision thumbnail is unavailable'))
          throw reason;
        const image = await drawingImage(revisionId, snapshotId, controller.signal);
        if (image) show(image, true);
        else {
          const text = await missingImageReason(revisionId, snapshotId).catch(() => waiting);
          if (controller.signal.aborted) return;
          setReason(text);
          setStatus('unavailable');
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus('error');
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [revisionId, snapshotId, attempt]);
  return (
    <figure className="revision-thumbnail">
      {status === 'ready' ? (
        <img
          src={url}
          onError={() => setStatus('error')}
          alt={`${itemNumber} revision ${revisionCode} ${isDrawing ? 'drawing' : 'model'} thumbnail`}
        />
      ) : (
        <div
          className="revision-thumbnail-placeholder"
          role={status === 'error' ? 'alert' : 'status'}
        >
          {status === 'loading' ? (
            'Loading revision image…'
          ) : status === 'error' ? (
            <span>
              Could not load the revision image.{' '}
              <Button variant="secondary" onClick={() => setAttempt((value) => value + 1)}>
                Retry
              </Button>
            </span>
          ) : (
            'No revision image yet'
          )}
        </div>
      )}
      <figcaption>
        {status === 'ready'
          ? snapshotId
            ? `Selected version's ${isDrawing ? 'drawing' : '3D representation'}`
            : `Current ${isDrawing ? 'drawing' : '3D representation'}`
          : status === 'unavailable'
            ? reason
            : 'Revision image'}{' '}
        <Link to={previewPath}>Open preview</Link>
      </figcaption>
    </figure>
  );
}
