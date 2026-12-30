import { lazy, Suspense, useState, type FormEvent } from 'react';
import { PageHeader } from '../components/PageHeader';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { Button } from '../components/Button';
import { ResourceState, useResource } from '../components/ResourceState';
import { randomUUID } from '../uuid';
import { api, type Item } from '../workflow-api';
import { ReleaseWarning, type ReleaseWarningData } from './ReleaseWarning';
import './EngineeringChanges.css';

const endpoint = '/engineering-changes';
const SavedComparison = lazy(() =>
  import('./Comparison').then((module) => ({ default: module.SavedRevisionComparison }))
);
const ComparisonPreview = lazy(() =>
  import('./Comparison').then((module) => ({ default: module.SavedComparisonPreview }))
);
type Assignee = { id: string; display_name: string };
type Revision = { id: string; revision_code: string; lifecycle_state: string };
type TargetDraft = {
  item_id: string;
  item_label: string;
  before_revision_id: string;
  after_revision_id: string;
  baseline_override_reason: string;
  impact: string;
};
type Target = {
  item_id: string;
  item_number: string;
  item_name: string;
  before_revision_code: string | null;
  before_revision_id: string | null;
  before_snapshot_id: string | null;
  after_revision_id: string;
  after_revision_code: string;
  after_snapshot_id: string | null;
  comparison_id: string | null;
  validation: { status: string; report_hash: string } | null;
  approval_status: string | null;
  snapshot_changed: boolean;
  baseline_override_reason: string | null;
  production_baseline: {
    revision_id: string;
    revision_code: string;
    snapshot_id: string | null;
  } | null;
  released_parents: {
    item_id: string;
    item_number: string;
    revision_id: string;
    revision_code: string;
    total_quantity: number;
    snapshot_id?: string | null;
  }[];
  impact_warnings: string[];
  impact: string;
};
type TaskDraft = { id?: string; title: string; assignee_id: string; due_on: string | null };
type Task = TaskDraft & {
  id: string;
  assignee_name: string;
  completed_at: string | null;
  can_complete: boolean;
};
type Priority = 'LOW' | 'NORMAL' | 'HIGH' | 'URGENT';
type ChangeSummary = {
  id: string;
  number: string;
  title: string;
  status: 'DRAFT' | 'IN_REVIEW' | 'RELEASED' | 'CLOSED' | 'CANCELLED';
  owner_id: string;
  priority: Priority;
  effective_on: string | null;
};
type Change = ChangeSummary & {
  reason: string;
  owner_name: string;
  effectivity_note: string | null;
  stock_disposition: string | null;
  verification_note: string | null;
  revisions: Target[];
  tasks: Task[];
  can_manage: boolean;
  can_release: boolean;
  release_blocker: string | null;
  release_blocker_source?: {
    section: 'package' | 'tasks' | 'revisions';
    revision_id: string | null;
  } | null;
  release_warning?: ReleaseWarningData | null;
  can_review_package: boolean;
  package_review: {
    submission_id: string;
    status: 'PENDING' | 'APPROVED' | 'REJECTED';
    decided_by_name: string | null;
    note: string | null;
  } | null;
};

const displayStatus = (value: string) => value.toLowerCase().replaceAll('_', ' ');
const changePath = (id: string) => endpoint + '/' + encodeURIComponent(id);

function revisionPath(
  itemId: string,
  revisionId: string,
  snapshotId?: string | null,
  section?: string
) {
  const path = `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}`;
  const params = new URLSearchParams();
  if (snapshotId) params.set('version', snapshotId);
  if (section) params.set('section', section);
  return params.size ? `${path}?${params}` : path;
}

const changeRevisionAnchor = (revisionId: string) => `change-revision-${revisionId}`;

function ReleasedAssemblyLink({ parent }: { parent: Target['released_parents'][number] }) {
  return (
    <>
      <Link to={revisionPath(parent.item_id, parent.revision_id, parent.snapshot_id, 'structure')}>
        {parent.item_number} · Revision {parent.revision_code}
      </Link>{' '}
      · Quantity {parent.total_quantity}
      {!parent.snapshot_id && ' · Snapshot unavailable'}
    </>
  );
}

function AffectedItem({
  target,
  onChange,
  remove,
}: {
  target: TargetDraft;
  onChange: (value: TargetDraft) => void;
  remove: () => void;
}) {
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<Item[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const revisions = useResource<Revision[]>(
    target.item_id ? `/items/${encodeURIComponent(target.item_id)}/revisions` : null
  );
  const released = revisions.data?.find((row) => row.lifecycle_state === 'RELEASED');
  const overridesBaseline = Boolean(
    released && target.before_revision_id && target.before_revision_id !== released.id
  );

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
    <fieldset className="change-order-entry">
      <legend>{target.item_label || 'Affected item'}</legend>
      <div className="change-order-actions">
        <label>
          Find item by number or name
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
        <button type="button" onClick={remove}>
          Remove item
        </button>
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
                onChange({
                  ...target,
                  item_id: item.id,
                  item_label: `${item.item_number} · ${item.name}`,
                  before_revision_id: '',
                  after_revision_id: '',
                  baseline_override_reason: '',
                });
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
      {target.item_id && (
        <>
          <ResourceState state={revisions} />
          <div className="change-order-grid">
            <label>
              Before revision
              <select
                value={target.before_revision_id}
                onChange={(event) => {
                  onChange({ ...target, before_revision_id: event.target.value });
                }}
              >
                <option value="">
                  {released ? `Released revision ${released.revision_code} (default)` : 'Automatic'}
                </option>
                {(revisions.data ?? [])
                  .filter((row) => row.id !== target.after_revision_id)
                  .map((row) => (
                    <option key={row.id} value={row.id}>
                      {row.revision_code} · {displayStatus(row.lifecycle_state)}
                    </option>
                  ))}
              </select>
            </label>
            <label>
              Resulting revision
              <select
                required
                value={target.after_revision_id}
                onChange={(event) => {
                  onChange({ ...target, after_revision_id: event.target.value });
                }}
              >
                <option value="">Choose a working revision</option>
                {(revisions.data ?? [])
                  .filter(
                    (row) =>
                      row.lifecycle_state === 'WORKING' && row.id !== target.before_revision_id
                  )
                  .map((row) => (
                    <option key={row.id} value={row.id}>
                      {row.revision_code}
                    </option>
                  ))}
              </select>
            </label>
          </div>
          {overridesBaseline && (
            <label>
              Reason for using a different comparison baseline
              <textarea
                required
                maxLength={4000}
                value={target.baseline_override_reason}
                onChange={(event) =>
                  onChange({ ...target, baseline_override_reason: event.target.value })
                }
              />
            </label>
          )}
          <label>
            Impact and disposition
            <textarea
              required
              maxLength={4000}
              value={target.impact}
              onChange={(event) => {
                onChange({ ...target, impact: event.target.value });
              }}
            />
          </label>
        </>
      )}
    </fieldset>
  );
}

function ChangeForm({
  change,
  saved,
  cancel,
}: {
  change?: Change;
  saved: (change: Change) => void;
  cancel: () => void;
}) {
  const assignees = useResource<Assignee[]>(endpoint + '/assignees');
  const [title, setTitle] = useState(change?.title ?? '');
  const [reason, setReason] = useState(change?.reason ?? '');
  const [priority, setPriority] = useState<Priority>(change?.priority ?? 'NORMAL');
  const [owner, setOwner] = useState(change?.owner_id ?? '');
  const [effective, setEffective] = useState(change?.effective_on ?? '');
  const [effectivity, setEffectivity] = useState(change?.effectivity_note ?? '');
  const [disposition, setDisposition] = useState(change?.stock_disposition ?? '');
  const [targets, setTargets] = useState(
    (change?.revisions ?? []).map((row) => ({
      key: row.item_id,
      item_id: row.item_id,
      item_label: `${row.item_number} · ${row.item_name}`,
      before_revision_id: row.before_revision_id ?? '',
      after_revision_id: row.after_revision_id,
      baseline_override_reason: row.baseline_override_reason ?? '',
      impact: row.impact,
    }))
  );
  const [tasks, setTasks] = useState<(TaskDraft & { key: string })[]>(
    (change?.tasks ?? []).map(({ id, title, assignee_id, due_on }) => ({
      key: id,
      id,
      title,
      assignee_id,
      due_on,
    }))
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      saved(
        await api<Change>(change ? changePath(change.id) : endpoint, change ? 'PUT' : 'POST', {
          title,
          reason,
          priority,
          owner_id: owner || null,
          effective_on: effective || null,
          effectivity_note: effectivity.trim() || null,
          stock_disposition: disposition.trim() || null,
          revisions: targets.map((row) => ({
            item_id: row.item_id,
            before_revision_id: row.before_revision_id || null,
            after_revision_id: row.after_revision_id,
            baseline_override_reason: row.before_revision_id
              ? row.baseline_override_reason.trim() || null
              : null,
            impact: row.impact,
          })),
          tasks: tasks.map(({ id, title, assignee_id, due_on }) => ({
            id,
            title,
            assignee_id,
            due_on,
          })),
        })
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to save the change');
    } finally {
      setBusy(false);
    }
  };

  const updateTask = (key: string, patch: Partial<TaskDraft>) =>
    setTasks((rows) => rows.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  return (
    <form className="change-order-form" onSubmit={(event) => void save(event)}>
      <ResourceState state={assignees} />
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <label>
        Title
        <input
          required
          maxLength={200}
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
      </label>
      <label>
        Reason
        <textarea
          required
          maxLength={4000}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
        />
      </label>
      <div className="change-order-grid">
        <label>
          Priority
          <select
            value={priority}
            onChange={(event) => setPriority(event.target.value as Priority)}
          >
            <option value="LOW">Low</option>
            <option value="NORMAL">Normal</option>
            <option value="HIGH">High</option>
            <option value="URGENT">Urgent</option>
          </select>
        </label>
        <label>
          Owner
          <select value={owner} onChange={(event) => setOwner(event.target.value)}>
            <option value="">Requester</option>
            {assignees.data?.map((user) => (
              <option key={user.id} value={user.id}>
                {user.display_name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Effective date
          <input
            type="date"
            value={effective}
            onChange={(event) => setEffective(event.target.value)}
          />
        </label>
      </div>
      <div className="change-order-grid">
        <label>
          Effectivity details
          <textarea
            maxLength={4000}
            value={effectivity}
            onChange={(event) => setEffectivity(event.target.value)}
          />
        </label>
        <label>
          Superseded stock disposition
          <textarea
            maxLength={4000}
            value={disposition}
            onChange={(event) => setDisposition(event.target.value)}
          />
        </label>
      </div>
      <h2>Affected revisions</h2>
      {targets.map((row) => (
        <AffectedItem
          key={row.key}
          target={row}
          onChange={(value) =>
            setTargets((rows) =>
              rows.map((entry) => (entry.key === row.key ? { ...value, key: row.key } : entry))
            )
          }
          remove={() => setTargets((rows) => rows.filter((entry) => entry.key !== row.key))}
        />
      ))}
      <button
        type="button"
        disabled={targets.length >= 32}
        onClick={() =>
          setTargets((rows) => [
            ...rows,
            {
              key: randomUUID(),
              item_id: '',
              item_label: '',
              before_revision_id: '',
              after_revision_id: '',
              baseline_override_reason: '',
              impact: '',
            },
          ])
        }
      >
        Add affected item
      </button>
      <h2>Implementation tasks</h2>
      {tasks.map((row) => (
        <fieldset key={row.key} className="change-order-entry">
          <legend>Implementation task</legend>
          <label>
            Task
            <input
              required
              value={row.title}
              maxLength={200}
              onChange={(event) => updateTask(row.key, { title: event.target.value })}
            />
          </label>
          <div className="change-order-grid">
            <label>
              Assignee
              <select
                required
                value={row.assignee_id}
                onChange={(event) => updateTask(row.key, { assignee_id: event.target.value })}
              >
                <option value="">Choose assignee</option>
                {assignees.data?.map((user) => (
                  <option key={user.id} value={user.id}>
                    {user.display_name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Due date
              <input
                type="date"
                value={row.due_on ?? ''}
                onChange={(event) => updateTask(row.key, { due_on: event.target.value || null })}
              />
            </label>
          </div>
          <button
            type="button"
            onClick={() => setTasks((rows) => rows.filter((task) => task.key !== row.key))}
          >
            Remove task
          </button>
        </fieldset>
      ))}
      <button
        type="button"
        disabled={tasks.length >= 50 || !assignees.data}
        onClick={() =>
          setTasks((rows) => [
            ...rows,
            { key: randomUUID(), title: '', assignee_id: '', due_on: null },
          ])
        }
      >
        Add task
      </button>
      <div className="change-order-actions">
        <button
          type="submit"
          className="primary-button"
          disabled={busy || targets.some((row) => !row.after_revision_id)}
        >
          Save draft
        </button>
        <button type="button" onClick={cancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function ChangeReview({
  change,
  busy,
  refresh,
}: {
  change: Change;
  busy: boolean;
  refresh: () => Promise<string | null>;
}) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [previewId, setPreviewId] = useState<string | null>(null);
  const review = async () => {
    setLoading(true);
    setOpen(false);
    setError('');
    try {
      const failure = await refresh();
      if (failure) setError(failure);
      else setOpen(true);
    } finally {
      setLoading(false);
    }
  };
  const assemblies = new Set(
    change.revisions.flatMap((revision) =>
      revision.released_parents.map((parent) => parent.revision_id)
    )
  );
  const outstanding = change.tasks.filter((task) => !task.completed_at).length;
  const blocker = change.release_blocker_source;
  const blockerTarget = blocker?.revision_id
    ? changeRevisionAnchor(blocker.revision_id)
    : `change-${blocker?.section ?? 'package'}`;

  return (
    <section className="change-review-panel" aria-labelledby="change-review-title">
      <div className="change-order-heading">
        <div>
          <h2 id="change-review-title">Ask Modelryx</h2>
          <p>Review revision changes, released assembly impact, and release status.</p>
        </div>
        <div className="change-order-actions">
          <Button
            disabled={busy || loading}
            aria-expanded={open}
            aria-controls="change-review-answer"
            onClick={() => void review()}
          >
            {open ? 'Refresh review' : 'Review this change'}
          </Button>
          {open && (
            <Button variant="secondary" onClick={() => setOpen(false)}>
              Hide review
            </Button>
          )}
        </div>
      </div>
      {loading && <p role="status">Checking the change package…</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div id="change-review-answer" hidden={!open}>
        {open && (
          <div className="change-review-answer">
            <section aria-label="Release readiness">
              <h3>Release readiness</h3>
              {change.status === 'DRAFT' ? (
                <p>
                  Submit the draft to start package review and capture released assembly impact.
                </p>
              ) : change.status !== 'IN_REVIEW' ? (
                <p>Change status · {displayStatus(change.status)}</p>
              ) : !change.can_release ? (
                <p>
                  Release readiness is available to users with permission to release this change.
                </p>
              ) : change.release_blocker ? (
                <p>
                  <strong>First blocker</strong> · {change.release_blocker}{' '}
                  {blocker && <a href={`#${blockerTarget}`}>Open blocker source</a>}
                </p>
              ) : (
                <p>No release blocker reported.</p>
              )}
              {change.package_review && (
                <p>
                  <a href="#change-package">Package review</a> ·{' '}
                  {displayStatus(change.package_review.status)}
                </p>
              )}
              <p>
                <a href="#change-tasks">Implementation tasks</a> · {outstanding} remaining
              </p>
            </section>
            <section aria-label="Revision changes and impact">
              <h3>Revision changes and impact</h3>
              {change.package_review && (
                <p>
                  {assemblies.size} readable released{' '}
                  {assemblies.size === 1 ? 'assembly' : 'assemblies'} in the submitted impact
                  record.
                </p>
              )}
              {change.revisions.length === 0 && <p>No affected revisions recorded.</p>}
              <ul className="change-order-records">
                {change.revisions.map((row) => (
                  <li key={row.item_id}>
                    <strong>
                      {row.item_number} · {row.item_name}
                    </strong>
                    <div className="change-order-actions">
                      {row.before_revision_id && (
                        <Link
                          to={revisionPath(
                            row.item_id,
                            row.before_revision_id,
                            row.before_snapshot_id
                          )}
                        >
                          Before · {row.before_revision_code}
                        </Link>
                      )}
                      <Link
                        to={revisionPath(row.item_id, row.after_revision_id, row.after_snapshot_id)}
                      >
                        Result · {row.after_revision_code}
                      </Link>
                      {row.comparison_id && (
                        <>
                          <Button
                            variant="secondary"
                            aria-expanded={previewId === row.comparison_id}
                            onClick={() =>
                              setPreviewId((active) =>
                                active === row.comparison_id ? null : row.comparison_id
                              )
                            }
                          >
                            Preview differences
                          </Button>
                          <Link
                            to={`/items/${encodeURIComponent(row.item_id)}/compare?${new URLSearchParams({ comparison: row.comparison_id })}`}
                          >
                            Open saved comparison
                          </Link>
                        </>
                      )}
                    </div>
                    {row.comparison_id && previewId === row.comparison_id && (
                      <Suspense fallback={<p role="status">Loading comparison…</p>}>
                        <ComparisonPreview key={row.comparison_id} id={row.comparison_id} />
                      </Suspense>
                    )}
                    <p>{row.impact}</p>
                    {row.snapshot_changed && <p>Content changed since submission.</p>}
                    {row.baseline_override_reason && (
                      <p>
                        The comparison uses an alternate baseline. Impact uses the production
                        baseline.
                      </p>
                    )}
                    {change.package_review && !row.production_baseline && (
                      <p>No production baseline was recorded for this item.</p>
                    )}
                    {row.released_parents.length > 0 && (
                      <ul className="change-review-assemblies">
                        {row.released_parents.slice(0, 3).map((parent) => (
                          <li key={parent.revision_id}>
                            <ReleasedAssemblyLink parent={parent} />
                          </li>
                        ))}
                      </ul>
                    )}
                    {row.impact_warnings.map((warning) => (
                      <p key={warning}>{warning}</p>
                    ))}
                    <a href={`#${changeRevisionAnchor(row.after_revision_id)}`}>
                      Open {row.item_number} evidence
                    </a>
                  </li>
                ))}
              </ul>
            </section>
          </div>
        )}
      </div>
    </section>
  );
}

function ChangeDetails({ id }: { id: string }) {
  const resource = useResource<Change>(changePath(id));
  const [saved, setSaved] = useState<Change>();
  const [openComparison, setOpenComparison] = useState<string>();
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [reviewNote, setReviewNote] = useState('');
  const [error, setError] = useState('');
  const change = saved ?? resource.data;
  if (!change) return <ResourceState state={resource} />;
  const packageReview = change.package_review;
  if (editing)
    return (
      <>
        <h1>Edit {change.number}</h1>
        <ChangeForm
          change={change}
          saved={(value) => {
            setSaved(value);
            setEditing(false);
          }}
          cancel={() => setEditing(false)}
        />
      </>
    );

  const run = async (action?: string, body?: unknown) => {
    setBusy(true);
    setError('');
    try {
      setSaved(
        await (action
          ? api<Change>(`${changePath(change.id)}/${action}`, 'POST', body)
          : api<Change>(changePath(change.id)))
      );
      if (action === 'package-review') setReviewNote('');
      return null;
    } catch (reason) {
      return reason instanceof Error ? reason.message : 'Unable to update the change';
    } finally {
      setBusy(false);
    }
  };
  const handleAction = async (action?: string, body?: unknown) => {
    const failure = await run(action, body);
    if (failure) setError(failure);
  };

  return (
    <>
      <header className="change-order-heading">
        <div>
          <p className="eyebrow">{change.number}</p>
          <h1>{change.title}</h1>
        </div>
        <span className="status-badge">{displayStatus(change.status)}</span>
      </header>
      <p>{change.reason}</p>
      <p>
        Owner · {change.owner_name} · {displayStatus(change.priority)} priority
      </p>
      {(change.effective_on || change.effectivity_note || change.stock_disposition) && (
        <dl>
          {change.effective_on && (
            <>
              <dt>Effective date</dt>
              <dd>{change.effective_on}</dd>
            </>
          )}
          {change.effectivity_note && (
            <>
              <dt>Effectivity</dt>
              <dd>{change.effectivity_note}</dd>
            </>
          )}
          {change.stock_disposition && (
            <>
              <dt>Stock disposition</dt>
              <dd>{change.stock_disposition}</dd>
            </>
          )}
        </dl>
      )}
      <ChangeReview change={change} busy={busy} refresh={run} />
      <section className="item-revision-panel" id="change-revisions" tabIndex={-1}>
        <h2>Affected revisions</h2>
        {change.revisions.length === 0 && <p>Add an affected item in the draft.</p>}
        <ul className="change-order-records">
          {change.revisions.map((row) => (
            <li key={row.item_id} id={changeRevisionAnchor(row.after_revision_id)} tabIndex={-1}>
              <strong>
                {row.item_number} · {row.item_name}
              </strong>
              <p>{row.impact}</p>
              {row.production_baseline && (
                <p>
                  Production baseline ·{' '}
                  <Link
                    to={revisionPath(
                      row.item_id,
                      row.production_baseline.revision_id,
                      row.production_baseline.snapshot_id
                    )}
                  >
                    {row.production_baseline.revision_code}
                  </Link>
                </p>
              )}
              {row.baseline_override_reason && (
                <p>Comparison override · {row.baseline_override_reason}</p>
              )}
              <div className="change-order-actions">
                {row.before_revision_id && (
                  <Link
                    to={revisionPath(row.item_id, row.before_revision_id, row.before_snapshot_id)}
                  >
                    Before · {row.before_revision_code}
                  </Link>
                )}
                <Link to={revisionPath(row.item_id, row.after_revision_id, row.after_snapshot_id)}>
                  Result · {row.after_revision_code}
                </Link>
                {row.comparison_id ? (
                  <button
                    type="button"
                    aria-expanded={openComparison === row.comparison_id}
                    onClick={() =>
                      setOpenComparison(
                        openComparison === row.comparison_id
                          ? undefined
                          : (row.comparison_id ?? undefined)
                      )
                    }
                  >
                    Saved comparison
                  </button>
                ) : (
                  row.before_revision_id && (
                    <Link
                      to={`/items/${row.item_id}/compare?${new URLSearchParams({ from: row.before_revision_id, to: row.after_revision_id })}`}
                    >
                      Compare revisions
                    </Link>
                  )
                )}
                <Link to={revisionPath(row.item_id, row.after_revision_id, null, 'approval')}>
                  Revision review
                </Link>
                <span>
                  {row.snapshot_changed
                    ? 'Content changed since submission'
                    : displayStatus(row.approval_status ?? 'REVIEW_REQUIRED')}
                </span>
              </div>
              {row.validation && (
                <p>Check-in validation · {displayStatus(row.validation.status)}</p>
              )}
              {packageReview && row.production_baseline && (
                <details>
                  <summary>Released assemblies affected ({row.released_parents.length})</summary>
                  {row.released_parents.length === 0 && (
                    <p>No readable released assemblies recorded.</p>
                  )}
                  <ul>
                    {row.released_parents.map((parent) => (
                      <li key={parent.revision_id}>
                        <ReleasedAssemblyLink parent={parent} />
                      </li>
                    ))}
                  </ul>
                  {row.impact_warnings.map((warning) => (
                    <p key={warning}>{warning}</p>
                  ))}
                </details>
              )}
              {row.comparison_id && openComparison === row.comparison_id && (
                <Suspense fallback={<p role="status">Loading comparison…</p>}>
                  <SavedComparison id={row.comparison_id} />
                </Suspense>
              )}
            </li>
          ))}
        </ul>
      </section>
      {(packageReview || change.status === 'IN_REVIEW') && (
        <section className="item-revision-panel" id="change-package" tabIndex={-1}>
          <h2>Change package review</h2>
          {packageReview ? (
            <>
              <p>
                {displayStatus(packageReview.status)}
                {packageReview.decided_by_name && ` · ${packageReview.decided_by_name}`}
              </p>
              {packageReview.note && <p>{packageReview.note}</p>}
              {change.can_review_package && (
                <div className="change-order-form">
                  <label>
                    Review note
                    <textarea
                      maxLength={4000}
                      value={reviewNote}
                      onChange={(event) => setReviewNote(event.target.value)}
                    />
                  </label>
                  <div className="change-order-actions">
                    {(['APPROVED', 'REJECTED'] as const).map((decision) => (
                      <button
                        type="button"
                        key={decision}
                        disabled={busy || !reviewNote.trim()}
                        onClick={() =>
                          void handleAction('package-review', {
                            submission_id: packageReview.submission_id,
                            decision,
                            note: reviewNote,
                          })
                        }
                      >
                        {decision === 'APPROVED' ? 'Approve package' : 'Reject package'}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : (
            <p>Return this change to draft and submit it for package review.</p>
          )}
        </section>
      )}
      <section className="item-revision-panel" id="change-tasks" tabIndex={-1}>
        <h2>Implementation tasks</h2>
        {change.tasks.length === 0 && <p>No implementation tasks.</p>}
        <ul className="change-order-records">
          {change.tasks.map((task) => (
            <li key={task.id}>
              <strong>{task.title}</strong>
              <p>
                {task.assignee_name}
                {task.due_on ? ` · Due ${task.due_on}` : ''}
              </p>
              {task.completed_at ? (
                <span>Complete</span>
              ) : (
                task.can_complete &&
                ['DRAFT', 'IN_REVIEW'].includes(change.status) && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleAction(`tasks/${task.id}/complete`)}
                  >
                    Mark complete
                  </button>
                )
              )}
            </li>
          ))}
        </ul>
      </section>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {change.status === 'IN_REVIEW' && <ReleaseWarning warning={change.release_warning} />}
      {change.status === 'IN_REVIEW' && change.release_blocker && (
        <div className="change-order-actions">
          <span role="status">Release blocked · {change.release_blocker}</span>
          <button type="button" disabled={busy} onClick={() => void handleAction()}>
            Refresh release status
          </button>
        </div>
      )}
      <div className="change-order-actions">
        {change.status === 'DRAFT' && change.can_manage && (
          <>
            <button type="button" onClick={() => setEditing(true)}>
              Edit draft
            </button>
            <button
              type="button"
              className="primary-button"
              disabled={busy || !change.revisions.length}
              onClick={() => void handleAction('submit')}
            >
              Submit for review
            </button>
          </>
        )}
        {change.status === 'IN_REVIEW' && (
          <>
            {change.can_manage && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleAction('return-to-draft')}
              >
                Return to draft
              </button>
            )}
            {change.can_release && (
              <button
                type="button"
                className="primary-button"
                disabled={
                  busy || Boolean(change.release_blocker) || packageReview?.status !== 'APPROVED'
                }
                onClick={() => void handleAction('release')}
              >
                Release change
              </button>
            )}
          </>
        )}
        {change.can_manage && ['DRAFT', 'IN_REVIEW'].includes(change.status) && (
          <button type="button" disabled={busy} onClick={() => void handleAction('cancel')}>
            Cancel change
          </button>
        )}
      </div>
      {change.status === 'RELEASED' && change.can_manage && (
        <form
          className="change-order-form"
          onSubmit={(event) => {
            event.preventDefault();
            void handleAction('close', { note });
          }}
        >
          <label>
            Implementation verification
            <textarea
              required
              maxLength={4000}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          <button type="submit" className="primary-button" disabled={busy || !note.trim()}>
            Close change
          </button>
        </form>
      )}
      {change.verification_note && (
        <p>
          <strong>Verification</strong> {change.verification_note}
        </p>
      )}
    </>
  );
}

function ChangeList() {
  const [status, setStatus] = useState('');
  const [offset, setOffset] = useState(0);
  const resource = useResource<ChangeSummary[]>(
    `${endpoint}?${new URLSearchParams({ ...(status ? { status } : {}), offset: String(offset) })}`
  );
  return (
    <>
      <PageHeader
        title="Engineering changes"
        description="Change orders that group revisions for review and release."
        actions={
          <Link to={endpoint + '/new'} className="button button--primary button-link">
            New change
          </Link>
        }
      />
      <label className="change-order-filter">
        Status
        <select
          value={status}
          onChange={(event) => {
            setStatus(event.target.value);
            setOffset(0);
          }}
        >
          <option value="">All</option>
          {['DRAFT', 'IN_REVIEW', 'RELEASED', 'CLOSED', 'CANCELLED'].map((value) => (
            <option value={value} key={value}>
              {displayStatus(value)}
            </option>
          ))}
        </select>
      </label>
      <ResourceState state={resource} />
      {resource.data?.length === 0 && <p>No changes on this page.</p>}
      <ul className="change-order-records">
        {resource.data?.map((change) => (
          <li key={change.id}>
            <Link to={changePath(change.id)}>
              {change.number} · {change.title}
            </Link>
            <span>
              {displayStatus(change.status)} · {displayStatus(change.priority)} priority
            </span>
          </li>
        ))}
      </ul>
      <div className="change-order-actions">
        <Button
          variant="secondary"
          disabled={offset === 0 || resource.loading}
          onClick={() => setOffset(offset - 50)}
        >
          Previous page
        </Button>
        <Button
          variant="secondary"
          disabled={(resource.data?.length ?? 0) < 50 || resource.loading}
          onClick={() => setOffset(offset + 50)}
        >
          Next page
        </Button>
      </div>
    </>
  );
}

export function EngineeringChangesPage({ create = false }: { create?: boolean }) {
  const { changeId } = useParams();
  const navigate = useNavigate();
  return (
    <section className="page change-order-page">
      {(create || changeId) && <Link to={endpoint}>Engineering changes</Link>}
      {create ? (
        <>
          <h1>New engineering change</h1>
          <ChangeForm
            saved={(change) => navigate(changePath(change.id))}
            cancel={() => navigate(endpoint)}
          />
        </>
      ) : changeId ? (
        <ChangeDetails key={changeId} id={changeId} />
      ) : (
        <ChangeList />
      )}
    </section>
  );
}
