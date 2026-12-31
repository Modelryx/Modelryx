import { useState } from 'react';
import { api, type Item } from '../workflow-api';

/** Finds an item by its number or name, and reports the one that is chosen. */
export function ItemFinder({
  label = 'Find item by number or name',
  onPick,
  children,
}: {
  label?: string;
  onPick: (item: Item) => void;
  /** More buttons on the same row. */
  children?: React.ReactNode;
}) {
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<Item[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const search = async () => {
    if (!query.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const term = query.trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const results = await Promise.all(
        ['item_number_regex', 'name_regex'].map((field) =>
          api<{ items: Item[] }>(
            `/items?${new URLSearchParams({ [field]: term, limit: '15', include_incomplete: 'true' })}`
          )
        )
      );
      setMatches([
        ...new Map(results.flatMap(({ items }) => items.map((row) => [row.id, row]))).values(),
      ]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to find items');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="change-order-actions">
        <label>
          {label}
          <input
            type="search"
            value={query}
            maxLength={50}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') {
                event.preventDefault();
                void search();
              }
            }}
          />
        </label>
        <button type="button" disabled={busy || !query.trim()} onClick={() => void search()}>
          {busy ? 'Searching…' : 'Find item'}
        </button>
        {children}
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {matches &&
        (matches.length ? (
          <label>
            Search results
            <select
              value=""
              onChange={(event) => {
                const item = matches.find((row) => row.id === event.target.value);
                if (!item) return;
                onPick(item);
                setMatches(undefined);
              }}
            >
              <option value="">Choose an item</option>
              {matches.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.item_number} · {item.name}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <p role="status">No matching items.</p>
        ))}
    </>
  );
}
