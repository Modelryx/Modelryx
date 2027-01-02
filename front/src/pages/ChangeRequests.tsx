import { useEffect, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { ActionDialog } from '../components/ActionDialog';
import { Button } from '../components/Button';
import { ItemFinder } from '../components/ItemFinder';
import { ListSearch, readable, shortDate, StateLabel, ViewOptions } from '../components/ListTools';
import { PageHeader } from '../components/PageHeader';
import { ResourceState, useResource } from '../components/ResourceState';
import { api, type Item } from '../workflow-api';
import { ChangeRequestImpact } from './ChangeRequestImpact';
import './EngineeringChanges.css';
import './ChangeRequests.css';

const ENDPOINT = '/change-requests';
const PAGE_SIZE = 50;
const MAX_ITEMS = 20;
type Priority = 'LOW' | 'NORMAL' | 'HIGH' | 'URGENT';
type Status = 'DRAFT' | 'IN_REVIEW' | 'APPROVED' | 'REJECTED' | 'CANCELLED';
type Summary = {
  id: string;
  number: string;
  title: string;
  priority: Priority;
  status: Status;
  created_by_name: string;
  updated_at: string;
};
type RequestItem = {
  item_id: string;
  item_number: string;
  item_name: string;
  revision_id: string | null;
  revision_code: string | null;
  lifecycle_state: string | null;
  note: string | null;
};
export type Stage = {
  id: string;
  round: number;
  position: number;
  name: string;
  group_name: string | null;
  required_approvals: number;
  status: 'WAITING' | 'PENDING' | 'APPROVED' | 'REJECTED' | 'WITHDRAWN';
  waiting_for: string[];
  decisions: {
    decision: 'APPROVED' | 'REJECTED';
    note: string;
    decided_by_name: string;
    decided_at: string;
  }[];
};
export type ChangeRequest = Summary & {
  reason: string;
  proposed_change: string;
  round: number;
  submitted_at: string | null;
  items: RequestItem[];
  stages: Stage[];
  earlier_stages: Stage[];
  planned_stages: {
    name: string;
    group_name: string | null;
    required_approvals: number;
    reviewers: string[];
  }[];
  decide_stage_id: string | null;
  change_order: { id: string; number: string; status: string } | null;
  can_edit: boolean;
  can_return_to_draft: boolean;
  can_cancel: boolean;
  can_delete: boolean;
  can_make_order: boolean;
};
const STAGE_STATE: Record<Stage['status'], string> = {
  WAITING: 'Not started',
  PENDING: 'Waiting for a decision',
  APPROVED: 'Approved',
  REJECTED: 'Rejected',
  WITHDRAWN: 'Ended without a decision',
};

const requestPath = (id: string) => `${ENDPOINT}/${encodeURIComponent(id)}`;
const errorText = (reason: unknown) =>
  reason instanceof Error ? reason.message : 'The request failed.';

function itemPath(item: { item_id: string; revision_id: string | null }) {
  const path = `/items/${encodeURIComponent(item.item_id)}`;
  return item.revision_id ? `${path}/revisions/${encodeURIComponent(item.revision_id)}` : path;
}

function approvalsNeeded(count: number) {
  return count > 1 ? ` · ${count} approvals needed` : '';
}

// --- form ----------------------------------------------------------------------------

type DraftItem = { item_id: string; label: string; revision_id: string | null; note: string };

function RequestForm({
  request,
  start,
  saved,
  cancel,
}: {
  request?: ChangeRequest;
  start?: DraftItem;
  saved: (value: ChangeRequest) => void;
  cancel: () => void;
}) {
  const [items, setItems] = useState<DraftItem[]>(
    request
      ? request.items.map((row) => ({
          item_id: row.item_id,
          label: `${row.item_number} · ${row.item_name}`,
          revision_id: row.revision_id,
          note: row.note ?? '',
        }))
      : start
        ? [start]
        : []
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    if (!items.length) {
      setError('Add at least one item.');
      return;
    }
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      saved(
        await api<ChangeRequest>(
          request ? requestPath(request.id) : ENDPOINT,
          request ? 'PUT' : 'POST',
          {
            title: String(data.get('title')),
            reason: String(data.get('reason')),
            proposed_change: String(data.get('proposed_change')),
            priority: String(data.get('priority')),
            items: items.map(({ item_id, revision_id, note }) => ({
              item_id,
              revision_id,
              note: note.trim() || null,
            })),
          }
        )
      );
    } catch (reason) {
      setError(errorText(reason));
      setBusy(false);
    }
  };
  const add = (item: Item) => {
    setError('');
    if (items.some((row) => row.item_id === item.id)) return;
    setItems([
      ...items,
      {
        item_id: item.id,
        label: `${item.item_number} · ${item.name}`,
        revision_id: null,
        note: '',
      },
    ]);
  };

  return (
    <form className="change-order-form" onSubmit={(event) => void save(event)}>
      <label>
        Title
        <input name="title" required maxLength={200} defaultValue={request?.title} />
      </label>
      <label>
        What is the problem?
        <textarea name="reason" required maxLength={1900} defaultValue={request?.reason} />
      </label>
      <label>
        What should change?
        <textarea
          name="proposed_change"
          required
          maxLength={1900}
          defaultValue={request?.proposed_change}
        />
      </label>
      <div className="change-order-grid">
        <label>
          Priority
          <select name="priority" defaultValue={request?.priority ?? 'NORMAL'}>
            <option value="LOW">Low</option>
            <option value="NORMAL">Normal</option>
            <option value="HIGH">High</option>
            <option value="URGENT">Urgent</option>
          </select>
        </label>
      </div>
      <h2>Items</h2>
      {items.map((row) => (
        <fieldset key={row.item_id} className="change-order-entry">
          <legend>{row.label}</legend>
          <label>
            Note about this item (optional)
            <input
              maxLength={1000}
              value={row.note}
              onChange={(event) =>
                setItems((rows) =>
                  rows.map((entry) =>
                    entry.item_id === row.item_id ? { ...entry, note: event.target.value } : entry
                  )
                )
              }
            />
          </label>
          <button
            type="button"
            onClick={() => setItems((rows) => rows.filter((entry) => entry !== row))}
          >
            Remove item
          </button>
        </fieldset>
      ))}
      {items.length < MAX_ITEMS && (
        <ItemFinder label="Add an item by number or name" onPick={add} />
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="change-order-actions">
        <Button type="submit" disabled={busy}>
          Save draft
        </Button>
        <Button variant="secondary" disabled={busy} onClick={cancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/** The form, with the item that the "Request a change" link of a revision names. */
function NewRequest() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const itemId = params.get('item');
  const item = useResource<Item>(itemId ? `/items/${encodeURIComponent(itemId)}` : null);
  return (
    <>
      <PageHeader
        title="New change request"
        description="Describe the problem and the change. Reviewers approve it before the work starts."
      />
      <ResourceState state={item} />
      {(!itemId || item.data) && (
        <RequestForm
          start={
            item.data && {
              item_id: item.data.id,
              label: `${item.data.item_number} · ${item.data.name}`,
              revision_id: params.get('revision'),
              note: '',
            }
          }
          saved={(value) => navigate(requestPath(value.id), { replace: true })}
          cancel={() => navigate(ENDPOINT)}
        />
      )}
    </>
  );
}

// --- details -------------------------------------------------------------------------

function StageList({ stages }: { stages: Stage[] }) {
  return (
    <ol className="change-order-records request-stages">
      {stages.map((stage) => (
        <li key={stage.id} data-state={stage.status}>
          <strong>
            {stage.position}. {stage.name}
          </strong>
          <p>
            {STAGE_STATE[stage.status]}
            {stage.group_name && ` · ${stage.group_name}`}
            {approvalsNeeded(stage.required_approvals)}
          </p>
          {stage.status === 'PENDING' && (
            <p>
              {stage.waiting_for.length
                ? `Can decide: ${stage.waiting_for.join(', ')}`
                : 'Nobody can decide now. Ask an administrator to add a reviewer.'}
            </p>
          )}
          {stage.decisions.map((row) => (
            <p key={row.decided_by_name + row.decided_at}>
              {row.decision === 'APPROVED' ? 'Approved' : 'Rejected'} by {row.decided_by_name},{' '}
              {shortDate(row.decided_at)}: {row.note}
            </p>
          ))}
        </li>
      ))}
    </ol>
  );
}

function RequestDetails({ id }: { id: string }) {
  const navigate = useNavigate();
  const resource = useResource<ChangeRequest>(requestPath(id));
  const [updated, setUpdated] = useState<ChangeRequest>();
  const [editing, setEditing] = useState(false);
  const [justSubmitted, setJustSubmitted] = useState(false);
  const [decision, setDecision] = useState<'APPROVED' | 'REJECTED' | null>(null);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const request = updated ?? resource.data;
  if (!request) return <ResourceState state={resource} />;
  if (editing)
    return (
      <>
        <PageHeader title={`Edit ${request.number}`} />
        <RequestForm
          request={request}
          saved={(value) => {
            setUpdated(value);
            setEditing(false);
          }}
          cancel={() => setEditing(false)}
        />
      </>
    );

  const run = async (action: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (reason) {
      setError(errorText(reason));
      // Somebody else can have changed the request, so that the page offers what it no longer can.
      const latest = await api<ChangeRequest>(requestPath(id)).catch(() => null);
      if (latest) {
        setUpdated(latest);
        if (latest.decide_stage_id !== request.decide_stage_id) {
          setDecision(null);
          setNote('');
        }
      }
    } finally {
      setBusy(false);
    }
  };
  const decide = (value: 'APPROVED' | 'REJECTED') => {
    setError('');
    setDecision(value);
  };
  const post = (action: string, body?: unknown) =>
    run(async () => {
      setUpdated(await api<ChangeRequest>(`${requestPath(id)}/${action}`, 'POST', body));
      setJustSubmitted(action === 'submit');
      setDecision(null);
      setNote('');
    });
  const cancel = () => {
    if (window.confirm(`Cancel ${request.number}? It cannot be opened again.`)) void post('cancel');
  };
  const remove = () => {
    if (!window.confirm(`Delete the draft ${request.number}?`)) return;
    void run(async () => {
      await api(requestPath(id), 'DELETE');
      navigate(ENDPOINT);
    });
  };
  const deciding = request.stages.find((stage) => stage.id === request.decide_stage_id);
  const earlier = [...new Set(request.earlier_stages.map((stage) => stage.round))].reverse();

  return (
    <>
      <PageHeader
        title={
          <>
            {request.number} · {request.title}{' '}
          </>
        }
        badge={<StateLabel value={request.status} />}
        description={`${request.created_by_name} · ${readable(request.priority)} priority · changed ${shortDate(request.updated_at)}`}
        actions={
          <>
            {request.can_delete && (
              <Button variant="secondary" disabled={busy} onClick={remove}>
                Delete draft
              </Button>
            )}
            {request.can_cancel && (
              <Button variant="secondary" disabled={busy} onClick={cancel}>
                Cancel request
              </Button>
            )}
            {request.can_return_to_draft && (
              <Button
                variant="secondary"
                disabled={busy}
                onClick={() => void post('return-to-draft')}
              >
                {request.status === 'REJECTED' ? 'Change and submit again' : 'Return to draft'}
              </Button>
            )}
            {request.can_edit && (
              <>
                <Button variant="secondary" disabled={busy} onClick={() => setEditing(true)}>
                  Edit
                </Button>
                <Button disabled={busy} onClick={() => void post('submit')}>
                  Submit for approval
                </Button>
              </>
            )}
            {deciding && (
              <>
                <Button variant="secondary" disabled={busy} onClick={() => decide('REJECTED')}>
                  Reject
                </Button>
                <Button disabled={busy} onClick={() => decide('APPROVED')}>
                  Approve
                </Button>
              </>
            )}
            {request.can_make_order && (
              <Button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const order = await api<{ id: string }>(
                      `${requestPath(id)}/change-order`,
                      'POST'
                    );
                    navigate(`/engineering-changes/${order.id}`);
                  })
                }
              >
                Make change order
              </Button>
            )}
          </>
        }
      />
      {error && !decision && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {request.change_order && (
        <p>
          Change order ·{' '}
          <Link to={`/engineering-changes/${request.change_order.id}`}>
            {request.change_order.number}
          </Link>{' '}
          · {readable(request.change_order.status)}
        </p>
      )}
      <section className="request-section">
        <h2>Problem</h2>
        <p className="request-text">{request.reason}</p>
        <h2>Proposed change</h2>
        <p className="request-text">{request.proposed_change}</p>
        <h2>Items</h2>
        <ul className="change-order-records">
          {request.items.map((item) => (
            <li key={item.item_id}>
              <Link to={itemPath(item)}>
                {item.item_number} · {item.item_name}
              </Link>
              {item.revision_code && item.lifecycle_state && (
                <span>
                  Revision {item.revision_code} · {readable(item.lifecycle_state)}
                </span>
              )}
              {item.note && <p>{item.note}</p>}
            </li>
          ))}
        </ul>
      </section>
      <ChangeRequestImpact
        // Other items or another state of the request can affect other things.
        key={request.updated_at}
        requestId={request.id}
        writeNow={justSubmitted}
      />
      <section className="request-section">
        <h2>Approval</h2>
        {request.status === 'DRAFT' ? (
          <>
            <p>After you submit it, these stages follow one after another:</p>
            <ol className="change-order-records">
              {request.planned_stages.map((stage, index) => (
                <li key={stage.name}>
                  <strong>
                    {index + 1}. {stage.name}
                  </strong>
                  <p>
                    {stage.reviewers.length
                      ? `Can decide: ${stage.reviewers.join(', ')}`
                      : 'Nobody can decide in this stage yet.'}
                    {approvalsNeeded(stage.required_approvals)}
                  </p>
                </li>
              ))}
            </ol>
          </>
        ) : (
          <StageList stages={request.stages} />
        )}
        {(request.status === 'DRAFT' && request.round > 0
          ? [request.round, ...earlier]
          : earlier
        ).map((round) => (
          <details key={round}>
            <summary>Submission {round}</summary>
            <StageList
              stages={[...request.stages, ...request.earlier_stages].filter(
                (stage) => stage.round === round
              )}
            />
          </details>
        ))}
      </section>
      {decision && deciding && (
        <ActionDialog
          title={`${decision === 'APPROVED' ? 'Approve' : 'Reject'} ${request.number}: ${deciding.name}`}
          onClose={() => setDecision(null)}
        >
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void post('decision', { stage_id: deciding.id, decision, note });
            }}
          >
            <label className="dialog-field">
              {decision === 'APPROVED' ? 'What did you check?' : 'What has to change?'}
              <textarea
                required
                autoFocus
                maxLength={1000}
                value={note}
                onChange={(event) => setNote(event.target.value)}
              />
            </label>
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
            <div className="dialog-actions">
              <Button variant="secondary" disabled={busy} onClick={() => setDecision(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy || !note.trim()}>
                {decision === 'APPROVED' ? 'Approve' : 'Reject'}
              </Button>
            </div>
          </form>
        </ActionDialog>
      )}
    </>
  );
}

// --- list ----------------------------------------------------------------------------

function RequestList() {
  const [params, setParams] = useSearchParams();
  const view = params.get('view') ?? 'all';
  const status = params.get('status') ?? '';
  const [text, setText] = useState('');
  const [query, setQuery] = useState('');
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQuery(text.trim());
      setOffset(0);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [text]);
  const choose = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
    setOffset(0);
  };
  const resource = useResource<{
    total: number;
    requests: (Summary & { item_numbers: string[]; stage_name: string | null })[];
  }>(
    `${ENDPOINT}?${new URLSearchParams({
      view,
      ...(status && { status }),
      ...(query && { q: query }),
      limit: String(PAGE_SIZE),
      offset: String(offset),
    })}`
  );
  const page = resource.data;
  return (
    <>
      <PageHeader
        title="Change requests"
        description="Problems and ideas for change, approved in stages before the work starts."
        actions={
          <Link to={`${ENDPOINT}/new`} className="button button--primary button-link">
            New request
          </Link>
        }
      />
      <div className="list-tools">
        <ViewOptions
          label="Which requests"
          value={view}
          onChange={(value) => choose('view', value === 'all' ? '' : value)}
          options={[
            { key: 'all', label: 'All' },
            { key: 'to_decide', label: 'Waiting for me' },
            { key: 'mine', label: 'My requests' },
          ]}
        />
        <div className="list-fields">
          <ListSearch
            label="Search change requests"
            placeholder="Search number or title"
            value={text}
            onChange={(value) => setText(value.slice(0, 200))}
          />
          <select
            aria-label="Status"
            value={status}
            onChange={(event) => choose('status', event.target.value)}
          >
            <option value="">Every status</option>
            {['DRAFT', 'IN_REVIEW', 'APPROVED', 'REJECTED', 'CANCELLED'].map((value) => (
              <option key={value} value={value}>
                {readable(value)}
              </option>
            ))}
          </select>
        </div>
      </div>
      <ResourceState state={resource} />
      {page?.requests.length === 0 && (
        <div className="list-empty">
          <h2>{view === 'to_decide' ? 'Nothing waits for you' : 'No change requests'}</h2>
        </div>
      )}
      <ul className="change-order-records">
        {page?.requests.map((row) => (
          <li key={row.id}>
            <Link to={requestPath(row.id)}>
              {row.number} · {row.title}
            </Link>
            <span className="request-line">
              <StateLabel value={row.status} />
              {row.stage_name && `${row.stage_name} · `}
              {readable(row.priority)} priority · {row.created_by_name} ·{' '}
              {shortDate(row.updated_at)} · {row.item_numbers.slice(0, 3).join(', ')}
              {row.item_numbers.length > 3 && ` and ${row.item_numbers.length - 3} more`}
            </span>
          </li>
        ))}
      </ul>
      {page && page.total > PAGE_SIZE && (
        <div className="change-order-actions">
          <Button
            variant="secondary"
            disabled={offset === 0}
            onClick={() => setOffset(offset - PAGE_SIZE)}
          >
            Previous
          </Button>
          <span>
            {offset + 1}–{Math.min(offset + PAGE_SIZE, page.total)} of {page.total}
          </span>
          <Button
            variant="secondary"
            disabled={offset + PAGE_SIZE >= page.total}
            onClick={() => setOffset(offset + PAGE_SIZE)}
          >
            Next
          </Button>
        </div>
      )}
    </>
  );
}

export function ChangeRequestsPage({ create = false }: { create?: boolean }) {
  const { requestId } = useParams();
  return (
    <section className="page change-order-page">
      {(create || requestId) && <Link to={ENDPOINT}>Change requests</Link>}
      {create ? (
        <NewRequest />
      ) : requestId ? (
        <RequestDetails key={requestId} id={requestId} />
      ) : (
        <RequestList />
      )}
    </section>
  );
}
