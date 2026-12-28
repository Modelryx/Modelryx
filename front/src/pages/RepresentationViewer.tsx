import { useEffect, useState } from 'react';
import { fetchPreviewBlob } from '../api';
import { Button } from '../components/Button';
import { DrawingViewer } from '../drawing/DrawingViewer';

export type Representation = {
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
/** Loads a drawing PDF or picture and shows it. */
export function RepresentationViewer({ representation }: { representation: Representation }) {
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
