import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, type AssistantProposal } from '../api';
import { Button } from '../components/Button';
import { localDate } from '../local-date';
import { randomUUID } from '../uuid';
import { NewPartProgress, NewPartSizes } from './NewPartDetails';
import type { AIActionExecution, AIActionProposal } from '../workflow-api';

const FIELD_LABELS: Record<string, string> = {
  name: 'Name',
  description: 'Description',
  category: 'Category',
};

function shown(value: unknown): string {
  return value === null || value === undefined || value === '' ? '(empty)' : String(value);
}

function outcome(
  status: string,
  execution: AIActionExecution | null,
  makesDrawing: boolean
): string | null {
  if (execution?.status === 'SUCCEEDED') {
    const result = execution.result as {
      number?: string;
      approval_id?: string;
      follow_path?: string;
    };
    if (result.number) return `Applied. Draft change ${result.number} was created.`;
    if (result.follow_path && makesDrawing)
      return 'The CAD system is making the drawing. Review it and save it from the revision page.';
    if (result.follow_path)
      return 'The CAD system is applying the change to a working copy. Review the result and save it from the revision page.';
    if (result.approval_id) return 'Applied. The review was requested and reviewers notified.';
    return 'Applied.';
  }
  if (execution?.status === 'FAILED') {
    return `Not applied: ${execution.error.message ?? 'the change failed'}.`;
  }
  switch (status) {
    case 'EXECUTED':
      return 'Applied.';
    case 'CANCELLED':
      return 'Cancelled. Nothing was changed.';
    case 'EXPIRED':
      return 'Expired. Nothing was changed; ask again to prepare a new proposal.';
    case 'STALE':
      return 'The record changed since this was prepared. Nothing was changed; ask again.';
    case 'FAILED':
      return 'Not applied: the change failed.';
    default:
      return null;
  }
}

/** A prepared change with Confirm and Cancel. Only Confirm applies it. */
export function ActionProposalCard({ proposal }: { proposal: AssistantProposal }) {
  const [status, setStatus] = useState(proposal.status);
  const [execution, setExecution] = useState<AIActionExecution | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const { preview } = proposal;

  useEffect(() => {
    // A reopened conversation shows the proposal's current state, not the stored one.
    let active = true;
    api<AIActionProposal>(`/ai/actions/proposals/${proposal.id}`)
      .then((current) => {
        if (active) setStatus(current.status);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [proposal.id]);

  const decide = async (confirm: boolean) => {
    setBusy(true);
    setError('');
    try {
      if (confirm) {
        const result = await api<AIActionExecution>(
          `/ai/actions/proposals/${proposal.id}/confirm`,
          'POST',
          { confirmed: true, idempotency_key: randomUUID(), local_date: localDate() }
        );
        setExecution(result);
        setStatus(result.status === 'SUCCEEDED' ? 'EXECUTED' : 'FAILED');
      } else {
        const result = await api<AIActionProposal>(
          `/ai/actions/proposals/${proposal.id}/cancel`,
          'POST'
        );
        setStatus(result.status);
      }
    } catch (failure) {
      setError((failure as Error).message);
      api<AIActionProposal>(`/ai/actions/proposals/${proposal.id}`)
        .then((current) => setStatus(current.status))
        .catch(() => undefined);
    } finally {
      setBusy(false);
    }
  };

  const makesDrawing = proposal.tool_name === 'make_drawing';
  const isNewPart = proposal.tool_name === 'create_part';
  // The part gets the ID of its proposal, so a reopened conversation finds it too.
  const buildsPart = isNewPart && status === 'EXECUTED';
  const result = buildsPart ? null : outcome(status, execution, makesDrawing);
  const followPath =
    execution?.status === 'SUCCEEDED'
      ? (execution.result as { follow_path?: string }).follow_path
      : undefined;
  return (
    <section className="assistant-proposal" aria-label={preview.title ?? 'Prepared change'}>
      <header>
        <strong>{preview.title ?? 'Prepared change'}</strong>
        <span className="assistant-proposal-badge">
          {status === 'PENDING' ? 'Needs your confirmation' : 'Prepared change'}
        </span>
      </header>
      {preview.summary && <p>{preview.summary}</p>}
      {preview.changes && (
        <table>
          <thead>
            <tr>
              <th scope="col">Field</th>
              <th scope="col">Now</th>
              <th scope="col">After</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(preview.changes).map(([field, change]) => (
              <tr key={field}>
                <th scope="row">{FIELD_LABELS[field] ?? field}</th>
                <td>{shown(change.before)}</td>
                <td>{shown(change.after)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {preview.sizes && <NewPartSizes sizes={preview.sizes} leftOut={preview.left_out ?? []} />}
      {preview.reason && <p>Reason: {preview.reason}</p>}
      {(preview.affected?.length ?? 0) > 0 && (
        <ul>
          {preview.affected?.map((row) => (
            <li key={`${row.item_number}-${row.revision}`}>
              {row.item_number} revision {row.revision}: {row.impact}
            </li>
          ))}
        </ul>
      )}
      {preview.review && (
        <dl className="assistant-proposal-review">
          <dt>Reviewers</dt>
          <dd>{preview.review.reviewers}</dd>
          <dt>Approvals needed</dt>
          <dd>{preview.review.required_approvals}</dd>
          <dt>Due</dt>
          <dd>within {preview.review.due_in_hours} hours</dd>
          <dt>Content version</dt>
          <dd>{preview.review.content_version}</dd>
          {preview.review.comment && (
            <>
              <dt>Comment</dt>
              <dd>{preview.review.comment}</dd>
            </>
          )}
        </dl>
      )}
      {preview.replaces && <p>{preview.replaces}</p>}
      {preview.persistent_change && (
        <p className="assistant-follow-up">{preview.persistent_change}</p>
      )}
      {status === 'PENDING' && (
        <div className="assistant-proposal-actions">
          <Button type="button" disabled={busy} onClick={() => decide(true)}>
            Confirm
          </Button>
          <Button type="button" variant="secondary" disabled={busy} onClick={() => decide(false)}>
            Cancel
          </Button>
        </div>
      )}
      {result && <p role="status">{result}</p>}
      {buildsPart && <NewPartProgress draftId={proposal.id} />}
      {followPath && (
        <p>
          <Link to={followPath}>
            {makesDrawing ? 'Follow the drawing' : 'Follow the CAD change'}
          </Link>
        </p>
      )}
      {error && <p className="assistant-error">{error}</p>}
    </section>
  );
}
