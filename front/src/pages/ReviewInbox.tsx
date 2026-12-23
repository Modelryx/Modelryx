import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { api, canDecideReview, type ReviewInboxEntry } from '../workflow-api';
import { Check, Clock3, GitCompare, RefreshCw, X, Box } from 'lucide-react';
import { Button } from '../components/Button';
import { PageHeader } from '../components/PageHeader';
import {
  ListSearch,
  matchesQuery,
  readable,
  shortDate,
  StateLabel,
  ViewOptions,
} from '../components/ListTools';
import { ActionDialog } from '../components/ActionDialog';
import { ApprovalViewLinks } from './ApprovalViews';
import { OpenNotesConfirmation, OpenNotesLink } from './OpenNotes';

type DelegateCandidate = { id: string; display_name: string; role: string };
type Delegation = {
  id: string;
  grantor_id: string;
  delegate_id: string;
  starts_at: string;
  ends_at: string;
  is_active: boolean;
  can_revoke: boolean;
};

export function ReviewInbox({
  canReview,
  embedded = false,
  selectedRevisionId,
  onChanged,
}: {
  canReview: boolean;
  embedded?: boolean;
  selectedRevisionId?: string;
  onChanged?: () => void;
}) {
  const [searchParams] = useSearchParams();
  const revisionId = selectedRevisionId ?? searchParams.get('revisionId');
  const [entries, setEntries] = useState<ReviewInboxEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');
  const [deciding, setDeciding] = useState<string | null>(null);
  const [decisionDraft, setDecisionDraft] = useState<{
    entry: ReviewInboxEntry;
    decision: 'APPROVED' | 'REJECTED';
  } | null>(null);
  const [decisionComment, setDecisionComment] = useState('');
  const [warningsAcknowledged, setWarningsAcknowledged] = useState(false);
  /** The open notes that were confirmed. New ones need another confirmation. */
  const [confirmedNotes, setConfirmedNotes] = useState<string[]>([]);
  const [delegating, setDelegating] = useState(false);
  const [delegations, setDelegations] = useState<Delegation[]>([]);
  const [candidates, setCandidates] = useState<DelegateCandidate[]>([]);
  const [queue, setQueue] = useState('all');
  const scopedEntries = revisionId
    ? entries.filter((entry) => entry.approval.revision_id === revisionId)
    : entries;

  const [query, setQuery] = useState('');
  const [order, setOrder] = useState('inbox');
  const now = Date.now();
  const overdue = (entry: ReviewInboxEntry) =>
    canDecideReview(entry) && Date.parse(entry.approval.due_at) < now;
  const visibleEntries = scopedEntries.filter(
    (entry) =>
      (queue === 'overdue'
        ? overdue(entry)
        : queue === 'actionable'
          ? canDecideReview(entry)
          : true) &&
      matchesQuery(
        query,
        entry.item_number,
        entry.item_name,
        entry.approval.request_comment,
        entry.approval.reviewer_group_name
      )
  );
  if (order === 'due')
    visibleEntries.sort((a, b) => Date.parse(a.approval.due_at) - Date.parse(b.approval.due_at));
  // The list is loaded again after a refusal, when there may be other open notes than before.
  const openNotes =
    (decisionDraft &&
      (entries.find(({ approval }) => approval.id === decisionDraft.entry.approval.id)
        ?.open_notes ??
        decisionDraft.entry.open_notes)) ||
    [];
  const notesConfirmed = openNotes.every(({ id }) => confirmedNotes.includes(id));
  const startDecision = (entry: ReviewInboxEntry, decision: 'APPROVED' | 'REJECTED') => {
    setDecisionDraft({ entry, decision });
    setDecisionComment('');
    setWarningsAcknowledged(false);
    setConfirmedNotes([]);
    setActionError('');
  };
  const load = useCallback(() => {
    setLoading(true);
    setLoadError('');
    Promise.all([
      api<ReviewInboxEntry[]>('/approval-requests/inbox'),
      embedded ? Promise.resolve([] as Delegation[]) : api<Delegation[]>('/approval-delegations'),
      embedded
        ? Promise.resolve([] as DelegateCandidate[])
        : api<DelegateCandidate[]>('/approval-delegations/candidates'),
    ])
      .then(([loadedEntries, loadedDelegations, loadedCandidates]) => {
        setEntries(loadedEntries);
        setDelegations(loadedDelegations);
        setCandidates(loadedCandidates);
      })
      .catch((reason) =>
        setLoadError(reason instanceof Error ? reason.message : 'Unable to load reviews')
      )
      .finally(() => setLoading(false));
  }, [embedded]);

  useEffect(() => {
    if (canReview) load();
  }, [load, canReview]);

  const decide = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!decisionDraft || !decisionComment.trim() || deciding) return;
    const { entry, decision } = decisionDraft;
    if (
      decision === 'APPROVED' &&
      entry.revision_state === 'READY_WITH_WARNINGS' &&
      !warningsAcknowledged
    )
      return;
    setDeciding(entry.approval.id);
    setActionError('');
    try {
      await api(`/approval-requests/${entry.approval.id}/decision`, 'POST', {
        decision,
        comment: decisionComment.trim(),
        warnings_acknowledged: warningsAcknowledged || decision === 'REJECTED',
        ...(decision === 'APPROVED' && { open_note_ids: confirmedNotes }),
      });
      setDecisionDraft(null);
      load();
      onChanged?.();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : 'Unable to record decision');
      load();
    } finally {
      setDeciding(null);
    }
  };

  const createDelegation = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const endsAt = new Date(String(data.get('endsAt')));
    if (Number.isNaN(endsAt.valueOf()) || delegating) return;
    const candidate = candidates.find((value) => value.id === String(data.get('delegateId')));
    if (
      !window.confirm(
        `Delegate reviews to ${candidate?.display_name ?? 'the selected reviewer'} until ${endsAt.toLocaleString()}?`
      )
    )
      return;
    setActionError('');
    setDelegating(true);
    try {
      await api('/approval-delegations', 'POST', {
        delegate_id: String(data.get('delegateId')),
        ends_at: endsAt.toISOString(),
      });
      form.reset();
      load();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : 'Unable to create delegation');
    } finally {
      setDelegating(false);
    }
  };

  const revokeDelegation = async (delegation: Delegation) => {
    if (delegating || !window.confirm('Revoke this review delegation?')) return;
    setActionError('');
    setDelegating(true);
    try {
      await api(`/approval-delegations/${delegation.id}`, 'DELETE');
      load();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : 'Unable to revoke delegation');
    } finally {
      setDelegating(false);
    }
  };

  if (!canReview) {
    return (
      <section className="page">
        <h1>Reviews</h1>
        <p className="error">Reviewer role required.</p>
      </section>
    );
  }

  const refresh = (
    <Button variant="secondary" onClick={load} disabled={loading}>
      <RefreshCw size={15} />
      Refresh
    </Button>
  );
  return (
    <section className={`page review-inbox-page${embedded ? ' review-inbox-page--embedded' : ''}`}>
      {embedded ? (
        <div className="workspace-header">
          <h2>Review</h2>
          {refresh}
        </div>
      ) : (
        <PageHeader
          title="Review inbox"
          description={
            revisionId ? (
              <span>
                Requests for this revision. <Link to="/reviews">Show all reviews</Link>
              </span>
            ) : (
              'Review the requested version before recording a decision.'
            )
          }
          actions={refresh}
        />
      )}
      {actionError && !decisionDraft && (
        <p className="error" role="alert">
          {actionError}
        </p>
      )}
      {!embedded && !loadError && (
        <details className="delegation-panel">
          <summary>
            Absence delegation {delegations.some((row) => row.is_active) && '· Active'}
          </summary>
          <form className="review-inbox-actions" onSubmit={createDelegation}>
            <select name="delegateId" aria-label="Delegate reviewer" required defaultValue="">
              <option value="" disabled>
                Select delegate
              </option>
              {candidates.map((candidate) => (
                <option key={candidate.id} value={candidate.id}>
                  {candidate.display_name} ({candidate.role})
                </option>
              ))}
            </select>
            <input name="endsAt" type="datetime-local" required aria-label="Delegation end time" />
            <button type="submit" disabled={delegating}>
              Delegate reviews
            </button>
          </form>
          {delegations
            .filter((value) => value.is_active)
            .map((delegation) => (
              <p className="muted" key={delegation.id}>
                Delegated to{' '}
                {candidates.find((value) => value.id === delegation.delegate_id)?.display_name ??
                  delegation.delegate_id}
                {' until '}
                {new Date(delegation.ends_at).toLocaleString()}
                {delegation.can_revoke && (
                  <button
                    type="button"
                    disabled={delegating}
                    onClick={() => void revokeDelegation(delegation)}
                  >
                    Revoke
                  </button>
                )}
              </p>
            ))}
        </details>
      )}
      {!embedded && !loading && !loadError && (
        <div className="list-tools">
          <ViewOptions
            label="Review filter"
            value={queue}
            onChange={setQueue}
            options={[
              { key: 'all', label: 'All requests', count: scopedEntries.length },
              {
                key: 'actionable',
                label: 'Needs decision',
                count: scopedEntries.filter(canDecideReview).length,
              },
              { key: 'overdue', label: 'Overdue', count: scopedEntries.filter(overdue).length },
            ]}
          />
          <div className="list-fields">
            <ListSearch
              label="Search reviews"
              placeholder="Search items or comments"
              value={query}
              onChange={setQuery}
            />
            <select
              aria-label="Review order"
              value={order}
              onChange={(event) => setOrder(event.target.value)}
            >
              <option value="inbox">Oldest first</option>
              <option value="due">Due date</option>
            </select>
          </div>
        </div>
      )}
      {loading ? (
        <p role="status">Loading review requests…</p>
      ) : loadError ? (
        <div className="section-error" role="alert">
          <span>{loadError}</span>
          <button type="button" onClick={load}>
            Retry
          </button>
        </div>
      ) : visibleEntries.length === 0 ? (
        <div className="list-empty">
          <h2>
            {queue !== 'all' || query.trim() ? 'No matching requests' : 'No pending reviews'}
            {revisionId ? ' for this revision' : ''}
          </h2>
          <p>
            {query.trim()
              ? 'Try another item number, name or comment.'
              : 'New revision approval requests will appear here.'}
          </p>
        </div>
      ) : (
        <div className="decision-list">
          {visibleEntries.map((entry) => {
            const request = entry.approval;
            const base =
              '/items/' +
              encodeURIComponent(entry.item_id) +
              '/revisions/' +
              encodeURIComponent(request.revision_id);
            const version = 'version=' + encodeURIComponent(request.snapshot_id);
            const canDecide = canDecideReview(entry) && !deciding;
            const late = overdue(entry);
            return (
              <article key={request.id} className="decision-card">
                <div className="decision-main">
                  <div className="decision-identity">
                    <div className="decision-title">
                      <Link to={base + '?' + version}>{entry.item_number}</Link>
                      <span>Rev {entry.revision_code}</span>
                      <span>Version {entry.snapshot_sequence}</span>
                      <StateLabel value={request.status} />
                    </div>
                    <h3>{entry.item_name}</h3>
                    {request.request_comment && <p>{request.request_comment}</p>}
                    <ApprovalViewLinks
                      revisionPath={base}
                      snapshotId={request.snapshot_id}
                      views={request.views}
                    />
                    <OpenNotesLink
                      revisionPath={base}
                      snapshotId={request.snapshot_id}
                      notes={entry.open_notes}
                    />
                  </div>
                  <div className="decision-info">
                    <span>Processing</span>
                    <strong>{readable(entry.revision_state)}</strong>
                    <span>Approvals</span>
                    <div className="approval-meter">
                      <progress
                        aria-label="Approvals"
                        value={request.approval_count}
                        max={Math.max(1, request.required_approvals)}
                      />
                      {request.approval_count}/{request.required_approvals}
                    </div>
                  </div>
                  <div className="decision-time" data-late={late}>
                    <span>
                      <Clock3 size={14} />
                      {request.status !== 'PENDING'
                        ? 'Original due date'
                        : late
                          ? 'Overdue'
                          : 'Due'}
                    </span>
                    <time dateTime={request.due_at}>{shortDate(request.due_at)}</time>
                    {request.reviewer_group_name && <small>{request.reviewer_group_name}</small>}
                  </div>
                </div>
                <footer>
                  <div className="decision-links">
                    <Link className="line-action" to={base + '?section=preview&' + version}>
                      <Box size={15} />
                      Open model
                    </Link>
                    <Link to={base + '?' + version}>Open revision</Link>
                    <Link className="line-action" to={base + '?section=versions&' + version}>
                      <GitCompare size={15} />
                      Compare versions
                    </Link>
                    <Link
                      to={base + '?section=compare&to=' + encodeURIComponent(request.revision_id)}
                    >
                      Compare revisions
                    </Link>
                  </div>
                  <div className="decision-buttons">
                    <Button
                      variant="secondary"
                      disabled={!canDecide}
                      onClick={() => startDecision(entry, 'REJECTED')}
                    >
                      <X size={15} />
                      Reject
                    </Button>
                    <Button disabled={!canDecide} onClick={() => startDecision(entry, 'APPROVED')}>
                      <Check size={15} />
                      Approve
                    </Button>
                  </div>
                </footer>
              </article>
            );
          })}
        </div>
      )}
      {decisionDraft && (
        <ActionDialog
          title={`${decisionDraft.decision === 'APPROVED' ? 'Approve' : 'Reject'} revision`}
          onClose={() => {
            if (!deciding) setDecisionDraft(null);
          }}
        >
          <form onSubmit={(event) => void decide(event)}>
            <p>
              <strong>{decisionDraft.entry.item_number}</strong> · {decisionDraft.entry.item_name} ·
              Revision {decisionDraft.entry.revision_code}
            </p>
            <p>
              Decision applies to content snapshot {decisionDraft.entry.snapshot_sequence}.{' '}
              {decisionDraft.decision === 'APPROVED'
                ? 'Approval records your review of this exact version.'
                : 'The requester will need to address your feedback.'}
            </p>
            <label className="dialog-field">
              {decisionDraft.decision === 'APPROVED' ? 'Approval evidence' : 'Required rework'}
              <textarea
                autoFocus
                required
                rows={4}
                value={decisionComment}
                onChange={(event) => setDecisionComment(event.target.value)}
              />
            </label>
            {decisionDraft.decision === 'APPROVED' &&
              decisionDraft.entry.revision_state === 'READY_WITH_WARNINGS' && (
                <label className="dialog-check">
                  <input
                    type="checkbox"
                    required
                    checked={warningsAcknowledged}
                    onChange={(event) => setWarningsAcknowledged(event.target.checked)}
                  />{' '}
                  I reviewed and accept the processing warnings.
                </label>
              )}
            {decisionDraft.decision === 'APPROVED' && (
              <OpenNotesConfirmation
                revisionPath={`/items/${encodeURIComponent(decisionDraft.entry.item_id)}/revisions/${encodeURIComponent(decisionDraft.entry.approval.revision_id)}`}
                snapshotId={decisionDraft.entry.approval.snapshot_id}
                notes={openNotes}
                confirmed={notesConfirmed}
                onChange={(value) => setConfirmedNotes(value ? openNotes.map(({ id }) => id) : [])}
              />
            )}
            {actionError && (
              <p className="error" role="alert">
                {actionError}
              </p>
            )}
            <div className="dialog-actions">
              <button type="button" onClick={() => setDecisionDraft(null)} disabled={!!deciding}>
                Cancel
              </button>
              <button
                type="submit"
                className={decisionDraft.decision === 'APPROVED' ? 'primary' : ''}
                disabled={
                  !!deciding ||
                  !decisionComment.trim() ||
                  (decisionDraft.decision === 'APPROVED' && !notesConfirmed) ||
                  (decisionDraft.decision === 'APPROVED' &&
                    decisionDraft.entry.revision_state === 'READY_WITH_WARNINGS' &&
                    !warningsAcknowledged)
                }
              >
                {deciding
                  ? 'Saving…'
                  : decisionDraft.decision === 'APPROVED'
                    ? 'Record approval'
                    : 'Record rejection'}
              </button>
            </div>
          </form>
        </ActionDialog>
      )}
    </section>
  );
}
