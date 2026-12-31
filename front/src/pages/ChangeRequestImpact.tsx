import { Sparkles } from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../components/Button';
import { readable, shortDate } from '../components/ListTools';
import { ResourceState, useResource } from '../components/ResourceState';
import { api } from '../workflow-api';

type Point = { text: string; facts: string[] };
type AiSummary = {
  overview: Point[];
  effects: Point[];
  checks: Point[];
  left_out: number;
  written_at: string;
  written_for: string;
  outdated: boolean;
};
export type Impact = {
  items: { item_number: string; revision_id: string | null; newer_revisions: string[] }[];
  assemblies: {
    item_id: string;
    item_number: string;
    item_name: string;
    revision_id: string;
    revision_code: string;
    released: boolean;
    uses: { item_number: string; quantity: number; direct: boolean }[];
  }[];
  changes: {
    change_id: string;
    number: string;
    title: string;
    status: string;
    item_numbers: string[];
  }[];
  requests: {
    request_id: string;
    number: string;
    title: string;
    status: string;
    item_numbers: string[];
  }[];
  approvals: {
    item_id: string;
    revision_id: string;
    item_number: string;
    revision_code: string;
  }[];
  checkouts: { item_id: string; item_number: string; checked_out_by: string }[];
  warnings: string[];
  partial: boolean;
  ai_available: boolean;
  summary: AiSummary | null;
  summary_hidden: boolean;
};

function Points({ title, points }: { title?: string; points: Point[] }) {
  if (!points.length) return null;
  return (
    <>
      {title && <h4>{title}</h4>}
      <ul>
        {points.map((point) => (
          <li key={point.text}>
            <details>
              <summary>{point.text}</summary>
              {point.facts.map((fact) => (
                <p key={fact} className="muted">
                  {fact}
                </p>
              ))}
            </details>
          </li>
        ))}
      </ul>
    </>
  );
}

function Group({ title, children }: { title: string; children: ReactNode[] }) {
  if (!children.length) return null;
  return (
    <details open={children.length <= 5}>
      <summary>
        {title} ({children.length})
      </summary>
      <ul>{children}</ul>
    </details>
  );
}

/** What a change request affects: the recorded facts, and an AI summary of them. */
export function ChangeRequestImpact({
  requestId,
  writeNow = false,
}: {
  requestId: string;
  /** Write the summary without waiting for the button: the request was just submitted. */
  writeNow?: boolean;
}) {
  const path = `/change-requests/${encodeURIComponent(requestId)}`;
  const resource = useResource<Impact>(`${path}/impact`);
  const [written, setWritten] = useState<AiSummary>();
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState('');
  const started = useRef(false);
  const impact = resource.data;
  const summary = written ?? impact?.summary;

  const write = useCallback(async () => {
    setWriting(true);
    setError('');
    try {
      setWritten(await api<AiSummary>(`${path}/impact-summary`, 'POST'));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to write the summary');
    } finally {
      setWriting(false);
    }
  }, [path]);
  useEffect(() => {
    if (!writeNow || started.current || !impact?.ai_available || impact.summary) return;
    started.current = true;
    void write();
  }, [writeNow, impact, write]);

  const nothing =
    impact &&
    ![impact.assemblies, impact.changes, impact.requests, impact.approvals, impact.checkouts].some(
      (rows) => rows.length
    );
  return (
    <section className="request-section" aria-labelledby="request-impact">
      <h2 id="request-impact">What is affected</h2>
      <ResourceState state={resource} />
      {impact && (
        <>
          {(impact.ai_available || summary) && (
            <div className="request-summary">
              <header>
                <h3>
                  <Sparkles size={15} aria-hidden="true" /> AI summary
                </h3>
                {impact.ai_available && (
                  <Button variant="secondary" disabled={writing} onClick={() => void write()}>
                    {summary ? 'Write again' : 'Write summary'}
                  </Button>
                )}
              </header>
              {writing && <p role="status">Writing the summary…</p>}
              {error && (
                <p role="alert" className="error">
                  {error}
                </p>
              )}
              {summary && !writing && (
                <>
                  {summary.outdated && (
                    <p className="request-outdated">
                      The records have changed since this was written, or you see others than{' '}
                      {summary.written_for}. Check the list below.
                    </p>
                  )}
                  <Points points={summary.overview} />
                  <Points title="Effects" points={summary.effects} />
                  <Points title="To check" points={summary.checks} />
                  <p className="muted">
                    Written {shortDate(summary.written_at)} from the records that{' '}
                    {summary.written_for} can open. Open a line to see the facts behind it.
                    {summary.left_out > 0 &&
                      ` ${summary.left_out} ${summary.left_out === 1 ? 'statement was' : 'statements were'} left out, because the facts do not back ${summary.left_out === 1 ? 'it' : 'them'}.`}
                  </p>
                </>
              )}
              {!summary && !writing && impact.summary_hidden && (
                <p className="muted">
                  There is a summary, but it mentions records that you cannot open.
                </p>
              )}
            </div>
          )}
          {nothing && <p>No assemblies, change orders, requests or checkouts are affected.</p>}
          <div className="request-impact">
            {[true, false].map((released) => (
              <Group
                key={String(released)}
                title={released ? 'Released assemblies' : 'Other assemblies'}
              >
                {impact.assemblies
                  .filter((row) => row.released === released)
                  .map((row) => (
                    <li key={row.revision_id}>
                      <Link to={`/items/${row.item_id}/revisions/${row.revision_id}`}>
                        {row.item_number} · {row.item_name}
                      </Link>{' '}
                      · Revision {row.revision_code} · uses{' '}
                      {row.uses
                        .map(
                          (use) =>
                            `${use.quantity} × ${use.item_number}${use.direct ? '' : ' (indirectly)'}`
                        )
                        .join(', ')}
                    </li>
                  ))}
              </Group>
            ))}
            <Group title="Open change orders">
              {impact.changes.map((row) => (
                <li key={row.change_id}>
                  <Link to={`/engineering-changes/${row.change_id}`}>{row.number}</Link> ·{' '}
                  {row.title} · {readable(row.status)} · {row.item_numbers.join(', ')}
                </li>
              ))}
            </Group>
            <Group title="Other change requests">
              {impact.requests.map((row) => (
                <li key={row.request_id}>
                  <Link to={`/change-requests/${row.request_id}`}>{row.number}</Link> · {row.title}{' '}
                  · {readable(row.status)} · {row.item_numbers.join(', ')}
                </li>
              ))}
            </Group>
            <Group title="Revisions waiting for approval">
              {impact.approvals.map((row) => (
                <li key={row.revision_id}>
                  <Link to={`/items/${row.item_id}/revisions/${row.revision_id}`}>
                    {row.item_number} · Revision {row.revision_code}
                  </Link>
                </li>
              ))}
            </Group>
            <Group title="Checked out">
              {impact.checkouts.map((row) => (
                <li key={row.item_id + row.checked_out_by}>
                  {row.item_number} · {row.checked_out_by}
                </li>
              ))}
            </Group>
          </div>
          {impact.items
            .filter((row) => row.newer_revisions.length)
            .map((row) => (
              <p key={row.item_number}>
                {row.item_number} already has newer revisions: {row.newer_revisions.join(', ')}.
              </p>
            ))}
          {impact.items
            .filter((row) => !row.revision_id)
            .map((row) => (
              <p key={row.item_number}>
                {row.item_number} has no CAD file that you can open, so its use is not known.
              </p>
            ))}
          {impact.partial && <p>There may be more than this list shows.</p>}
          {impact.warnings.map((warning) => (
            <p key={warning} className="muted">
              {warning}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
