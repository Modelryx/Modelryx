import { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowUpRight, Box, Boxes, RefreshCw, SquarePen } from 'lucide-react';
import type { ColumnDef } from '@tanstack/react-table';
import {
  api,
  downloadManagedFile,
  type Item,
  type Revision,
  type SearchRow,
  type Upload,
} from '../api';
import { Button } from '../components/Button';
import { DataTable } from '../components/DataTable';
import { PageHeader } from '../components/PageHeader';
import { ResourceState, useResource } from '../components/ResourceState';
import {
  ListSearch,
  matchesQuery,
  readable,
  shortDate,
  StateLabel,
  ViewOptions,
} from '../components/ListTools';
import { LibraryInspector, itemTarget } from './LibraryInspector';

type SavedItem = { item: Item; current_revision?: Revision | null };
type Checkout = Item & { checkout_expires_at?: string | null };
type PersonalRow = SearchRow & { lifecycle?: string; expires?: string | null; editable?: boolean };
type Activity = {
  action: string;
  entity_type: string;
  entity_id: string | null;
  occurred_at: string;
};

function itemRow(item: Checkout, revision?: Revision | null, workspace = false): PersonalRow {
  const checkedOut = workspace && !!item.workspace_revision_id;
  return {
    item_id: item.id,
    item_number: item.item_number,
    item_type: item.item_type,
    item_status: item.status,
    name: item.name,
    revision_id: checkedOut
      ? item.workspace_revision_id
      : (revision?.id ?? item.current_revision_id),
    revision_code: checkedOut
      ? item.workspace_revision_code
      : (revision?.revision_code ?? item.current_revision_code),
    lifecycle: revision?.lifecycle_state,
    cad_system: revision?.cad_system ?? item.cad_system,
    expires: item.checkout_expires_at,
    editable: checkedOut,
  };
}

function ItemList({
  rows,
  query,
  kind,
}: {
  rows: PersonalRow[];
  query: string;
  kind: 'favorites' | 'recent' | 'workspace';
}) {
  const navigate = useNavigate();
  const [selected, setSelected] = useState<string>();
  const visible = rows.filter((row) =>
    matchesQuery(query, row.item_number, row.name, row.item_type, row.revision_code, row.cad_system)
  );
  const inspected = visible.find((row) => itemTarget(row) === selected);
  const columns: ColumnDef<PersonalRow>[] = [
    {
      accessorKey: 'item_number',
      header: 'Item number',
      size: 150,
      enableHiding: false,
      cell: ({ row }) => (
        <Link className="item-link" to={'/items/' + encodeURIComponent(row.original.item_id)}>
          {row.original.item_type === 'ASSEMBLY' ? <Boxes size={16} /> : <Box size={16} />}
          {row.original.item_number}
        </Link>
      ),
    },
    {
      accessorKey: 'name',
      header: 'Name',
      minSize: 170,
      cell: ({ row }) => <span title={row.original.name}>{row.original.name}</span>,
    },
    {
      accessorKey: 'revision_code',
      header: 'Revision',
      size: 96,
      cell: ({ row }) =>
        row.original.revision_id ? (
          <Link to={itemTarget(row.original)}>{row.original.revision_code || 'Open'}</Link>
        ) : (
          '—'
        ),
    },
    {
      accessorKey: 'item_type',
      size: 104,
      header: 'Type',
      cell: ({ row }) => readable(row.original.item_type),
    },
    {
      accessorKey: 'item_status',
      size: 94,
      header: 'Status',
      cell: ({ row }) => <StateLabel value={row.original.item_status || '—'} />,
    },
  ];
  if (kind === 'favorites')
    columns.push({
      accessorKey: 'lifecycle',
      header: 'Lifecycle',
      size: 138,
      cell: ({ row }) =>
        row.original.lifecycle ? <StateLabel value={row.original.lifecycle} /> : '—',
    });
  if (kind === 'workspace')
    columns.push(
      {
        accessorKey: 'expires',
        header: 'Checkout expires',
        size: 182,
        cell: ({ row }) =>
          row.original.expires ? (
            <time dateTime={row.original.expires}>{shortDate(row.original.expires)}</time>
          ) : (
            '—'
          ),
      },
      {
        id: 'edit',
        header: 'Action',
        size: 85,
        enableSorting: false,
        cell: ({ row }) =>
          row.original.editable && (
            <Link className="line-action" to={itemTarget(row.original) + '?section=edit'}>
              <SquarePen size={14} />
              Edit
            </Link>
          ),
      }
    );
  return (
    <div className="library-layout">
      <DataTable
        data={visible}
        columns={columns}
        density="compact"
        getRowId={itemTarget}
        inspection={{
          selected,
          select: (row) => setSelected(itemTarget(row)),
          open: (row) => navigate(itemTarget(row)),
        }}
        rowActions={(row) => [
          { label: 'Inspect', onSelect: () => setSelected(itemTarget(row)) },
          {
            label: row.revision_id ? 'Open revision' : 'Open item',
            onSelect: () => navigate(itemTarget(row)),
          },
          ...(row.revision_id
            ? [
                {
                  label: 'Open preview',
                  onSelect: () => navigate(itemTarget(row) + '?section=preview'),
                },
                {
                  label: 'Where used',
                  onSelect: () => navigate(itemTarget(row) + '?section=relationships'),
                },
              ]
            : []),
          ...(row.editable
            ? [
                {
                  label: 'Continue editing',
                  onSelect: () => navigate(itemTarget(row) + '?section=edit'),
                },
              ]
            : []),
        ]}
        emptyMessage={
          query.trim()
            ? 'No items match your search.'
            : kind === 'workspace'
              ? 'No checked-out items.'
              : kind === 'favorites'
                ? 'No favorites yet. Star an item to save it here.'
                : 'No recently viewed items.'
        }
      />
      {inspected && (
        <LibraryInspector key={selected} row={inspected} close={() => setSelected(undefined)} />
      )}
    </div>
  );
}

const activityColumns: ColumnDef<Activity>[] = [
  {
    accessorKey: 'action',
    header: 'Activity',
    minSize: 210,
    cell: ({ row }) => readable(row.original.action),
  },
  {
    accessorKey: 'entity_type',
    header: 'Type',
    cell: ({ row }) => readable(row.original.entity_type),
  },
  {
    accessorKey: 'occurred_at',
    header: 'When',
    minSize: 205,
    cell: ({ row }) => (
      <time dateTime={row.original.occurred_at}>{shortDate(row.original.occurred_at)}</time>
    ),
  },
];

export function PersonalItems({ kind }: { kind: 'favorites' | 'recent' }) {
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState('');
  const recent = kind === 'recent';
  const activity = recent && params.get('view') === 'activity';
  const favorites = useResource<{ items: SavedItem[] }>(recent ? null : '/items/favorites');
  const viewed = useResource<Item[]>(recent && !activity ? '/me/recent' : null);
  const events = useResource<Activity[]>(activity ? '/me/activity?limit=100' : null);
  const state = activity ? events : recent ? viewed : favorites;
  const rows = recent
    ? (viewed.data ?? []).map((item) => itemRow(item))
    : (favorites.data?.items ?? []).map(({ item, current_revision }) =>
        itemRow(item, current_revision)
      );
  const matches = (events.data ?? []).filter((event) =>
    matchesQuery(
      query,
      readable(event.action),
      readable(event.entity_type),
      event.action,
      event.entity_type
    )
  );
  return (
    <section className="personal-page">
      <PageHeader
        title={recent ? 'Recent' : 'Favorites'}
        actions={
          <Link className="button button-link button--secondary" to="/library">
            Open Library <ArrowUpRight size={15} />
          </Link>
        }
      />
      <div className="list-tools">
        {recent ? (
          <ViewOptions
            label="Recent views"
            options={[
              { key: 'items', label: 'Recently viewed' },
              { key: 'activity', label: 'My activity' },
            ]}
            value={activity ? 'activity' : 'items'}
            onChange={(key) => {
              setQuery('');
              setParams(key === 'activity' ? { view: key } : {});
            }}
          />
        ) : (
          <span className="list-hint">Saved items and their current revisions</span>
        )}
        <ListSearch
          label={'Search ' + (activity ? 'activity' : kind)}
          placeholder={
            activity
              ? 'Search activity or type'
              : recent
                ? 'Search number, name or type'
                : 'Search number, name or revision'
          }
          value={query}
          onChange={setQuery}
        />
      </div>
      <ResourceState<unknown> state={state} />
      {state.data &&
        !state.error &&
        !state.loading &&
        (activity ? (
          <DataTable
            data={matches}
            density="compact"
            columns={activityColumns}
            getRowId={(_row, i) => String(i)}
            emptyMessage={query ? 'No matching activity.' : 'No activity yet.'}
          />
        ) : (
          <ItemList rows={rows} query={query} kind={kind} />
        ))}
    </section>
  );
}

type Task = Upload & { updated_at?: string; workflow_error_detail?: string | null };

export function Workspace() {
  const state = useResource<{ checked_out: Checkout[]; uploads: Task[] }>('/me/workspace');
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [workspaceQuery, setWorkspaceQuery] = useState('');
  const [taskError, setTaskError] = useState('');
  const [busyTask, setBusyTask] = useState('');
  const taskEditUrl = (task: Upload) => {
    if (task.operation === 'EDIT_REVISION_ATTACHMENT' && task.item_id && task.revision_id)
      return `/items/${encodeURIComponent(task.item_id)}/revisions/${encodeURIComponent(task.revision_id)}/attachments/edit`;
    if (task.operation === 'EDIT_ITEM_ATTACHMENT' && task.item_id)
      return `/items/${encodeURIComponent(task.item_id)}/attachments/edit`;
    if (task.operation === 'EDIT_ITEM_REVISION' && task.item_id && task.revision_id)
      return `/items/${encodeURIComponent(task.item_id)}/revisions/${encodeURIComponent(task.revision_id)}?section=edit`;
    return `/checkin?${new URLSearchParams({ resumeStageId: task.id, taskName: task.primary_filename ?? task.item_name ?? task.item_number ?? '' })}`;
  };
  const changeTask = async (
    task: Upload,
    action: 'ARCHIVE' | 'RESTORE' | 'REMOVE' | 'RETRY' | 'DOWNLOAD'
  ) => {
    if (busyTask) return;
    if (
      action === 'REMOVE' &&
      !window.confirm(
        task.is_finished
          ? 'Remove this finished task from Workspace?'
          : 'Remove this task from Workspace? Unfinished staging may be cancelled.'
      )
    )
      return;
    setBusyTask(task.id);
    setTaskError('');
    try {
      if (action === 'DOWNLOAD') {
        if (task.download_url)
          await downloadManagedFile(task.download_url, task.primary_filename || 'cad-files.zip');
      } else if (action === 'RETRY')
        await api(`/download-bundles/${encodeURIComponent(task.id)}/retry`, 'POST');
      else if (task.operation === 'DOWNLOAD_CAD_FILES')
        await api(`/download-bundles/${encodeURIComponent(task.id)}/workspace`, 'PATCH', {
          action,
        });
      else if (
        action === 'REMOVE' &&
        !task.is_finished &&
        ['EDIT_ITEM_ATTACHMENT', 'EDIT_REVISION_ATTACHMENT'].includes(task.operation) &&
        task.item_id
      ) {
        const endpoint =
          task.operation === 'EDIT_REVISION_ATTACHMENT' && task.revision_id
            ? `/items/${encodeURIComponent(task.item_id)}/revisions/${encodeURIComponent(task.revision_id)}/attachment-edit`
            : `/items/${encodeURIComponent(task.item_id)}/attachment-edit`;
        await api(endpoint, 'DELETE');
        await api(`/staging/${encodeURIComponent(task.id)}/workspace`, 'PATCH', {
          action: 'REMOVE',
        });
      } else if (action === 'REMOVE' && !task.is_finished)
        await api(`/staging/${encodeURIComponent(task.id)}`, 'DELETE');
      else await api(`/staging/${encodeURIComponent(task.id)}/workspace`, 'PATCH', { action });
      state.retry();
    } catch (reason) {
      setTaskError(reason instanceof Error ? reason.message : 'Unable to update task');
    } finally {
      setBusyTask('');
    }
  };

  const checkouts = state.data?.checked_out ?? [];
  const tasks = state.data?.uploads ?? [];
  const active = tasks.filter((task) => !task.is_archived);
  const inProgress = active.filter((task) => !task.is_finished && task.status !== 'FAILED');
  const failed = active.filter((task) => task.status === 'FAILED');
  const archived = tasks.filter((task) => task.is_archived);
  const sources: Record<string, Task[]> = {
    active,
    progress: inProgress,
    failed,
    archived,
    all: tasks,
  };
  const requested = params.get('view');
  const view =
    requested && (requested === 'checked-out' || Object.hasOwn(sources, requested))
      ? requested
      : checkouts.length || !tasks.length
        ? 'checked-out'
        : 'active';
  const filtered = (sources[view] ?? []).filter((task) =>
    matchesQuery(
      workspaceQuery,
      task.item_number,
      task.item_name,
      task.primary_filename,
      task.operation,
      readable(task.operation),
      task.workflow_state,
      task.status
    )
  );
  const cols: ColumnDef<Task>[] = [
    {
      id: 'name',
      header: 'Item or file',
      minSize: 170,
      accessorFn: (task) => task.item_number || task.primary_filename || task.item_name || '—',
      cell: ({ row, getValue }) => {
        const task = row.original;
        const label = String(getValue());
        return (
          <div className="task-name">
            {task.item_id ? (
              <Link
                to={
                  '/items/' +
                  encodeURIComponent(task.item_id) +
                  (task.revision_id ? '/revisions/' + encodeURIComponent(task.revision_id) : '')
                }
              >
                {label}
              </Link>
            ) : (
              <strong title={label}>{label}</strong>
            )}
            {task.primary_filename && label !== task.primary_filename && (
              <small title={task.primary_filename}>{task.primary_filename}</small>
            )}
          </div>
        );
      },
    },
    {
      accessorKey: 'operation',
      header: 'Operation',
      size: 164,
      cell: ({ row }) => readable(row.original.operation),
    },
    {
      id: 'state',
      header: 'Workflow',
      size: 155,
      accessorFn: (task) =>
        task.status === 'FAILED' ? task.status : task.workflow_state || task.status,
      cell: ({ getValue, row }) => (
        <span title={row.original.workflow_error_detail ?? undefined}>
          <StateLabel value={String(getValue())} />
        </span>
      ),
    },
    {
      accessorKey: 'progress_percent',
      header: 'Progress',
      size: 132,
      cell: ({ row }) => (
        <div className="task-progress" data-failed={row.original.status === 'FAILED'}>
          <progress
            max={100}
            value={row.original.progress_percent}
            aria-label="Transfer progress"
          />
          {row.original.progress_percent}%
        </div>
      ),
    },
    {
      id: 'next',
      header: 'Next action',
      size: 118,
      enableSorting: false,
      cell: ({ row }) => {
        const task = row.original;
        if (task.is_archived)
          return (
            <button
              className="text-action"
              disabled={!!busyTask}
              onClick={() => void changeTask(task, 'RESTORE')}
            >
              Restore
            </button>
          );
        if (task.download_url)
          return (
            <button
              className="text-action"
              disabled={!!busyTask}
              onClick={() => void changeTask(task, 'DOWNLOAD')}
            >
              Download
            </button>
          );
        if (task.operation === 'DOWNLOAD_CAD_FILES')
          return task.status === 'FAILED' ? (
            <button
              className="text-action"
              disabled={!!busyTask}
              onClick={() => void changeTask(task, 'RETRY')}
            >
              Retry
            </button>
          ) : (
            '—'
          );
        if (task.can_resume || task.can_edit) return <Link to={taskEditUrl(task)}>Continue</Link>;
        if (task.is_finished && task.item_id && task.revision_id)
          return (
            <Link
              to={
                '/items/' +
                encodeURIComponent(task.item_id) +
                '/revisions/' +
                encodeURIComponent(task.revision_id)
              }
            >
              Open revision
            </Link>
          );
        return !task.operation.endsWith('_ATTACHMENT') ? (
          <Link to={'/stages?stageId=' + encodeURIComponent(task.id)}>View status</Link>
        ) : (
          '—'
        );
      },
    },
    {
      accessorKey: 'updated_at',
      header: 'Updated',
      size: 180,
      cell: ({ row }) => (row.original.updated_at ? shortDate(row.original.updated_at) : '—'),
    },
  ];
  return (
    <section className="personal-page">
      <PageHeader
        title="Workspace"
        actions={
          <Button variant="secondary" onClick={state.retry} disabled={state.loading}>
            <RefreshCw size={15} />
            Refresh
          </Button>
        }
      />
      <div className="list-tools">
        <ViewOptions
          label="Workspace view"
          options={[
            { key: 'checked-out', label: 'Checked out', count: checkouts.length },
            { key: 'active', label: 'Tasks', count: active.length },
            { key: 'progress', label: 'In progress', count: inProgress.length },
            { key: 'failed', label: 'Failed', count: failed.length },
            { key: 'archived', label: 'Archived', count: archived.length },
            { key: 'all', label: 'All tasks', count: tasks.length },
          ]}
          value={view}
          onChange={(key) => setParams({ view: key })}
        />
        <ListSearch
          label="Search workspace"
          placeholder="Item number, name or file"
          value={workspaceQuery}
          onChange={setWorkspaceQuery}
        />
      </div>
      <ResourceState state={state} />
      {taskError && (
        <p role="alert" className="error">
          {taskError}
        </p>
      )}
      {state.data &&
        !state.error &&
        (view === 'checked-out' ? (
          <ItemList
            kind="workspace"
            rows={checkouts.map((item) => itemRow(item, null, true))}
            query={workspaceQuery}
          />
        ) : (
          <DataTable
            key={view}
            data={filtered}
            columns={cols}
            getRowId={(task) => task.id}
            rowActions={(task) => [
              ...(![
                'EDIT_ITEM_ATTACHMENT',
                'EDIT_REVISION_ATTACHMENT',
                'DOWNLOAD_CAD_FILES',
              ].includes(task.operation)
                ? [
                    {
                      label: 'View status',
                      onSelect: () => navigate(`/stages?stageId=${encodeURIComponent(task.id)}`),
                    },
                  ]
                : []),
              ...(task.is_finished && task.item_id && task.revision_id
                ? [
                    {
                      label: 'Open revision',
                      onSelect: () =>
                        navigate(
                          `/items/${encodeURIComponent(task.item_id!)}/revisions/${encodeURIComponent(task.revision_id!)}`
                        ),
                    },
                  ]
                : []),
              ...(task.operation !== 'DOWNLOAD_CAD_FILES' && (task.can_edit || task.can_resume)
                ? [{ label: 'Continue', onSelect: () => navigate(taskEditUrl(task)) }]
                : []),
              ...(task.download_url
                ? [
                    {
                      label: 'Download',
                      disabled: !!busyTask,
                      onSelect: () => void changeTask(task, 'DOWNLOAD'),
                    },
                  ]
                : []),
              ...(task.operation === 'DOWNLOAD_CAD_FILES' && task.status === 'FAILED'
                ? [
                    {
                      label: 'Retry',
                      disabled: !!busyTask,
                      onSelect: () => void changeTask(task, 'RETRY'),
                    },
                  ]
                : []),
              {
                label: task.is_archived ? 'Restore' : 'Archive',
                disabled: !!busyTask,
                onSelect: () => void changeTask(task, task.is_archived ? 'RESTORE' : 'ARCHIVE'),
              },
              {
                label: 'Remove',
                destructive: true,
                disabled: !!busyTask,
                onSelect: () => void changeTask(task, 'REMOVE'),
              },
            ]}

            emptyMessage={
              workspaceQuery.trim()
                ? 'No matching tasks.'
                : view === 'failed'
                  ? 'No failed tasks.'
                  : 'No tasks in this view.'
            }
          />
        ))}
    </section>
  );
}
