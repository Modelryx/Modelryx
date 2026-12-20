import { useCallback } from 'react';
import { Link } from 'react-router-dom';
import type { ColumnDef } from '@tanstack/react-table';
import {
  ArrowRight,
  Box,
  Boxes,
  CircleAlert,
  ClipboardCheck,
  FileLock2,
  LoaderCircle,
  Workflow,
} from 'lucide-react';
import { api, type Item, type Session, type Upload } from '../api';
import { DataTable } from '../components/DataTable';
import { LoadState as State, useLoad } from '../components/LoadState';
import { PageHeader } from '../components/PageHeader';
import { permissionsFor } from '../permissions';
import { canDecideReview, type ReviewInboxEntry } from '../workflow-api';
import type { StageProcessingJob } from './Stages';

const itemColumns: ColumnDef<Item>[] = [
  {
    accessorKey: 'item_number',
    header: 'Item number',
    enableHiding: false,
    cell: ({ row }) => (
      <Link className="item-link" to={`/items/${encodeURIComponent(row.original.id)}`}>
        {row.original.item_type === 'ASSEMBLY' ? <Boxes size={16} /> : <Box size={16} />}
        {row.original.item_number}
      </Link>
    ),
  },
  { accessorKey: 'name', header: 'Name' },
  { accessorKey: 'item_type', header: 'Type' },
  { accessorKey: 'status', header: 'Item status' },
];
export function Home({ session }: { session: Session }) {
  const state = useLoad(
    useCallback(
      () =>
        api<{
          recent: Item[];
          favorites: Item[];
          activity: {
            action: string;
            occurred_at: string;
            entity_id: string | null;
          }[];
        }>('/me/home'),
      []
    )
  );
  const { canReview } = permissionsFor(session);
  const work = useLoad(
    useCallback(async () => {
      const [workspace, reviews, processingJobs] = await Promise.all([
        api<{ checked_out: Item[]; uploads: Upload[] }>('/me/workspace'),
        canReview
          ? api<ReviewInboxEntry[]>('/approval-requests/inbox').catch(() => null)
          : Promise.resolve([]),
        api<StageProcessingJob[]>('/processing-jobs?state=all&limit=100').catch(() => null),
      ]);
      return { workspace, reviews: reviews?.filter(canDecideReview) ?? null, processingJobs };
    }, [canReview])
  );
  const failedTasks =
    work.data?.workspace.uploads.filter((task) => !task.is_archived && task.status === 'FAILED') ??
    [];
  const activeTasks =
    work.data?.workspace.uploads.filter(
      (task) => !task.is_archived && !task.is_finished && task.status !== 'FAILED'
    ) ?? [];
  return (
    <>
      <PageHeader
        title={`Welcome back, ${session.display_name}`}
        description="Find your product data and pick up where you left off."
        actions={
          <Link className="button button--primary button-link" to="/library">
            Open Library <ArrowRight size={16} />
          </Link>
        }
      />
      <State {...state} />
      <section className="home-work" aria-label="Work requiring attention">
        <div className="section-heading">
          <div>
            <h2>My work</h2>
          </div>
          <Link to="/workspace">Open workspace</Link>
        </div>
        <State {...work} />
        {!work.loading && !work.error && work.data && (
          <div className="home-work-grid">
            <Link to="/workspace?view=checked-out">
              <FileLock2 size={19} aria-hidden="true" />
              <strong>{work.data.workspace.checked_out.length}</strong>
              <span>Checked-out items</span>
            </Link>
            <Link to="/workspace?view=progress">
              <LoaderCircle size={19} aria-hidden="true" />
              <strong>{activeTasks.length}</strong>
              <span>Tasks in progress</span>
            </Link>
            <Link to="/workspace?view=failed">
              <CircleAlert size={19} aria-hidden="true" />
              <strong>{failedTasks.length}</strong>
              <span>Failed tasks</span>
            </Link>
            <Link to="/stages">
              <Workflow size={19} aria-hidden="true" />
              <strong>
                {work.data.processingJobs
                  ? work.data.processingJobs.filter((job) => job.state === 'FAILED').length
                  : '—'}
              </strong>
              <span>
                {work.data.processingJobs
                  ? 'Failed processing jobs'
                  : 'Processing status unavailable'}
              </span>
            </Link>
            {canReview && (
              <Link to="/reviews">
                <ClipboardCheck size={19} aria-hidden="true" />
                <strong>{work.data.reviews?.length ?? '—'}</strong>
                <span>{work.data.reviews ? 'Pending reviews' : 'Review status unavailable'}</span>
              </Link>
            )}
          </div>
        )}
        {!work.loading && !work.error && work.data && !!work.data.reviews?.length && (
          <div className="home-review-queue">
            <h3>Next reviews</h3>
            <ul>
              {[...work.data.reviews]
                .sort(
                  (a, b) =>
                    new Date(a.approval.due_at).getTime() - new Date(b.approval.due_at).getTime()
                )
                .slice(0, 3)
                .map((entry) => (
                  <li key={entry.approval.id}>
                    <Link
                      to={`/items/${encodeURIComponent(entry.item_id)}/revisions/${encodeURIComponent(entry.approval.revision_id)}?version=${encodeURIComponent(entry.approval.snapshot_id)}`}
                    >
                      {entry.item_number} · {entry.item_name} · Rev {entry.revision_code} / v
                      {entry.snapshot_sequence}
                    </Link>
                    <span>Due {new Date(entry.approval.due_at).toLocaleString()}</span>
                  </li>
                ))}
            </ul>
          </div>
        )}
      </section>
      {!state.loading && !state.error && state.data && (
        <div className="home-grid">
          <section>
            <div className="section-heading">
              <div>
                <h2>Recently viewed</h2>
              </div>
              <Link to="/recent">View all</Link>
            </div>
            <DataTable
              initialPageSize={5}
              pageSizeOptions={[5, 10, 25]}
              hidePagination={state.data.recent.length <= 5}
              data={state.data.recent}
              columns={itemColumns}
              getRowId={(row) => row.id}
              emptyMessage="No recently viewed items."
            />
          </section>
          <section>
            <div className="section-heading">
              <div>
                <h2>Favorites</h2>
              </div>
              <Link to="/favorites">View all</Link>
            </div>
            <DataTable
              initialPageSize={5}
              pageSizeOptions={[5, 10, 25]}
              hidePagination={state.data.favorites.length <= 5}
              data={state.data.favorites}
              columns={itemColumns}
              getRowId={(row) => row.id}
              emptyMessage="No favorites yet."
            />
          </section>
        </div>
      )}
    </>
  );
}
