import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '../../api';

export type GlossaryTerm = {
  id: string;
  term: string;
  meaning: string;
  status: 'PROPOSED' | 'ACTIVE' | 'RETIRED';
  origin: 'feedback' | 'manual';
  support_count: number;
  notes: string | null;
  created_at: string;
  updated_at: string;
  reviewed_at: string | null;
};

type Status = GlossaryTerm['status'];
const STATUS_LABELS: Record<Status, string> = {
  PROPOSED: 'Proposed from feedback',
  ACTIVE: 'Active',
  RETIRED: 'Retired',
};

/**
 * Organization glossary (L3): words and abbreviations search reads as something else, for
 * example "SS" as "stainless steel". Proposals come from approved search feedback and do
 * nothing until activated here.
 */
export function GlossaryPanel() {
  const [status, setStatus] = useState<Status>('PROPOSED');
  const [terms, setTerms] = useState<GlossaryTerm[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [term, setTerm] = useState('');
  const [meaning, setMeaning] = useState('');

  const load = useCallback(async () => {
    setBusy(true);
    setError('');
    try {
      setTerms(await api<GlossaryTerm[]>(`/ai/glossary?status=${status}`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load the glossary');
    } finally {
      setBusy(false);
    }
  }, [status]);
  useEffect(() => {
    void load();
  }, [load]);

  async function run(action: () => Promise<unknown>, done: string) {
    setError('');
    setMessage('');
    try {
      await action();
      if (done) setMessage(done);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update the glossary');
    }
  }

  const add = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      await api('/ai/glossary', 'POST', { term, meaning });
      setTerm('');
      setMeaning('');
    }, `Search now reads "${term.trim()}" as "${meaning.trim()}".`);
  };

  const learn = () =>
    run(async () => {
      const report = await api<{ proposed: number; updated: number }>(
        '/ai/glossary/learn',
        'POST',
        {}
      );
      setMessage(
        `Checked approved feedback: ${report.proposed} new proposal(s), ${report.updated} updated.`
      );
    }, '');

  const change = (row: GlossaryTerm, next: 'ACTIVE' | 'RETIRED') =>
    run(
      () => api(`/ai/glossary/${row.id}/status`, 'POST', { status: next }),
      next === 'ACTIVE'
        ? `Search now reads "${row.term}" as "${row.meaning}".`
        : `"${row.term}" is no longer rewritten.`
    );

  return (
    <section className="glossary-panel">
      <h2>Search glossary</h2>
      <p>
        Organization words and abbreviations that search reads as something else. Approved search
        feedback proposes them; nothing changes until a term is activated. Search shows each rewrite
        it makes.
      </p>
      <form className="glossary-add" onSubmit={add}>
        <label>
          Term
          <input value={term} maxLength={40} onChange={(event) => setTerm(event.target.value)} />
        </label>
        <label>
          Read as
          <input
            value={meaning}
            maxLength={100}
            onChange={(event) => setMeaning(event.target.value)}
          />
        </label>
        <button className="button primary" type="submit" disabled={!term.trim() || !meaning.trim()}>
          Add term
        </button>
      </form>
      <div className="glossary-toolbar">
        <label>
          Show
          <select value={status} onChange={(event) => setStatus(event.target.value as Status)}>
            {(Object.keys(STATUS_LABELS) as Status[]).map((value) => (
              <option key={value} value={value}>
                {STATUS_LABELS[value]}
              </option>
            ))}
          </select>
        </label>
        <button className="button secondary" type="button" onClick={() => void learn()}>
          Check approved feedback
        </button>
      </div>
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {busy && <p role="status">Loading glossary…</p>}
      {!busy && terms.length === 0 && <p>No terms in this list.</p>}
      {terms.length > 0 && (
        <table className="glossary-table">
          <thead>
            <tr>
              <th>Term</th>
              <th>Read as</th>
              <th>Source</th>
              <th>Supporting feedback</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {terms.map((row) => (
              <tr key={row.id}>
                <td>{row.term}</td>
                <td>{row.meaning}</td>
                <td>{row.origin === 'manual' ? 'Added by an administrator' : 'Learned'}</td>
                <td>{row.origin === 'manual' ? '—' : row.support_count}</td>
                <td>
                  {row.status !== 'ACTIVE' && (
                    <button
                      className="button secondary"
                      type="button"
                      onClick={() => void change(row, 'ACTIVE')}
                    >
                      Activate
                    </button>
                  )}
                  {row.status !== 'RETIRED' && (
                    <button
                      className="button secondary"
                      type="button"
                      onClick={() => void change(row, 'RETIRED')}
                    >
                      Retire
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
