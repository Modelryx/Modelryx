import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { fetchPreviewBlob } from '../api';
import { Button } from '../components/Button';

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
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = '';
    setUrl('');
    setStatus('loading');
    void fetchPreviewBlob(
      `/revisions/${encodeURIComponent(revisionId)}/preview/thumbnail?appearance=2${snapshotId ? `&snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`,
      controller.signal
    )
      .then((blob) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
        setStatus('ready');
      })
      .catch((reason) => {
        if (!controller.signal.aborted)
          setStatus(
            reason instanceof Error && reason.message === 'Revision thumbnail is unavailable'
              ? 'unavailable'
              : 'error'
          );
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
          alt={`${itemNumber} revision ${revisionCode} model thumbnail`}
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
            ? "Selected version's 3D representation"
            : 'Current 3D representation'
          : status === 'unavailable'
            ? 'An image appears after 3D processing completes.'
            : 'Revision image'}{' '}
        <Link to={previewPath}>Open preview</Link>
      </figcaption>
    </figure>
  );
}
