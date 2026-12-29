import { useEffect, useRef, useState } from 'react';
import { fetchPreviewBlob } from '../api';
import { Button } from '../components/Button';
import { readUpAxis } from '../viewer/upAxisPreference';
import type { ModelryxViewer } from '../viewer';
import { ViewCube } from './ViewCube';
import './Preview.css';

/** The 3D model of a part that has no revision yet: turn it, zoom, and look from each side. */
export function DraftModel({
  modelUrl,
  structureUrl,
  filename,
  cadSystem,
}: {
  modelUrl: string;
  structureUrl?: string;
  filename: string;
  cadSystem?: string;
}) {
  const canvas = useRef<HTMLDivElement>(null);
  const [viewer, setViewer] = useState<ModelryxViewer | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const upAxis = readUpAxis(cadSystem);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const container = canvas.current;
    let current: ModelryxViewer | undefined;
    setError('');
    setLoading(true);
    const load = async () => {
      try {
        const [{ ModelryxViewer }, model] = await Promise.all([
          import('../viewer'),
          fetchPreviewBlob(modelUrl, signal),
        ]);
        if (signal.aborted || !container) return;
        current = new ModelryxViewer(container, { renderMode: 'shaded', upAxis });
        const app = container.closest('[data-theme]');
        if (app) {
          const syncTheme = () =>
            current?.setDisplayProfile(
              app.getAttribute('data-theme') === 'dark' ? 'studio' : 'cad'
            );
          syncTheme();
          const observer = new MutationObserver(syncTheme);
          observer.observe(app, { attributes: true, attributeFilter: ['data-theme'] });
          signal.addEventListener('abort', () => observer.disconnect(), { once: true });
        }
        await current.load(new File([model], filename, { type: model.type }), { signal });
        if (signal.aborted) return;
        if (current.canShowEdgesQuickly()) current.setRenderMode('shaded-edges');
        setViewer(current);
        // Has the edges and colors of the CAD file. The shape can be seen without it.
        if (structureUrl)
          await fetchPreviewBlob(structureUrl, signal)
            .then((structure) => current?.loadBom(structure))
            .catch(() => undefined);
      } catch (reason) {
        if (!signal.aborted)
          setError(reason instanceof Error ? reason.message : 'Unable to load the 3D model');
      } finally {
        if (!signal.aborted) setLoading(false);
      }
    };
    void load();
    return () => {
      controller.abort();
      setViewer(null);
      current?.dispose();
    };
  }, [modelUrl, structureUrl, filename, upAxis, attempt]);

  return (
    <div className="draft-model">
      <div ref={canvas} className="draft-model-canvas" role="img" aria-label="3D model" />
      <ViewCube viewer={viewer} upAxis={upAxis} />
      {viewer && (
        <Button variant="secondary" className="draft-model-fit" onClick={() => viewer.fitAll()}>
          Fit
        </Button>
      )}
      {loading && (
        <p className="draft-model-message" role="status">
          Loading 3D model…
        </p>
      )}
      {error && (
        <div className="draft-model-message section-error" role="alert">
          {error}
          <Button variant="secondary" onClick={() => setAttempt((value) => value + 1)}>
            Retry
          </Button>
        </div>
      )}
    </div>
  );
}
