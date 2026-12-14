import { LibraryInspector, itemTarget } from './pages/LibraryInspector';
import '@fontsource-variable/inter';
import {
  ArrowRight,
  Server,
  UserRound,
  LockKeyhole,
  Eye,
  EyeOff,
  Box,
  Boxes,
  Plus,
  Search,
  ClipboardCheck,
  FileLock2,
  CircleAlert,
  LoaderCircle,
  Workflow,
  ArrowUpRight,
  SlidersHorizontal,
} from 'lucide-react';
import { Navigation, GlobalSearch } from './components/WorkspaceNavigation';
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from 'react';
import { createRoot } from 'react-dom/client';
import {
  BrowserRouter,
  Link,
  Navigate,
  NavLink,
  Route,
  Routes,
  useNavigate,
  useSearchParams,
  useLocation,
} from 'react-router-dom';
import type {
  ColumnDef,
  ColumnFiltersState,
  ColumnSizingState,
  PaginationState,
  SortingState,
  Updater,
  VisibilityState,
} from '@tanstack/react-table';
import { AssistantLauncher, AssistantPanel } from './assistant/AssistantPanel';
import { AssistantProvider } from './assistant/AssistantProvider';
import { Button } from './components/Button';
import { PageHeader } from './components/PageHeader';
import { useCadSystemCatalog } from './cad-systems';
import { ItemWorkspace } from './pages/ItemWorkspace';
import { AdminConsole } from './pages/admin/AdminConsole';
const CheckinWorkflow = lazy(() =>
  import('./pages/checkinNew/CheckinWorkflow').then((module) => ({
    default: module.CheckinWorkflow,
  }))
);
const AdvancedSearch = lazy(() =>
  import('./pages/AdvancedSearch').then((module) => ({ default: module.AdvancedSearch }))
);
const Reviews = lazy(() =>
  import('./pages/ReviewInbox').then((module) => ({ default: module.ReviewInbox }))
);
const EngineeringChanges = lazy(() =>
  import('./pages/EngineeringChanges').then((module) => ({
    default: module.EngineeringChangesPage,
  }))
);
const Notifications = lazy(() =>
  import('./pages/Notifications').then((module) => ({ default: module.Notifications }))
);
const Assistant = lazy(() =>
  import('./pages/AiAssistant').then((module) => ({ default: module.AiAssistant }))
);
const Comparison = lazy(() =>
  import('./pages/Comparison').then((module) => ({ default: module.ComparisonPage }))
);
const AttachmentEditor = lazy(() =>
  import('./pages/EditItemAttachment').then((module) => ({
    default: module.EditItemAttachmentPage,
  }))
);
import { StagesPage, type StageProcessingJob } from './pages/Stages';
import type { ReviewInboxEntry } from './workflow-api';
import { BLANK_FILTER_VALUE, DataTable } from './components/DataTable';
import {
  api,
  downloadManagedFile,
  login,
  type Session,
  type Item,
  type SearchRow,
  type SearchResponse,
  type Upload,
} from './api';
import { AUTH_REQUIRED_EVENT, clearAccessToken, restoreSession, signOut } from './auth-session';
import './styles.css';
import './workspace.css';

function useLoad<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError('');
    load()
      .then((value) => {
        if (live) setData(value);
      })
      .catch((reason) => {
        if (live) setError(reason instanceof Error ? reason.message : 'Unable to load data');
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [load, attempt]);
  return {
    data,
    error,
    loading,
    retry: () => setAttempt((value) => value + 1),
  };
}
function State({ loading, error, retry }: { loading: boolean; error: string; retry: () => void }) {
  return loading ? (
    <p role="status">Loading…</p>
  ) : error ? (
    <div className="error" role="alert">
      {error}{' '}
      <Button variant="secondary" onClick={retry}>
        Retry
      </Button>
    </div>
  ) : null;
}
function SignIn({ onSession }: { onSession: (session: Session) => void }) {
  const [url, setUrl] = useState(
    () =>
      localStorage.getItem('modelryx-server') || `${location.protocol}//${location.hostname}:8000`
  );
  const [username, setUsername] = useState(() => localStorage.getItem('modelryx-username') || '');
  const [showPassword, setShowPassword] = useState(false);
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await login(url.trim(), username.trim(), password);
      localStorage.setItem('modelryx-username', username.trim());
      onSession(await api<Session>('/session'));
    } catch (reason) {
      clearAccessToken();
      setError(reason instanceof Error ? reason.message : 'Unable to sign in');
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="entry">
      <div className="entry-content">
        <div className="brand">
          <img width="36" height="36" src="/mark.svg" alt="" />
          Modelryx
        </div>
        <form className="entry-form" onSubmit={submit}>
          <h1>Welcome back</h1>
          <p>Sign in to your engineering workspace.</p>
          <label htmlFor="server">Server URL</label>
          <div className="entry-control">
            <Server />
            <input
              id="server"
              required
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </div>
          <label htmlFor="user">Username</label>
          <div className="entry-control">
            <UserRound />
            <input
              id="user"
              required
              autoComplete="username"
              placeholder="Enter your username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </div>
          <label htmlFor="password">Password</label>
          <div className="entry-control">
            <LockKeyhole />
            <input
              id="password"
              type={showPassword ? 'text' : 'password'}
              required
              autoComplete="current-password"
              placeholder="Enter your password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button
              type="button"
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              onClick={() => setShowPassword(!showPassword)}
            >
              {showPassword ? <EyeOff /> : <Eye />}
            </button>
          </div>
          {error && (
            <div role="alert" className="error">
              {error}
            </div>
          )}
          <Button type="submit" disabled={busy}>
            {busy ? 'Signing in…' : 'Sign in'}
            <ArrowRight size={18} />
          </Button>
        </form>
        <a className="licenses" href={`${import.meta.env.BASE_URL}third-party-licenses.txt`}>
          Open-source licenses <ArrowUpRight size={14} />
        </a>
      </div>
      <figure className="entry-art">
        <img src="/gearbox.png" alt="Exploded view of a planetary gearbox" />
        <figcaption>
          <Boxes size={21} />
          <div>
            Planetary gearbox<small>Exploded assembly</small>
          </div>
        </figcaption>
      </figure>
    </main>
  );
}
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
function Home({ session }: { session: Session }) {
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
  const canReview = session.roles.some((role) => role === 'reviewer' || role === 'administrator');
  const work = useLoad(
    useCallback(async () => {
      const [workspace, reviews, processingJobs] = await Promise.all([
        api<{ checked_out: Item[]; uploads: Upload[] }>('/me/workspace'),
        canReview
          ? api<ReviewInboxEntry[]>('/approval-requests/inbox').catch(() => null)
          : Promise.resolve([]),
        api<StageProcessingJob[]>('/processing-jobs?state=all&limit=100').catch(() => null),
      ]);
      return { workspace, reviews, processingJobs };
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
            <Link to="/workspace">
              <FileLock2 size={19} aria-hidden="true" />
              <strong>{work.data.workspace.checked_out.length}</strong>
              <span>Checked-out items</span>
            </Link>
            <Link to="/workspace">
              <LoaderCircle size={19} aria-hidden="true" />
              <strong>{activeTasks.length}</strong>
              <span>Tasks in progress</span>
            </Link>
            <Link to="/workspace">
              <CircleAlert size={19} aria-hidden="true" />
              <strong>{failedTasks.length}</strong>
              <span>Failed uploads</span>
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
const searchColumns: ColumnDef<SearchRow>[] = [
  {
    id: 'item_number',
    size: 154,
    header: 'Item number',
    accessorKey: 'item_number',
    enableHiding: false,
    cell: ({ row }) => (
      <Link className="item-link" to={`/items/${encodeURIComponent(row.original.item_id)}`}>
        {row.original.item_type === 'ASSEMBLY' ? <Boxes size={16} /> : <Box size={16} />}
        {row.original.item_number}
      </Link>
    ),
  },
  {
    accessorKey: 'name',
    header: 'Name',
    minSize: 194,
    cell: ({ row }) => <span title={row.original.name}>{row.original.name}</span>,
  },
  { accessorKey: 'item_type', size: 112, header: 'Type' },
  {
    id: 'revision',
    size: 94,
    header: 'Revision',
    accessorFn: (row) => row.revision_code || '—',
    cell: ({ row }) =>
      row.original.revision_id ? (
        <Link
          to={`/items/${encodeURIComponent(row.original.item_id)}/revisions/${encodeURIComponent(row.original.revision_id)}`}
        >
          {row.original.revision_code || 'Open revision'}
        </Link>
      ) : (
        '—'
      ),
  },
  {
    id: 'cad',
    size: 136,
    header: 'CAD system',
    accessorFn: (row) => row.cad_system || '—',
  },
  {
    id: 'status',
    size: 126,
    header: 'Item status',
    accessorFn: (row) => row.item_status || '—',
    cell: ({ row }) =>
      row.original.item_status ? (
        <span className="item-state" data-status={row.original.item_status}>
          {row.original.item_status}
        </span>
      ) : (
        '—'
      ),
  },
];
type LibraryView = {
  id?: string;
  scope?: 'PERSONAL' | 'SHARED';
  can_edit?: boolean;
  name: string;
  query: string;
  itemName: string;
  filters: ColumnFiltersState;
  sorting: SortingState;
  visibility: VisibilityState;
  sizing: ColumnSizingState;
  pageSize: number;
  density: 'comfortable' | 'compact';
};
type SavedLibraryView = {
  id: string;
  name: string;
  scope: 'PERSONAL' | 'SHARED';
  can_edit: boolean;
  settings: Omit<LibraryView, 'id' | 'name' | 'scope' | 'can_edit'>;
};
function loadLibraryViews(key: string): LibraryView[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(key) ?? '[]');
    return Array.isArray(parsed)
      ? parsed.filter(
          (entry): entry is LibraryView =>
            typeof entry === 'object' &&
            entry !== null &&
            typeof entry.name === 'string' &&
            Array.isArray(entry.filters) &&
            Array.isArray(entry.sorting)
        )
      : [];
  } catch {
    return [];
  }
}
/** Close a <details> popover when the pointer goes down outside it or Escape is pressed. */
function useDismissableDetails() {
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const close = (event: Event) => {
      const details = ref.current;
      if (!details?.open) return;
      if (event instanceof KeyboardEvent) {
        if (event.key !== 'Escape') return;
        details.open = false;
        details.querySelector('summary')?.focus();
        return;
      }
      if (!details.contains(event.target as Node)) details.open = false;
    };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', close);
    return () => {
      document.removeEventListener('pointerdown', close);
      document.removeEventListener('keydown', close);
    };
  }, []);
  return ref;
}

type LibraryPosition = Pick<
  LibraryView,
  'filters' | 'sorting' | 'visibility' | 'sizing' | 'density'
> & {
  selectedView: string;
  selection?: string;
  pagination: PaginationState;
};
function Library({
  positions,
  canCreate,
  username,
  isAdmin,
}: {
  positions: Map<string, LibraryPosition>;
  canCreate: boolean;
  username: string;
  isAdmin: boolean;
}) {
  const location = useLocation();
  const prior: LibraryPosition | undefined = positions.get(location.key) ?? location.state?.library;
  const [selection, setSelection] = useState<string | undefined>(prior?.selection);
  const viewsKey = `modelryx-library-views:${username}`;
  const [views, setViews] = useState<LibraryView[]>(() => loadLibraryViews(viewsKey));
  const [selectedView, setSelectedView] = useState(prior?.selectedView ?? '');
  const [viewName, setViewName] = useState('');
  const [viewScope, setViewScope] = useState<'PERSONAL' | 'SHARED'>('PERSONAL');
  const [viewBusy, setViewBusy] = useState(false);
  const [viewError, setViewError] = useState('');
  const cadCatalog = useCadSystemCatalog();
  const viewManager = useDismissableDetails();
  const columns = useMemo(
    () =>
      searchColumns.map<ColumnDef<SearchRow>>((column) =>
        column.id === 'cad'
          ? { ...column, cell: ({ row }) => cadCatalog.label(row.original.cad_system) || '—' }
          : column
      ),
    [cadCatalog]
  );
  useEffect(() => {
    let active = true;
    api<SavedLibraryView[]>('/ui-views')
      .then((rows) => {
        if (!active) return;
        const serverViews: LibraryView[] = rows.map((row) => ({
          ...row.settings,
          id: row.id,
          name: row.name,
          scope: row.scope,
          can_edit: row.can_edit,
        }));
        const legacy = loadLibraryViews(viewsKey).filter(
          (row) =>
            !serverViews.some((saved) => saved.scope === 'PERSONAL' && saved.name === row.name)
        );
        setViews([...serverViews, ...legacy].sort((a, b) => a.name.localeCompare(b.name)));
      })
      .catch((reason) => {
        if (active)
          setViewError(reason instanceof Error ? reason.message : 'Unable to load saved views');
      });
    return () => {
      active = false;
    };
  }, [viewsKey]);
  const [visibility, setVisibility] = useState<VisibilityState>(prior?.visibility ?? {});
  const [sizing, setSizing] = useState<ColumnSizingState>(prior?.sizing ?? {});
  const [density, setDensity] = useState<'comfortable' | 'compact'>(prior?.density ?? 'compact');
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState(params.get('q') || '');
  const [name, setName] = useState(params.get('name') || '');
  const [pagination, setPagination] = useState<PaginationState>(
    prior?.pagination ?? {
      pageIndex: 0,
      pageSize: 10,
    }
  );
  const [sorting, setSorting] = useState<SortingState>(prior?.sorting ?? []);
  const [filters, setFilters] = useState<ColumnFiltersState>(prior?.filters ?? []);
  const text = params.get('text')?.trim();
  const [patternsOpen, setPatternsOpen] = useState(Boolean(query || name));
  const position = {
    selectedView,
    selection,
    pagination,
    filters,
    sorting,
    visibility,
    sizing,
    density,
  };
  // Keep table state with the history entry so Back returns to the inspected result.
  useEffect(() => {
    positions.set(location.key, {
      selectedView,
      selection,
      pagination,
      filters,
      sorting,
      visibility,
      sizing,
      density,
    });
    if (positions.size > 50) positions.delete(positions.keys().next().value!);
  }, [
    positions,
    location.key,
    selectedView,
    selection,
    pagination,
    filters,
    sorting,
    visibility,
    sizing,
    density,
  ]);
  const displayFilters = filters.map((filter) =>
    filter.id === 'cad' && Array.isArray(filter.value)
      ? {
          ...filter,
          value: [...new Set(filter.value.map((value: string) => cadCatalog.label(value)))],
        }
      : filter
  );
  const navigate = useNavigate();
  const appliedName = params.get('name') || '';
  const appliedQuery = params.get('q') || '';
  const sortFields: Record<string, string> = {
    item_number: 'item_number',
    name: 'name',
    item_type: 'item_type',
    revision: 'revision',
    cad: 'cad_system',
    status: 'item_status',
  };
  const filterFields: Record<string, string> = {
    item_type: 'item_types',
    cad: 'cad_systems',
    status: 'item_statuses',
  };
  const requestFilters: Record<string, unknown> = {
    ...(appliedQuery ? { item_number_regex: appliedQuery } : {}),
    ...(appliedName ? { name_regex: appliedName } : {}),
  };
  for (const filter of filters) {
    const field = filterFields[filter.id];
    if (field && Array.isArray(filter.value))
      requestFilters[field] = filter.value.map((value) =>
        value === BLANK_FILTER_VALUE ? null : value
      );
  }
  const payload = {
    entity_type: 'item',
    ...(text ? { text: { terms: [text] } } : {}),
    filters: requestFilters,
    limit: pagination.pageSize,
    offset: pagination.pageIndex * pagination.pageSize,
    include_facets: true,
    ...(sorting.length
      ? {
          sort: [
            {
              field: sortFields[sorting[0].id],
              direction: sorting[0].desc ? 'desc' : 'asc',
            },
          ],
        }
      : {}),
  };
  const requestKey = JSON.stringify(payload);
  const state = useLoad(
    useCallback(() => api<SearchResponse>('/search', 'POST', JSON.parse(requestKey)), [requestKey])
  );
  useEffect(() => {
    if (!state.loading && !state.error && state.data) {
      const lastPage = Math.max(0, Math.ceil(state.data.total / pagination.pageSize) - 1);
      if (pagination.pageIndex > lastPage)
        setPagination((current) => ({ ...current, pageIndex: lastPage }));
    }
  }, [state.loading, state.error, state.data, pagination.pageIndex, pagination.pageSize]);
  const changePagination = (updater: Updater<PaginationState>) => {
    setSelection(undefined);
    setPagination((current) => {
      const next = typeof updater === 'function' ? updater(current) : updater;
      return next.pageSize !== current.pageSize ? { ...next, pageIndex: 0 } : next;
    });
  };
  const changeSorting = (updater: Updater<SortingState>) => {
    setSelection(undefined);
    setSorting(updater);
    setSelectedView('');
    setPagination((current) => ({ ...current, pageIndex: 0 }));
  };
  const changeFilters = (updater: Updater<ColumnFiltersState>) => {
    setSelection(undefined);
    setFilters(typeof updater === 'function' ? updater(displayFilters) : updater);
    setSelectedView('');
    setPagination((current) => ({ ...current, pageIndex: 0 }));
  };
  const updateVisibility = (updater: Updater<VisibilityState>) => {
    setVisibility(updater);
    setSelectedView('');
  };
  const updateSizing = (updater: Updater<ColumnSizingState>) => {
    setSizing(updater);
    setSelectedView('');
  };
  const saveView = async () => {
    const label = viewName.trim().slice(0, 50);
    if (!label || viewBusy) return;
    const existing = views.find(
      (entry) => entry.name === label && entry.scope === viewScope && entry.id && entry.can_edit
    );
    const settings = {
      query: appliedQuery,
      itemName: appliedName,
      filters,
      sorting,
      visibility,
      sizing,
      pageSize: pagination.pageSize,
      density,
    };
    setViewBusy(true);
    setViewError('');
    try {
      const saved = await api<SavedLibraryView>(
        existing?.id ? `/ui-views/${encodeURIComponent(existing.id)}` : '/ui-views',
        existing?.id ? 'PUT' : 'POST',
        { name: label, scope: viewScope, settings }
      );
      setViews((current) =>
        [
          ...current.filter(
            (entry) => entry.id !== saved.id && !(entry.name === label && !entry.id)
          ),
          {
            ...saved.settings,
            id: saved.id,
            name: saved.name,
            scope: saved.scope,
            can_edit: saved.can_edit,
          },
        ].sort((a, b) => a.name.localeCompare(b.name))
      );
      localStorage.setItem(
        viewsKey,
        JSON.stringify(loadLibraryViews(viewsKey).filter((row) => row.name !== label))
      );
      setSelectedView(saved.id);
      setViewName(saved.name);
    } catch (reason) {
      setViewError(reason instanceof Error ? reason.message : 'Unable to save view');
    } finally {
      setViewBusy(false);
    }
  };
  const applyView = (key: string) => {
    setSelectedView(key);
    const view = views.find((entry) => (entry.id ?? `local:${entry.name}`) === key);
    if (!view) return;
    setParams(
      {
        ...(view.query ? { q: view.query } : {}),
        ...(view.itemName ? { name: view.itemName } : {}),
      },
      {
        state: {
          library: {
            ...view,
            selectedView: key,
            pagination: { pageIndex: 0, pageSize: view.pageSize || 10 },
          },
        },
      }
    );
  };
  useEffect(() => {
    const selected = views.find((entry) => (entry.id ?? `local:${entry.name}`) === selectedView);
    if (selected) {
      setViewName(selected.name);
      setViewScope(
        selected.scope === 'SHARED' && !isAdmin ? 'PERSONAL' : (selected.scope ?? 'PERSONAL')
      );
    }
  }, [selectedView, views, isAdmin]);
  const deleteView = async () => {
    if (!selectedView) return;
    const selected = views.find((entry) => (entry.id ?? `local:${entry.name}`) === selectedView);
    if (!selected || selected.can_edit === false || viewBusy) return;
    setViewBusy(true);
    setViewError('');
    try {
      if (selected.id) await api(`/ui-views/${encodeURIComponent(selected.id)}`, 'DELETE');
      else
        localStorage.setItem(
          viewsKey,
          JSON.stringify(loadLibraryViews(viewsKey).filter((row) => row.name !== selected.name))
        );
      setViews((current) => current.filter((entry) => entry !== selected));
      setSelectedView('');
      setViewName('');
    } catch (reason) {
      setViewError(reason instanceof Error ? reason.message : 'Unable to delete view');
    } finally {
      setViewBusy(false);
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setSelectedView('');
    setPagination((current) => ({ ...current, pageIndex: 0 }));
    setParams(
      {
        ...(query.trim() ? { q: query.trim() } : {}),
        ...(name.trim() ? { name: name.trim() } : {}),
        ...(text ? { text } : {}),
      },
      {
        state: {
          library: {
            ...position,
            selection: undefined,
            selectedView: '',
            pagination: { ...pagination, pageIndex: 0 },
          },
        },
      }
    );
  };
  const inspected = state.data?.results.find((row) => itemTarget(row) === selection);
  const values = (items: (string | null)[] | undefined) =>
    (items ?? []).map((value) => value || BLANK_FILTER_VALUE);
  return (
    <>
      <PageHeader
        title="Library"
        badge={
          state.data && !state.error ? (
            <span className="result-count">{state.data.total.toLocaleString()} items</span>
          ) : undefined
        }
        actions={
          <>
            <Link className="button button--secondary button-link" to="/engineering-search">
              <Search size={15} />
              Engineering search
            </Link>
            {canCreate && (
              <Link className="button button--primary button-link" to="/checkin">
                <Plus size={16} />
                New item
              </Link>
            )}
          </>
        }
      />
      <div className="library-toolbar">
        <button
          className="button button--secondary"
          aria-expanded={patternsOpen}
          onClick={() => setPatternsOpen(!patternsOpen)}
        >
          <SlidersHorizontal size={15} />
          Filters
        </button>
        {text && (
          <Link className="search-chip" title="Clear text search" to="/library">
            {text} ×
          </Link>
        )}
        {patternsOpen && (
          <form className="filters" onSubmit={submit} role="search" aria-label="Library search">
            <label>
              <span className="sr-only">Item number pattern</span>
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                maxLength={100}
                placeholder="Item number regex"
              />
            </label>
            <label>
              <span className="sr-only">Name pattern</span>
              <input
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={100}
                placeholder="Name regex"
              />
            </label>
            <Button type="submit">Search</Button>
            <Button
              variant="ghost"
              onClick={() => {
                setQuery('');
                setName('');
                setSelectedView('');
                setFilters([]);
                setPagination((current) => ({ ...current, pageIndex: 0 }));
                setParams({});
              }}
            >
              Clear
            </Button>
          </form>
        )}
        <div className="library-views" aria-label="Library views" role="group">
          <label>
            <span className="sr-only">Saved view</span>
            <select value={selectedView} onChange={(event) => applyView(event.target.value)}>
              <option value="">View: current settings</option>
              {views.map((view) => (
                <option
                  value={view.id ?? `local:${view.name}`}
                  key={view.id ?? `local:${view.name}`}
                >
                  {view.name}
                  {view.scope === 'SHARED' ? ' · Shared' : !view.id ? ' · This browser' : ''}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="sr-only">Row density</span>
            <select
              value={density}
              onChange={(event) => {
                setDensity(event.target.value === 'compact' ? 'compact' : 'comfortable');
                setSelectedView('');
              }}
            >
              <option value="comfortable">Comfortable rows</option>
              <option value="compact">Compact rows</option>
            </select>
          </label>
          {!text && (
            <details className="library-view-manage" ref={viewManager}>
              <summary className="button button--secondary">Save view…</summary>
              <div className="library-view-panel">
                <label>
                  View name
                  <input
                    value={viewName}
                    maxLength={50}
                    onChange={(event) => setViewName(event.target.value)}
                    placeholder="e.g. Active CAD parts"
                  />
                </label>
                {isAdmin && (
                  <label>
                    Visibility
                    <select
                      value={viewScope}
                      onChange={(event) => {
                        setViewScope(event.target.value === 'SHARED' ? 'SHARED' : 'PERSONAL');
                        setSelectedView('');
                      }}
                    >
                      <option value="PERSONAL">Only me</option>
                      <option value="SHARED">All users</option>
                    </select>
                  </label>
                )}
                <div className="library-view-panel-actions">
                  <Button
                    variant="ghost"
                    disabled={
                      !selectedView ||
                      views.find((entry) => (entry.id ?? `local:${entry.name}`) === selectedView)
                        ?.can_edit === false ||
                      viewBusy
                    }
                    onClick={() => void deleteView()}
                  >
                    Delete view
                  </Button>
                  <Button disabled={!viewName.trim() || viewBusy} onClick={() => void saveView()}>
                    {viewBusy ? 'Saving…' : 'Save current view'}
                  </Button>
                </div>
                <small>
                  Personal views follow your account. Administrators can publish a view to all
                  users.
                </small>
              </div>
            </details>
          )}
        </div>
      </div>
      {viewError && (
        <p className="error" role="alert">
          Saved views: {viewError}
        </p>
      )}
      {(!state.data || state.error) && <State {...state} />}
      {!state.error && state.data && (
        <>
          {state.data.warnings?.map((w) => (
            <p className="warning" key={w}>
              {w}
            </p>
          ))}
          <div className="library-layout">
            <DataTable
              inspection={{
                selected: selection,
                select: (row) => setSelection(itemTarget(row)),
                open: (row) => navigate(itemTarget(row)),
              }}
              data={state.data.results}
              columns={columns}
              filterColumnIds={['item_type', 'cad', 'status']}
              getRowId={itemTarget}
              loading={state.loading}
              keepRowsWhileLoading
              layout={{
                visibility,
                sizing,
                onVisibilityChange: updateVisibility,
                onSizingChange: updateSizing,
              }}
              density={density}
              server={{
                total: state.data.total,
                pagination,
                onPaginationChange: changePagination,
                sorting,
                onSortingChange: changeSorting,
                filters: displayFilters,
                onFiltersChange: changeFilters,
                filterOptions: {
                  item_type: values(state.data.facets?.item_types),
                  cad: [
                    ...new Set([
                      ...values(state.data.facets?.cad_systems).map(cadCatalog.label),
                      ...cadCatalog.systems
                        .filter((system) => system.hasWorker)
                        .map((system) => system.label),
                    ]),
                  ],
                  status: values(state.data.facets?.item_statuses),
                },
              }}
              rowActions={(row) => [
                { label: 'Inspect', onSelect: () => setSelection(itemTarget(row)) },
                {
                  label: 'Open item',
                  onSelect: () => navigate(`/items/${encodeURIComponent(row.item_id)}`),
                },
                ...(row.revision_id
                  ? [
                      {
                        label: 'Open revision',
                        onSelect: () => navigate(itemTarget(row)),
                      },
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
              ]}
            />
            {inspected && (
              <LibraryInspector
                key={selection}
                row={inspected}
                close={() => setSelection(undefined)}
              />
            )}
          </div>
        </>
      )}
    </>
  );
}
function PersonalItems({ kind }: { kind: 'recent' | 'favorites' }) {
  const state = useLoad(
    useCallback(
      async () =>
        kind === 'favorites'
          ? {
              favorites: (await api<{ items: { item: Item }[] }>('/items/favorites')).items.map(
                (entry) => entry.item
              ),
              activity: [] as Activity[],
            }
          : {
              favorites: [] as Item[],
              activity: await api<Activity[]>('/me/activity?limit=100'),
            },
      [kind]
    )
  );
  const activityColumns: ColumnDef<Activity>[] = [
    {
      accessorKey: 'action',
      header: 'Activity',
      cell: ({ getValue }) => String(getValue()).replaceAll('.', ' '),
    },
    { accessorKey: 'entity_type', header: 'Type' },
    {
      accessorKey: 'occurred_at',
      header: 'When',
      cell: ({ getValue }) => new Date(String(getValue())).toLocaleString(),
    },
  ];
  return (
    <>
      <PageHeader
        title={kind === 'recent' ? 'Recent activity' : 'Favorites'}
        description={
          kind === 'recent'
            ? 'Your latest activity, up to 100 entries.'
            : 'Items you have saved for quick access.'
        }
      />
      <State {...state} />
      {state.data &&
        !state.error &&
        (kind === 'favorites' ? (
          <DataTable
            initialPageSize={5}
            pageSizeOptions={[5, 10, 25]}
            hidePagination={state.data.favorites.length <= 5}
            data={state.data.favorites}
            columns={itemColumns}
            getRowId={(row) => row.id}
            loading={state.loading}
          />
        ) : (
          <DataTable
            data={state.data.activity}
            columns={activityColumns}
            getRowId={(_row, index) => String(index)}
            loading={state.loading}
          />
        ))}
    </>
  );
}
type Activity = { action: string; entity_type: string; occurred_at: string };
function Workspace() {
  const state = useLoad(
    useCallback(() => api<{ checked_out: Item[]; uploads: Upload[] }>('/me/workspace'), [])
  );
  const navigate = useNavigate();
  const [scope, setScope] = useState('active');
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
  const cols: ColumnDef<Upload>[] = [
    {
      id: 'name',
      header: 'Item or file',
      accessorFn: (r) => r.item_number || r.primary_filename || r.item_name || '—',
    },
    { accessorKey: 'operation', header: 'Operation' },
    {
      id: 'state',
      header: 'Workflow state',
      accessorFn: (r) => r.workflow_state || r.status,
    },
    {
      accessorKey: 'progress_percent',
      header: 'Transfer progress',
      cell: ({ getValue }) => `${getValue()}%`,
    },
  ];
  return (
    <>
      <PageHeader title="Workspace" description="Your checked-out items and upload tasks." />
      <div className="workspace-search">
        <label>
          Search workspace{' '}
          <input
            value={workspaceQuery}
            onChange={(event) => setWorkspaceQuery(event.target.value)}
            placeholder="Item number, name or file"
          />
        </label>
        <Button variant="secondary" onClick={state.retry}>
          Refresh
        </Button>
      </div>
      <State {...state} />
      {taskError && (
        <p role="alert" className="error">
          {taskError}
        </p>
      )}
      {state.data && !state.error && (
        <div className="stack">
          <section>
            <div className="section-heading">
              <div>
                <h2>Checked out</h2>
                <p>Items in your workspace</p>
              </div>
            </div>
            <DataTable
              data={state.data.checked_out.filter((row) =>
                `${row.item_number} ${row.name}`
                  .toLocaleLowerCase()
                  .includes(workspaceQuery.trim().toLocaleLowerCase())
              )}
              columns={[
                ...itemColumns,
                {
                  id: 'revision',
                  header: 'Workspace revision',
                  accessorFn: (r) => r.workspace_revision_code || r.current_revision_code || '—',
                  cell: ({ row }) =>
                    row.original.workspace_revision_id ? (
                      <Link
                        to={`/items/${row.original.id}/revisions/${row.original.workspace_revision_id}`}
                      >
                        {row.original.workspace_revision_code || 'Open revision'}
                      </Link>
                    ) : (
                      row.original.current_revision_code || '—'
                    ),
                },
              ]}
              getRowId={(row) => row.id}
              rowActions={(row) =>
                row.workspace_revision_id
                  ? [
                      {
                        label: 'Continue editing',
                        onSelect: () =>
                          navigate(
                            `/items/${encodeURIComponent(row.id)}/revisions/${encodeURIComponent(row.workspace_revision_id!)}?section=edit`
                          ),
                      },
                    ]
                  : []
              }
              emptyMessage="No checked-out items."
            />
          </section>
          <section>
            <div className="section-heading">
              <div>
                <h2>Upload tasks</h2>
                <p>Transfer and staging activity</p>
              </div>
            </div>
            <label>
              Tasks{' '}
              <select value={scope} onChange={(event) => setScope(event.target.value)}>
                <option value="active">Active</option>
                <option value="archived">Archived</option>
                <option value="all">All</option>
              </select>
            </label>
            <DataTable
              data={state.data.uploads.filter(
                (row) =>
                  (scope === 'all' ||
                    (scope === 'archived' ? row.is_archived : !row.is_archived)) &&
                  `${row.item_number ?? ''} ${row.item_name ?? ''} ${row.primary_filename ?? ''} ${row.operation}`
                    .toLocaleLowerCase()
                    .includes(workspaceQuery.trim().toLocaleLowerCase())
              )}
              columns={cols}
              getRowId={(row) => row.id}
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
                ...(task.can_edit || task.can_resume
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
              emptyMessage="No tasks."
            />
          </section>
        </div>
      )}
    </>
  );
}
const iconProps = {
  width: 18,
  height: 18,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 2,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
};
function BellIcon() {
  return (
    <svg {...iconProps}>
      <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
      <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
    </svg>
  );
}
function MoonIcon() {
  return (
    <svg {...iconProps}>
      <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
    </svg>
  );
}
function SunIcon() {
  return (
    <svg {...iconProps}>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
    </svg>
  );
}
function initials(name: string) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return (
    (parts[0]?.[0] ?? '?') + (parts.length > 1 ? (parts[parts.length - 1][0] ?? '') : '')
  ).toUpperCase();
}
/** The signed-in person: name, open-source licenses and sign out, behind their initials. */
function UserMenu({ name, signOut }: { name: string; signOut: () => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);
  return (
    <div className="user-menu" ref={ref}>
      <button
        type="button"
        className="user-menu-button"
        aria-haspopup="true"
        aria-expanded={open}
        aria-label={`Account: ${name}`}
        onClick={() => setOpen((current) => !current)}
      >
        <span aria-hidden="true">{initials(name)}</span>
      </button>
      {open && (
        <div className="user-menu-popover">
          <strong>{name}</strong>
          <a href={`${import.meta.env.BASE_URL}third-party-licenses.txt`}>Open-source licenses</a>
          <Button variant="secondary" onClick={signOut}>
            Sign out
          </Button>
        </div>
      )}
    </div>
  );
}
function Shell({ session, signOut }: { session: Session; signOut: () => void }) {
  const [positions] = useState(() => new Map<string, LibraryPosition>());
  const [unread, setUnread] = useState(0);
  useEffect(() => {
    let active = true;
    const refresh = () => {
      void api<unknown[]>('/me/notifications?unread_only=true&limit=100')
        .then((rows) => {
          if (active) setUnread(rows.length);
        })
        .catch(() => undefined);
    };
    refresh();
    const timer = window.setInterval(refresh, 60000);
    window.addEventListener('modelryx-notifications-changed', refresh);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener('modelryx-notifications-changed', refresh);
    };
  }, []);
  const [dark, setDark] = useState(() => localStorage.getItem('modelryx-new-theme') === 'dark');
  const location = useLocation();
  return (
    <AssistantProvider>
      <div className="app" data-theme={dark ? 'dark' : 'light'}>
        <a className="skip-link" href="#main">
          Skip to content
        </a>
        <header className="topbar">
          <Link className="brand" to="/">
            <img width="32" height="32" src="/mark.svg" alt="" />{' '}
            <span className="brand-name">Modelryx</span>
          </Link>
          <GlobalSearch />
          <AssistantLauncher fullPage={location.pathname === '/ai'} />
          <div className="top-actions">
            <NavLink
              className="top-icon-button notification-link"
              to="/notifications"
              aria-label={unread > 0 ? `Notifications, ${unread} unread` : 'Notifications'}
              title="Notifications"
            >
              <BellIcon />
              {unread > 0 && (
                <span className="notification-badge" aria-hidden="true">
                  {unread > 99 ? '99+' : unread}
                </span>
              )}
            </NavLink>
            <button
              type="button"
              className="top-icon-button"
              aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
              title={dark ? 'Light mode' : 'Dark mode'}
              onClick={() =>
                setDark((current) => {
                  localStorage.setItem('modelryx-new-theme', current ? 'light' : 'dark');
                  return !current;
                })
              }
            >
              {dark ? <SunIcon /> : <MoonIcon />}
            </button>
            <UserMenu name={session.display_name} signOut={signOut} />
          </div>
        </header>
        <div className="shell">
          <Navigation session={session} />
          <main id="main" className="content">
            <Routes>
              <Route path="/" element={<Home session={session} />} />
              <Route
                path="/engineering-search"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <AdvancedSearch />
                  </Suspense>
                }
              />
              <Route
                path="/library"
                element={
                  <Library
                    key={location.key}
                    positions={positions}
                    username={session.subject}
                    isAdmin={session.roles.includes('administrator')}
                    canCreate={session.roles.some((role) =>
                      ['designer', 'engineer', 'reviewer', 'administrator'].includes(role)
                    )}
                  />
                }
              />
              <Route
                path="/checkin"
                element={
                  session.roles.some((role) =>
                    ['designer', 'engineer', 'reviewer', 'administrator'].includes(role)
                  ) ? (
                    <Suspense fallback={<p role="status">Loading New Item…</p>}>
                      <CheckinWorkflow />
                    </Suspense>
                  ) : (
                    <p role="alert">Creating items requires engineering access.</p>
                  )
                }
              />
              <Route
                path="/stages"
                element={
                  <Suspense fallback={<p role="status">Loading stages…</p>}>
                    <StagesPage isAdmin={session.roles.includes('administrator')} />
                  </Suspense>
                }
              />
              <Route path="/recent" element={<PersonalItems kind="recent" />} />
              <Route path="/favorites" element={<PersonalItems kind="favorites" />} />
              <Route path="/workspace" element={<Workspace />} />
              <Route
                path="/notifications"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <Notifications />
                  </Suspense>
                }
              />
              <Route
                path="/reviews"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <Reviews
                      canReview={session.roles.some((role) =>
                        ['reviewer', 'administrator'].includes(role)
                      )}
                    />
                  </Suspense>
                }
              />
              <Route
                path="/ai"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <Assistant />
                  </Suspense>
                }
              />
              <Route
                path="/items/:itemId/attachments/edit"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <AttachmentEditor />
                  </Suspense>
                }
              />
              <Route
                path="/engineering-changes"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <EngineeringChanges />
                  </Suspense>
                }
              />
              <Route
                path="/engineering-changes/new"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <EngineeringChanges create />
                  </Suspense>
                }
              />
              <Route
                path="/engineering-changes/:changeId"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <EngineeringChanges />
                  </Suspense>
                }
              />
              <Route
                path="/items/:itemId/revisions/:revisionId/attachments/edit"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <AttachmentEditor />
                  </Suspense>
                }
              />
              <Route
                path="/items/:itemId/compare"
                element={
                  <Suspense fallback={<p>Loading…</p>}>
                    <Comparison />
                  </Suspense>
                }
              />
              <Route
                path="/items/:itemId/revisions/:revisionId/generate-preview"
                element={<Navigate to="..?section=generate" relative="path" replace />}
              />
              <Route
                path="/admin"
                element={
                  <AdminConsole
                    isAdmin={session.roles.includes('administrator')}
                    currentUsername={session.subject}
                  />
                }
              />
              <Route
                path="/items/:itemId"
                element={
                  <ItemWorkspace
                    isAdmin={session.roles.includes('administrator')}
                    canReview={session.roles.some((role) =>
                      ['reviewer', 'administrator'].includes(role)
                    )}
                    canRelease={session.roles.some((role) =>
                      ['designer', 'engineer', 'administrator'].includes(role)
                    )}
                    canEdit={session.roles.some((role) =>
                      ['designer', 'engineer', 'reviewer', 'administrator'].includes(role)
                    )}
                  />
                }
              />
              <Route
                path="/items/:itemId/revisions/:revisionId"
                element={
                  <ItemWorkspace
                    isAdmin={session.roles.includes('administrator')}
                    canReview={session.roles.some((role) =>
                      ['reviewer', 'administrator'].includes(role)
                    )}
                    canRelease={session.roles.some((role) =>
                      ['designer', 'engineer', 'administrator'].includes(role)
                    )}
                    canEdit={session.roles.some((role) =>
                      ['designer', 'engineer', 'reviewer', 'administrator'].includes(role)
                    )}
                  />
                }
              />
              <Route
                path="*"
                element={
                  <>
                    <h1>Page not found</h1>
                    <Link to="/">Return home</Link>
                  </>
                }
              />
            </Routes>
          </main>
          <AssistantPanel hidden={location.pathname === '/ai'} />
        </div>
      </div>
    </AssistantProvider>
  );
}
function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(() => Boolean(localStorage.getItem('modelryx-server')));
  useEffect(() => {
    const reset = () => setSession(null);
    window.addEventListener(AUTH_REQUIRED_EVENT, reset);
    if (localStorage.getItem('modelryx-server'))
      restoreSession()
        .then((restored) => (restored ? api<Session>('/session') : null))
        .then(setSession)
        .catch(() => setSession(null))
        .finally(() => setChecking(false));
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, reset);
  }, []);
  if (checking)
    return (
      <main className="signin">
        <p role="status">Validating session…</p>
      </main>
    );
  if (!session) return <SignIn onSession={setSession} />;
  return (
    <Shell
      session={session}
      signOut={() => {
        void signOut().finally(() => setSession(null));
      }}
    />
  );
}
createRoot(document.getElementById('root')!).render(
  <BrowserRouter>
    <App />
  </BrowserRouter>
);
