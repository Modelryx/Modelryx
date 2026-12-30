import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api, type Revision } from '../api';
import { Button } from '../components/Button';
import { ResourceState, useResource } from '../components/ResourceState';
import { ApprovalViewPicker } from './ApprovalViews';
import { ReleaseWarning, type ReleaseWarningData } from './ReleaseWarning';
import { RevisionImpactPanel } from './RevisionImpactPanel';
import './RevisionLifecycle.css';

type Approval = {
  id: string;
  status: string;
  snapshot_id: string;
  can_withdraw: boolean;
  request_comment: string | null;
};
type Group = { id: string; name: string; path: string; eligible_member_count: number };
type Snapshot = { id: string; sequence: number };
export type RevisionReleaseBlocker = { message: string; change_id: string | null };
export type RevisionLifecycleAction = 'approval' | 'emergency' | 'release' | 'withdraw';

export const actionLabel: Record<RevisionLifecycleAction, string> = {
  approval: 'Request approval',
  emergency: 'Emergency Review',
  release: 'Release revision',
  withdraw: 'Withdraw review request',
};

type LifecycleProps = {
  itemId: string;
  revision: Revision;
  canEdit: boolean;
  isAdmin: boolean;
  canRelease: boolean;
  releaseBlocker?: RevisionReleaseBlocker | null;
  isCreator: boolean;
};
/** Groups, with the number of their reviewers who can open this item. */
const groupsPath = (itemId: string) => `/approval-groups?item_id=${encodeURIComponent(itemId)}`;
const revisionPath = (itemId: string, revisionId: string) =>
  `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}`;

export type LifecycleChoice = { action: RevisionLifecycleAction; label: string; enabled: boolean };

/**
 * What the lifecycle allows on a revision right now: request approval, release or withdraw, each
 * enabled or not, plus a one-line review status. The revision header turns these into its
 * primary button and its More menu.
 */
export function useRevisionLifecycle({
  itemId,
  revision,
  canEdit,
  canRelease,
  releaseBlocker,
  isCreator,
}: Omit<LifecycleProps, 'isAdmin'>) {
  const path = revisionPath(itemId, revision.id);
  const approvals = useResource<Approval[]>(`${path}/approval-requests`);
  const groups = useResource<Group[]>(groupsPath(itemId));
  const versions = useResource<Snapshot[]>(
    `/item-revisions/${encodeURIComponent(revision.id)}/content-snapshots`
  );
  const pending = approvals.data?.find((entry) => entry.status === 'PENDING');
  const eligible =
    revision.lifecycle_state === 'WORKING' &&
    ['READY', 'READY_WITH_WARNINGS'].includes(revision.state);
  const unavailable =
    approvals.loading || !!approvals.error || versions.loading || !!versions.error || !eligible;
  const approved = revision.approval_status === 'APPROVED';
  const choices: LifecycleChoice[] = [];
  const add = (action: RevisionLifecycleAction, enabled: boolean) =>
    choices.push({ action, label: actionLabel[action], enabled });
  if (isCreator)
    add(
      'approval',
      canEdit && !unavailable && !pending && !approved && !groups.loading && !groups.error
    );
  if (canRelease) add('release', !unavailable && !releaseBlocker);
  if (pending?.can_withdraw) add('withdraw', true);
  const status = approvals.loading
    ? 'Loading review status…'
    : approvals.error
      ? 'Review status unavailable'
      : pending
        ? `Review pending for version ${versions.data?.find((row) => row.id === pending.snapshot_id)?.sequence ?? pending.snapshot_id}`
        : approvals.data?.length
          ? `Latest review: ${approvals.data[0].status.toLowerCase()}`
          : 'No review requested';
  const retry = () => {
    if (approvals.error) approvals.retry();
    if (versions.error) versions.retry();
    if (groups.error) groups.retry();
  };
  const failed = !!(approvals.error || versions.error || groups.error);
  return { choices, status, failed, retry, releaseBlocker };
}

export function RevisionLifecyclePanel({
  itemId,
  revision,
  canEdit,
  isAdmin,
  canRelease,
  releaseBlocker,
  isCreator,
  action,
  onChanged,
  onClose,
}: LifecycleProps & {
  action: RevisionLifecycleAction;
  onChanged: () => void;
  /** Set when the panel is shown in a dialog: Cancel and Done close it instead of navigating. */
  onClose?: () => void;
}) {
  const path = revisionPath(itemId, revision.id);
  const approvals = useResource<Approval[]>(`${path}/approval-requests`);
  const groups = useResource<Group[]>(action === 'approval' ? groupsPath(itemId) : null);
  const versions = useResource<Snapshot[]>(
    `/item-revisions/${encodeURIComponent(revision.id)}/content-snapshots`
  );
  // Read again here: components may have changed since the page was opened.
  const release = useResource<{ release_warning?: ReleaseWarningData | null }>(
    action === 'release' ? `${path}/action-availability` : null
  );
  const [group, setGroup] = useState('');
  const [comment, setComment] = useState('');
  const [incident, setIncident] = useState('');
  const [viewIds, setViewIds] = useState<string[]>([]);
  const [refusals, setRefusals] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [completed, setCompleted] = useState(false);
  const pending = approvals.data?.find((entry) => entry.status === 'PENDING');
  const current = versions.data?.reduce<Snapshot | undefined>(
    (latest, row) => (!latest || row.sequence > latest.sequence ? row : latest),
    undefined
  );
  const eligible =
    revision.lifecycle_state === 'WORKING' &&
    ['READY', 'READY_WITH_WARNINGS'].includes(revision.state);
  const permitted =
    action === 'withdraw'
      ? !!pending?.can_withdraw
      : action === 'emergency'
        ? canEdit && isAdmin && eligible && !pending && revision.approval_status !== 'APPROVED'
        : action === 'approval'
          ? isCreator && canEdit && eligible && !pending && revision.approval_status !== 'APPROVED'
          : canRelease && eligible && !releaseBlocker;
  const ready =
    !approvals.loading &&
    !approvals.error &&
    !versions.loading &&
    !versions.error &&
    (action !== 'approval' || (!groups.loading && !groups.error)) &&
    (action !== 'release' || (!release.loading && !release.error));

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || completed || !ready || !permitted || (action !== 'withdraw' && !current)) return;
    let endpoint = '';
    let body: unknown;
    if (action === 'approval') {
      endpoint = `${path}/approval-requests`;
      body = {
        comment: comment.trim() || null,
        reviewer_group_id: group || null,
        expected_snapshot_id: current?.id,
        view_ids: viewIds,
      };
    }
    if (action === 'emergency') {
      if (!incident.trim() || !comment.trim()) return;
      endpoint = `${path}/approval-requests`;
      body = {
        comment: comment.trim(),
        emergency: true,
        incident_reference: incident.trim(),
        expected_snapshot_id: current?.id,
        view_ids: viewIds,
      };
    }
    if (action === 'release') {
      endpoint = `${path}/release`;
      body = { expected_snapshot_id: current?.id };
    }
    if (action === 'withdraw')
      endpoint = `/approval-requests/${encodeURIComponent(pending!.id)}/withdraw`;
    setBusy(true);
    setError('');
    try {
      await api(endpoint, 'POST', body);
      setCompleted(true);
      approvals.retry();
      versions.retry();
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update revision lifecycle');
      setRefusals((count) => count + 1);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="lifecycle-action-page" aria-labelledby="lifecycle-action-title">
      <header>
        <span>Revision action</span>
        <h2 id="lifecycle-action-title">{actionLabel[action]}</h2>
        <p>
          Revision {revision.revision_code} · {revision.state.replaceAll('_', ' ')}
        </p>
      </header>
      <ResourceState state={approvals} />
      <ResourceState state={versions} />
      {action === 'approval' && <ResourceState state={groups} />}
      {action === 'release' && <ResourceState state={release} />}
      {completed ? (
        <div className="lifecycle-action-result" role="status">
          <strong>
            {action === 'release'
              ? 'Revision released.'
              : action === 'withdraw'
                ? 'Review request withdrawn.'
                : 'Review request submitted.'}
          </strong>
          <p>The revision status and review history have been refreshed.</p>
          {onClose ? (
            <Button variant="secondary" onClick={onClose}>
              Done
            </Button>
          ) : (
            <Link to={path}>Return to overview</Link>
          )}
        </div>
      ) : (
        <form className="lifecycle-action-form" onSubmit={(event) => void submit(event)}>
          <div className="lifecycle-action-context">
            <span>Current content version</span>
            <strong>{current ? `Version ${current.sequence}` : 'Unavailable'}</strong>
          </div>
          {action !== 'withdraw' && current && (
            <RevisionImpactPanel itemId={itemId} revisionId={revision.id} snapshotId={current.id} />
          )}
          {action === 'approval' && (
            <>
              <p>
                The request is tied to the current content version. Reviewers will assess this exact
                version.
              </p>
              <label className="dialog-field">
                Reviewer group
                <select value={group} onChange={(event) => setGroup(event.target.value)}>
                  <option value="">Any eligible reviewer</option>
                  {groups.data?.map((entry) => (
                    <option
                      key={entry.id}
                      value={entry.id}
                      disabled={entry.eligible_member_count === 0}
                    >
                      {entry.path} ({entry.eligible_member_count} reviewer
                      {entry.eligible_member_count === 1 ? '' : 's'})
                    </option>
                  ))}
                </select>
              </label>
              <label className="dialog-field">
                What should reviewers verify?
                <textarea
                  rows={4}
                  value={comment}
                  onChange={(event) => setComment(event.target.value)}
                />
              </label>
            </>
          )}
          {action === 'emergency' && (
            <>
              <p>
                Emergency review requires an incident or change reference and a reason for the
                urgency. The request applies to the current content version.
              </p>
              <label className="dialog-field">
                Incident or change reference
                <input
                  required
                  value={incident}
                  onChange={(event) => setIncident(event.target.value)}
                />
              </label>
              <label className="dialog-field">
                Reason for emergency review
                <textarea
                  required
                  rows={4}
                  value={comment}
                  onChange={(event) => setComment(event.target.value)}
                />
              </label>
            </>
          )}
          {(action === 'approval' || action === 'emergency') && current && (
            <ApprovalViewPicker
              // Loads the views again after a refusal, as one of them may be gone.
              key={refusals}
              revisionPath={path}
              revisionId={revision.id}
              snapshotId={current.id}
              chosen={viewIds}
              onChange={setViewIds}
            />
          )}
          {action === 'release' && (
            <>
              <p>
                Release is a controlled lifecycle transition. The server verifies approval,
                permissions, and the current revision state before applying it.
              </p>
              <ReleaseWarning warning={release.data?.release_warning} />
            </>
          )}
          {action === 'withdraw' && (
            <p>
              Withdraw the pending review for version{' '}
              {versions.data?.find((row) => row.id === pending?.snapshot_id)?.sequence ??
                pending?.snapshot_id ??
                '—'}
              . Reviewers will no longer be able to decide this request.
            </p>
          )}
          {ready && !permitted && (
            <p className="lifecycle-action-unavailable" role="status">
              {action === 'release' && releaseBlocker ? (
                <>
                  {releaseBlocker.message}.{' '}
                  {releaseBlocker.change_id && (
                    <Link
                      to={`/engineering-changes/${encodeURIComponent(releaseBlocker.change_id)}`}
                    >
                      Open change order
                    </Link>
                  )}
                </>
              ) : (
                'This action is unavailable for the current revision state, review status, or your permissions.'
              )}
            </p>
          )}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            {onClose ? (
              <Button variant="secondary" onClick={onClose}>
                Cancel
              </Button>
            ) : (
              <Link className="button button--secondary button-link" to={path}>
                Cancel
              </Link>
            )}
            <Button
              type="submit"
              disabled={
                busy ||
                !ready ||
                !permitted ||
                (action !== 'withdraw' && !current) ||
                (action === 'emergency' && (!incident.trim() || !comment.trim()))
              }
            >
              {busy
                ? 'Saving…'
                : action === 'emergency'
                  ? 'Request emergency review'
                  : actionLabel[action]}
            </Button>
          </div>
        </form>
      )}
    </section>
  );
}
