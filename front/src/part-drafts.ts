import { useCallback, useEffect, useState } from 'react';
import { api } from './api';

export type NewPartSize = { label: string; value: string; assumed: boolean };

/** A new part that the CAD system builds from a description. It is no Item until its check-in. */
export type PartDraft = {
  id: string;
  name: string;
  status: 'QUEUED' | 'RUNNING' | 'READY' | 'FAILED' | 'DISCARDED' | 'CHECKED_IN';
  file_name: string;
  detail: string | null;
  sizes: NewPartSize[];
  left_out: string[];
  measured: { size_mm?: number[]; volume_mm3?: number; holes?: number };
  files: Record<string, { url: string }>;
  can_check_in: boolean;
  item_id: string | null;
  expires_at: string;
};

const POLL_MS = 2000;

/** Reads a new part, and follows it until it is built. */
export function usePartDraft(draftId: string) {
  const [draft, setDraft] = useState<PartDraft | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const refresh = useCallback(() => setAttempt((value) => value + 1), []);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const read = async () => {
      try {
        const current = await api<PartDraft>(`/part-drafts/${encodeURIComponent(draftId)}`);
        if (!active) return;
        setDraft(current);
        setError('');
        if (current.status === 'QUEUED' || current.status === 'RUNNING')
          timer = window.setTimeout(read, POLL_MS);
      } catch (failure) {
        if (active)
          setError(
            (failure as Error).message === 'Part draft not found'
              ? 'This part is not here. New parts are deleted after a few days if nobody checks them in.'
              : (failure as Error).message
          );
      }
    };
    void read();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [draftId, attempt]);

  return { draft, error, refresh };
}

/** Width × depth × height, without the noise of the CAD system behind the comma. */
export function measuredSize(draft: PartDraft): string | null {
  return draft.measured.size_mm
    ? `${draft.measured.size_mm.map((value) => Math.round(value * 1000) / 1000).join(' × ')} mm`
    : null;
}

export function draftProgress(draft: PartDraft | null): string {
  switch (draft?.status) {
    case 'READY': {
      const size = measuredSize(draft);
      return size ? `The part is ready. It measures ${size}.` : 'The part is ready.';
    }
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
