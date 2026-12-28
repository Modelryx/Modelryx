import { useEffect, useState } from 'react';
import { api, downloadManagedFile } from '../api';
import { Button } from '../components/Button';

export type NewPartSize = { label: string; value: string; assumed: boolean };

type PartDraft = {
  status: 'QUEUED' | 'RUNNING' | 'READY' | 'FAILED' | 'DISCARDED' | 'CHECKED_IN';
  file_name: string;
  detail: string | null;
  measured: { size_mm?: number[] };
  files: Record<string, { url: string }>;
};

const POLL_MS = 2000;

/** Every size of a prepared part. The ones that the user did not give are marked. */
export function NewPartSizes({ sizes, leftOut }: { sizes: NewPartSize[]; leftOut: string[] }) {
  return (
    <>
      <table className="assistant-new-part">
        <thead>
          <tr>
            <th scope="col">Size</th>
            <th scope="col">Value</th>
          </tr>
        </thead>
        <tbody>
          {sizes.map((size, index) => (
            <tr key={`${index}-${size.label}`}>
              <th scope="row">{size.label}</th>
              <td>
                {size.value}
                {size.assumed && <span className="assistant-proposal-assumed">assumed</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {leftOut.length > 0 && <p>Not included: {leftOut.join(', ')}. Add it in the CAD system.</p>}
    </>
  );
}

function progress(draft: PartDraft | null): string {
  switch (draft?.status) {
    case 'READY':
      return draft.measured.size_mm
        ? `The part is ready. It measures ${draft.measured.size_mm.map((value) => Math.round(value * 1000) / 1000).join(' × ')} mm.`
        : 'The part is ready.';
    case 'FAILED':
      return `The part could not be built: ${draft.detail ?? 'unknown reason'}`;
    case 'DISCARDED':
      return 'The part was discarded.';
    case 'CHECKED_IN':
      return 'The part was taken to the check-in.';
    default:
      return draft?.detail
        ? `Waiting for the CAD system. ${draft.detail}.`
        : 'The CAD system is building the part.';
  }
}

/** Follows a confirmed part until it is built, and offers its file. */
export function NewPartProgress({ draftId }: { draftId: string }) {
  const [draft, setDraft] = useState<PartDraft | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const read = async () => {
      try {
        const current = await api<PartDraft>(`/part-drafts/${draftId}`);
        if (!active) return;
        setDraft(current);
        setError('');
        if (current.status === 'QUEUED' || current.status === 'RUNNING')
          timer = window.setTimeout(read, POLL_MS);
      } catch (failure) {
        if (active) setError((failure as Error).message);
      }
    };
    void read();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [draftId]);

  if (error && !draft)
    return (
      <p className="assistant-error">
        {error === 'Part draft not found'
          ? 'This part was deleted, because nobody checked it in.'
          : error}
      </p>
    );
  const source = draft?.files.source;
  return (
    <>
      <p role="status">{progress(draft)}</p>
      {draft && source && (
        <div className="assistant-proposal-actions">
          <Button
            type="button"
            variant="secondary"
            onClick={() =>
              downloadManagedFile(source.url, draft.file_name).catch((failure: Error) =>
                setError(failure.message)
              )
            }
          >
            Download CAD file
          </Button>
        </div>
      )}
      {error && <p className="assistant-error">{error}</p>}
    </>
  );
}
