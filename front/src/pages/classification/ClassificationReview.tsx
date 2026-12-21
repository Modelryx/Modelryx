import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../../api';
import { PageHeader } from '../../components/PageHeader';
import {
  CONFIDENCE_LABELS,
  classPathLabel,
  type ClassificationSuggestion,
  type ItemClassification,
} from './types';
import './classification.css';

type Queue = { items: ClassificationSuggestion[]; total: number };

const PAGE_SIZE = 25;

/** The body that accepts a suggestion as it stands. */
export const acceptBody = (suggestion: ClassificationSuggestion) => ({
  class_id: suggestion.class_id,
  attribute_values: Object.fromEntries(suggestion.values.map((row) => [row.key, row.value])),
  accepted_suggestion: suggestion.method,
});

/**
 * Classify unclassified items (C3): each item you can read that has no class yet, with a
 * suggestion from the rules. Accept it here, or open the item to change it first.
 */
export function ClassificationReview() {
  const [queue, setQueue] = useState<Queue>();
  const [text, setText] = useState('');
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState<string[]>([]);

  const load = useCallback(async () => {
    setError('');
    const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
    if (text.trim()) params.set('text', text.trim());
    try {
      setQueue(await api<Queue>(`/classification/suggestions?${params}`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load unclassified items');
    }
  }, [offset, text]);
  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 250);
    return () => window.clearTimeout(timer);
  }, [load]);

  const accept = async (rows: ClassificationSuggestion[]) => {
    const ready = rows.filter((row) => row.class_id);
    if (!ready.length) return;
    setBusy(ready.map((row) => row.item_id));
    setError('');
    setMessage('');
    const failed: string[] = [];
    for (const row of ready) {
      try {
        await api<ItemClassification>(
          `/items/${encodeURIComponent(row.item_id)}/classification`,
          'PUT',
          acceptBody(row)
        );
      } catch (reason) {
        failed.push(`${row.item_number}: ${reason instanceof Error ? reason.message : 'failed'}`);
      }
    }
    setBusy([]);
    const done = ready.length - failed.length;
    setMessage(`${done} item(s) classified.`);
    if (failed.length) setError(failed.join(' · '));
    await load();
  };

  const confident = queue?.items.filter((row) => row.class_id && row.confidence === 'high') ?? [];

  return (
    <div className="standard-components">
      <PageHeader
        title="Classify items"
        description="Items with no class yet, each with a suggested class and attribute values. Nothing is saved until you accept."
        actions={
          <Link className="button secondary" to="/standard-parts">
            Standard parts
          </Link>
        }
      />
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="standard-components-filters">
        <label>
          Search
          <input
            type="search"
            value={text}
            placeholder="Part number, name or description"
            onChange={(event) => {
              setText(event.target.value);
              setOffset(0);
            }}
          />
        </label>
        <div className="classification-actions">
          <button
            className="button primary"
            type="button"
            disabled={!confident.length || busy.length > 0}
            onClick={() => void accept(confident)}
          >
            Accept {confident.length} high-confidence suggestion(s)
          </button>
        </div>
      </div>
      {!queue && !error && <p role="status">Loading unclassified items…</p>}
      {queue && (
        <p className="muted" role="status">
          {queue.total} unclassified item(s)
        </p>
      )}
      {queue && queue.items.length === 0 && (
        <p className="empty-panel">Every item you can see has a class.</p>
      )}
      {queue && queue.items.length > 0 && (
        <div className="standard-components-table-wrap">
          <table className="classification-attributes standard-components-table">
            <thead>
              <tr>
                <th>Item</th>
                <th>Name</th>
                <th>Suggested class</th>
                <th>Confidence</th>
                <th>Values</th>
                <th>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {queue.items.map((row) => (
                <tr key={row.item_id}>
                  <td>
                    <Link to={`/items/${row.item_id}`}>{row.item_number}</Link>
                  </td>
                  <td>{row.name}</td>
                  <td title={row.reason}>
                    {row.class_id ? (
                      classPathLabel(row.class_path)
                    ) : (
                      <span className="muted">No match</span>
                    )}
                  </td>
                  <td>
                    {row.confidence ? (
                      <span
                        className={`suggestion-confidence suggestion-confidence-${row.confidence}`}
                      >
                        {CONFIDENCE_LABELS[row.confidence]}
                      </span>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td>
                    {row.values.length ? (
                      row.values.map((value) => (
                        <span key={value.key} className="suggestion-value" title={value.source}>
                          {value.label}: {String(value.value)}
                        </span>
                      ))
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td>
                    <div className="classification-actions">
                      {row.class_id && (
                        <button
                          className="button secondary"
                          type="button"
                          disabled={busy.length > 0}
                          aria-label={`Accept suggestion for ${row.item_number}`}
                          onClick={() => void accept([row])}
                        >
                          {busy.includes(row.item_id) ? 'Saving…' : 'Accept'}
                        </button>
                      )}
                      <Link className="button secondary" to={`/items/${row.item_id}`}>
                        Open
                      </Link>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {queue && queue.total > PAGE_SIZE && (
        <div className="classification-actions">
          <button
            className="button secondary"
            type="button"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
          >
            Previous
          </button>
          <button
            className="button secondary"
            type="button"
            disabled={offset + PAGE_SIZE >= queue.total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            Next
          </button>
        </div>
      )}
    </div>
  );
}
