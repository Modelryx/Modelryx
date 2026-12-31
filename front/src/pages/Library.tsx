import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import type {
  ColumnDef,
  ColumnFiltersState,
  ColumnSizingState,
  PaginationState,
  SortingState,
  Updater,
  VisibilityState,
} from '@tanstack/react-table';
import { Box, Boxes, Download, Plus, Search, SlidersHorizontal, Upload } from 'lucide-react';
import { api, type SearchResponse, type SearchRow } from '../api';
import { useCadSystemCatalog } from '../cad-systems';
import { Button } from '../components/Button';
import { BLANK_FILTER_VALUE, DataTable } from '../components/DataTable';
import { LoadState as State, useLoad } from '../components/LoadState';
import { PageHeader } from '../components/PageHeader';
import { LibraryExportDialog } from './LibraryExportDialog';
import { LibraryInspector, itemTarget } from './LibraryInspector';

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

export type LibraryPosition = Pick<
  LibraryView,
  'filters' | 'sorting' | 'visibility' | 'sizing' | 'density'
> & {
  selectedView: string;
  selection?: string;
  pagination: PaginationState;
};
export function Library({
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
  const [exporting, setExporting] = useState(false);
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
            <Button
              variant="secondary"
              className="button-link"
              disabled={state.loading || !!state.error || !state.data?.total}
              onClick={() => setExporting(true)}
            >
              <Download size={15} />
              Export
            </Button>
            <Link className="button button--secondary button-link" to="/engineering-search">
              <Search size={15} />
              Engineering search
            </Link>
            {canCreate && (
              <Link className="button button--secondary button-link" to="/library/import">
                <Upload size={15} />
                Import
              </Link>
            )}
            {canCreate && (
              <Link className="button button--primary button-link" to="/checkin">
                <Plus size={16} />
                New item
              </Link>
            )}
          </>
        }
      />
      {exporting && state.data && (
        <LibraryExportDialog
          search={payload}
          total={state.data.total}
          onClose={() => setExporting(false)}
        />
      )}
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
