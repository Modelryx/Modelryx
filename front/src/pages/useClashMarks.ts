import { useEffect, useState } from 'react';
import { api } from '../api';
import type { ClashRow } from '../clash/clashParts';
import { useResource } from '../components/ResourceState';

interface ClashException {
  id: string;
  item_ids: [string, string];
  created_by_name: string;
  created_at: string;
}

const pairOf = (items: string[]) => [...items].sort().join('\n');

/**
 * Overlaps that are intended, such as a screw in its thread. A pair of items is stored for everybody
 * who opens the assembly; other pairs are only left out until the model is closed.
 */
export function useClashMarks(revisionId: string, active: boolean) {
  const path = `/revisions/${encodeURIComponent(revisionId)}/clash-exceptions`;
  const list = useResource<{ exceptions: ClashException[]; can_edit: boolean }>(
    active ? path : null
  );
  const [here, setHere] = useState<ReadonlySet<string>>(new Set());
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  useEffect(() => setHere(new Set()), [revisionId]);

  const stored = new Map(
    list.data?.exceptions.map((entry) => [pairOf(entry.item_ids), entry] as const)
  );
  const entryOf = ({ items }: ClashRow) => items && stored.get(pairOf(items));
  const canStore = ({ items }: ClashRow) => !!items && !!list.data?.can_edit;
  const change = async (row: ClashRow, request: () => Promise<unknown>) => {
    setBusy(row.key);
    setError('');
    try {
      await request();
      list.retry();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Something went wrong. Try again.');
    } finally {
      setBusy('');
    }
  };

  return {
    /** The one that is being changed. */
    busy,
    error: error || (list.error && `The intended overlaps could not be loaded. ${list.error}`),
    canStore,
    isIntended: (row: ClashRow) => here.has(row.key) || !!entryOf(row),
    /** Who stored it. Missing for a pair that is only left out here. */
    storedBy: (row: ClashRow) => entryOf(row)?.created_by_name,
    canUndo: (row: ClashRow) => here.has(row.key) || !!list.data?.can_edit,
    add: (row: ClashRow) => {
      if (canStore(row)) return change(row, () => api(path, 'POST', { item_ids: row.items }));
      setHere((current) => new Set([...current, row.key]));
      return Promise.resolve();
    },
    remove: (row: ClashRow) => {
      setHere((current) => new Set([...current].filter((key) => key !== row.key)));
      const entry = entryOf(row);
      return entry
        ? change(row, () => api(`/clash-exceptions/${encodeURIComponent(entry.id)}`, 'DELETE'))
        : Promise.resolve();
    },
  };
}
export type ClashMarks = ReturnType<typeof useClashMarks>;
