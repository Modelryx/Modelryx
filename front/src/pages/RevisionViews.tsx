import { Box, Download } from 'lucide-react';
import { ListSearch, ViewOptions, matchesQuery } from '../components/ListTools';
import { revisionViewPath } from './RevisionNavigation';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { ColumnDef } from '@tanstack/react-table';
import { api, type Item, type Revision } from '../api';

import { Button } from '../components/Button';
import { DataTable } from '../components/DataTable';
import { ResourceState, useResource } from '../components/ResourceState';
import { BomExportDialog } from './BomExportDialog';

export type Occurrence = {
  id: string;
  occurrence_key: string;
  source_reference: string;
  reference_designator: string | null;
  quantity: number;
  is_suppressed: boolean;
  is_visible: boolean;
  child_item: Item;
  child_revision: Revision;
  children: Occurrence[];
};
export type Bom = {
  assembly_item: Item;
  assembly_revision: Revision;
  release_root_id?: string | null;
  occurrences: Occurrence[];
};
type Relationship = {
  id: string;
  relationship_type: string;
  direction: 'reference' | 'referenced_by';
  item_id: string;
  item_number: string;
  item_name: string;
  source_revision_id: string;
  target_revision_id: string | null;
  revision_code: string | null;
  occurrence_count?: number;
};
export type WhereUsed = {
  revision_id: string;
  items: {
    occurrence_id: string;
    occurrence_key: string;
    parent_item: Item;
    parent_revision: Revision;
    direct: boolean;
    depth: number;
    total_quantity: number;
    occurrence_count?: number;
  }[];
  warnings: string[];
};
function Title({ name, description }: { name: string; description: string }) {
  return (
    <div className="section-heading">
      <div>
        <h2>{name}</h2>
        <p>{description}</p>
      </div>
    </div>
  );
}
export function revisionLink(itemId: string, revisionId: string) {
  return `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}`;
}
type StructureRow = {
  node: Occurrence;
  childPath: string;
  depth: number;
  path: string;
  key: string;
  expanded: boolean;
  canExpand: boolean;
};
type ComponentTotal = {
  item: Item;
  revision: Revision;
  occurrences: number;
  quantity: number;
  suppressed: number;
};

function componentTotals(occurrences: Occurrence[]) {
  const totals = new Map<string, ComponentTotal>();
  for (const node of occurrences) {
    const id = node.child_revision.id;
    const total = totals.get(id) ?? {
      item: node.child_item,
      revision: node.child_revision,
      occurrences: 0,
      quantity: 0,
      suppressed: 0,
    };
    total.occurrences++;
    if (node.is_suppressed) total.suppressed += node.quantity;
    else total.quantity += node.quantity;
    totals.set(id, total);
  }
  return [...totals.values()];
}

const totalColumns: ColumnDef<ComponentTotal>[] = [
  {
    id: 'number',
    header: 'Item number',
    accessorFn: (row) => row.item.item_number,
    cell: ({ row }) => (
      <Link to={revisionLink(row.original.item.id, row.original.revision.id)}>
        {row.original.item.item_number}
      </Link>
    ),
  },
  { id: 'name', header: 'Name', accessorFn: (row) => row.item.name },
  { id: 'revision', header: 'Revision', accessorFn: (row) => row.revision.revision_code },
  { accessorKey: 'occurrences', header: 'Occurrences' },
  { accessorKey: 'quantity', header: 'Active qty' },
  { accessorKey: 'suppressed', header: 'Suppressed qty' },
];

function StructureTable({
  bom,
  revisionId,
  historical,
}: {
  bom: Bom;
  revisionId: string;
  historical: boolean;
}) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [childrenByPath, setChildrenByPath] = useState<Record<string, Bom>>({});
  const [loadingPath, setLoadingPath] = useState('');
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [view, setView] = useState('tree');
  const totals = componentTotals(bom.occurrences);
  const rows: StructureRow[] = [];
  const visit = (
    nodes: Occurrence[],
    depth: number,
    parentKey: string,
    parentPath: string,
    ancestors: Set<string>,
    releaseRootId?: string | null
  ) => {
    nodes.forEach((node) => {
      const key = `${parentKey}/${node.id}`;
      const label = node.reference_designator || node.occurrence_key;
      const path = parentPath ? `${parentPath} / ${label}` : label;
      // The same revision can occur in different released subassemblies at different versions.
      const base = revisionLink(node.child_item.id, node.child_revision.id);
      const childPath = `${base}/bom?depth=1${releaseRootId ? `&release_root_id=${encodeURIComponent(releaseRootId)}` : ''}`;
      const loaded = childrenByPath[childPath];
      const children = loaded?.occurrences ?? node.children;
      const canExpand =
        !historical &&
        node.child_item.item_type === 'ASSEMBLY' &&
        !ancestors.has(node.child_revision.id) &&
        (!loaded || children.length > 0);
      const isExpanded = expanded.has(key);
      rows.push({ node, childPath, depth, path, key, expanded: isExpanded, canExpand });
      if (isExpanded && canExpand)
        visit(
          children,
          depth + 1,
          key,
          path,
          new Set([...ancestors, node.child_revision.id]),
          releaseRootId ?? loaded?.release_root_id
        );
    });
  };
  visit(bom.occurrences, 0, '', '', new Set([revisionId]), bom.release_root_id);
  const toggle = async (entry: StructureRow) => {
    if (entry.expanded) {
      setExpanded((current) => {
        const next = new Set(current);
        next.delete(entry.key);
        return next;
      });
      return;
    }
    const { childPath } = entry;
    if (!childrenByPath[childPath]) {
      setLoadingPath(childPath);
      setError('');
      try {
        const result = await api<Bom>(childPath);
        setChildrenByPath((current) => ({ ...current, [childPath]: result }));
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : 'Unable to load child assembly');
        return;
      } finally {
        setLoadingPath('');
      }
    }
    setExpanded((current) => new Set(current).add(entry.key));
  };
  const search = query.trim().toLocaleLowerCase();
  const matches = new Set<string>();
  if (search)
    rows.forEach((row) => {
      if (
        ![
          row.path,
          row.node.child_item.item_number,
          row.node.child_item.name,
          row.node.child_revision.revision_code,
        ].some((value) => value.toLocaleLowerCase().includes(search))
      )
        return;
      let key = row.key;
      while (key) {
        matches.add(key);
        key = key.slice(0, key.lastIndexOf('/'));
      }
    });
  const visibleRows = search ? rows.filter((row) => matches.has(row.key)) : rows;
  const columns: ColumnDef<StructureRow>[] = [
    {
      id: 'occurrence',
      header: 'Occurrence',
      size: 208,
      enableSorting: false,
      enableHiding: false,
      accessorFn: (row) => row.path,
      cell: ({ row }) => {
        const entry = row.original;
        const label = entry.node.reference_designator || entry.node.occurrence_key;
        return (
          <div
            className="structure-cell"
            style={{ paddingLeft: `${Math.min(entry.depth, 12) * 18}px` }}
          >
            <span className="sr-only">
              Level {entry.depth + 1}; path {entry.path}.{' '}
            </span>
            {entry.canExpand ? (
              <button
                type="button"
                className="structure-toggle"
                aria-label={`${entry.expanded ? 'Collapse' : 'Expand'} ${entry.path}`}
                aria-expanded={entry.expanded}
                disabled={loadingPath === entry.childPath}
                onClick={() => void toggle(entry)}
              >
                {loadingPath === entry.childPath ? '…' : entry.expanded ? '▾' : '▸'}
              </button>
            ) : (
              <span className="structure-toggle-spacer" aria-hidden="true" />
            )}
            <span title={entry.path}>{label}</span>
          </div>
        );
      },
    },
    {
      id: 'item',
      header: 'Item number',
      size: 145,
      enableSorting: false,
      accessorFn: (row) => row.node.child_item.item_number,
      cell: ({ row }) => (
        <Link
          to={revisionLink(row.original.node.child_item.id, row.original.node.child_revision.id)}
        >
          {row.original.node.child_item.item_number}
        </Link>
      ),
    },
    {
      id: 'name',
      header: 'Name',
      minSize: 160,
      enableSorting: false,
      accessorFn: (row) => row.node.child_item.name,
    },
    {
      id: 'revision',
      header: 'Revision',
      size: 95,
      enableSorting: false,
      accessorFn: (row) => row.node.child_revision.revision_code,
      cell: ({ row }) => (
        <Link
          to={revisionLink(row.original.node.child_item.id, row.original.node.child_revision.id)}
        >
          {row.original.node.child_revision.revision_code}
        </Link>
      ),
    },
    {
      id: 'quantity',
      header: 'Quantity',
      size: 90,
      enableSorting: false,
      accessorFn: (row) => row.node.quantity,
    },
    { id: 'level', header: 'Level', enableSorting: false, accessorFn: (row) => row.depth + 1 },
    {
      id: 'path',
      header: 'Occurrence path',
      size: 220,
      enableSorting: false,
      accessorFn: (row) => row.path,
    },
    {
      id: 'suppressed',
      header: 'Suppression',
      size: 130,
      enableSorting: false,
      accessorFn: (row) => (row.node.is_suppressed ? 'Suppressed' : 'Not suppressed'),
    },
    {
      id: 'visibility',
      header: 'Visibility',
      size: 95,
      enableSorting: false,
      accessorFn: (row) => (row.node.is_visible === false ? 'Hidden' : 'Visible'),
    },
  ];
  return (
    <>
      <div className="list-tools">
        <ViewOptions
          label="BOM view"
          value={view}
          onChange={(value) => {
            setView(value);
            setQuery('');
          }}
          options={[
            { key: 'tree', label: 'Hierarchy' },
            { key: 'totals', label: 'Direct components', count: totals.length },
          ]}
        />
        <ListSearch
          label={view === 'tree' ? 'Find in loaded structure' : 'Find direct components'}
          placeholder={
            view === 'tree' ? 'Occurrence, item or revision' : 'Item number, name or revision'
          }
          value={query}
          onChange={setQuery}
        />
      </div>
      {view === 'totals' ? (
        <>
          <p className="section-description">
            Quantities by child revision at the first level. Suppressed quantities are shown
            separately.
          </p>
          <DataTable
            data={totals.filter((row) =>
              matchesQuery(query, row.item.name, row.item.item_number, row.revision.revision_code)
            )}
            columns={totalColumns}
            getRowId={(row) => row.revision.id}
            emptyMessage={search ? 'No matching components.' : 'No direct components.'}
          />
        </>
      ) : (
        <>
          {!historical && (
            <p className="section-description">
              Expand assemblies one level at a time. Search covers expanded branches.
            </p>
          )}
          {error && (
            <p className="section-error" role="alert">
              {error}
            </p>
          )}
          <DataTable
            data={visibleRows}
            columns={columns}
            getRowId={(row) => row.key}
            initialPageSize={25}
            defaultColumnVisibility={{ level: false, path: false }}
            emptyMessage={
              search
                ? 'No loaded occurrences match.'
                : 'No assembly occurrences are recorded for this revision.'
            }
          />
        </>
      )}
    </>
  );
}
export function StructureSection({
  item,
  revisionId,
  snapshotId,
}: {
  item: Item;
  revisionId: string;
  snapshotId?: string;
}) {
  const base = revisionLink(item.id, revisionId);
  const isAssembly = item.item_type === 'ASSEMBLY';
  const path = `${base}/bom?depth=1${snapshotId ? `&snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`;
  const state = useResource<Bom>(isAssembly ? path : null);
  const bom = !state.loading && !state.error ? state.data : undefined;
  const [exporting, setExporting] = useState(false);
  return (
    <section>
      <div className="section-heading">
        <h2>Bill of materials</h2>
        <div className="bom-actions">
          <Link className="line-action" to={revisionViewPath(base, 'preview', snapshotId)}>
            <Box size={16} />
            Open model
          </Link>
          {!!bom?.occurrences.length && (
            <Button variant="secondary" className="line-action" onClick={() => setExporting(true)}>
              <Download size={16} />
              Export
            </Button>
          )}
        </div>
      </div>
      {exporting && bom && (
        <BomExportDialog
          bom={bom}
          path={base}
          snapshotId={snapshotId}
          onClose={() => setExporting(false)}
        />
      )}
      {snapshotId && isAssembly && (
        <p className="section-description">
          Historical structure shows this assembly version&apos;s direct occurrences. Child
          assemblies are not expanded because their content versions were not pinned.
        </p>
      )}
      {isAssembly ? (
        <>
          <ResourceState state={state} />
          {bom && <StructureTable bom={bom} revisionId={revisionId} historical={!!snapshotId} />}
        </>
      ) : (
        <p className="empty-panel">
          This revision is not an assembly.{' '}
          <Link to={revisionViewPath(base, 'relationships', snapshotId)}>See where it is used</Link>
        </p>
      )}
    </section>
  );
}
function RelationshipTable({
  rows,
  direction,
}: {
  rows: Relationship[];
  direction: 'reference' | 'referenced_by';
}) {
  const columns: ColumnDef<Relationship>[] = [
    {
      accessorKey: 'item_number',
      header: 'Item number',
      cell: ({ row }) => {
        const relatedRevision =
          row.original.direction === 'reference'
            ? row.original.target_revision_id
            : row.original.source_revision_id;
        return (
          <Link
            to={
              relatedRevision
                ? revisionLink(row.original.item_id, relatedRevision)
                : `/items/${encodeURIComponent(row.original.item_id)}`
            }
          >
            {row.original.item_number}
          </Link>
        );
      },
    },
    { accessorKey: 'item_name', header: 'Name' },
    {
      id: 'revision',
      header: 'Referenced revision',
      accessorFn: (row) => row.revision_code || '—',
    },
    { accessorKey: 'relationship_type', header: 'Relationship' },
    { id: 'count', header: 'Occurrences', accessorFn: (row) => row.occurrence_count ?? 1 },
  ];
  return (
    <DataTable
      data={rows}
      columns={columns}
      getRowId={(row) => row.id}
      emptyMessage={direction === 'reference' ? 'No references.' : 'No incoming references.'}
    />
  );
}
function References({ path, direction }: { path: string; direction: Relationship['direction'] }) {
  const state = useResource<Relationship[]>(path);
  return (
    <>
      <ResourceState state={state} />
      {!state.loading && !state.error && state.data && (
        <RelationshipTable
          key={direction}
          rows={state.data.filter((row) => row.direction === direction)}
          direction={direction}
        />
      )}
    </>
  );
}
function WhereUsedSection({ path, scope }: { path: string; scope: string }) {
  const state = useResource<WhereUsed>(`${path}?scope=${scope}`);
  const columns: ColumnDef<WhereUsed['items'][number]>[] = [
    {
      id: 'item',
      header: 'Parent item',
      accessorFn: (row) => row.parent_item.item_number,
      cell: ({ row }) => (
        <Link to={revisionLink(row.original.parent_item.id, row.original.parent_revision.id)}>
          {row.original.parent_item.item_number}
        </Link>
      ),
    },
    { id: 'name', header: 'Name', accessorFn: (row) => row.parent_item.name },
    {
      id: 'revision',
      header: 'Parent revision',
      accessorFn: (row) => row.parent_revision.revision_code,
    },
    {
      id: 'relationship',
      header: 'Relationship',
      accessorFn: (row) => (row.direct ? 'Direct' : 'Indirect'),
    },
    { accessorKey: 'depth', header: 'Levels' },
    { accessorKey: 'total_quantity', header: 'Quantity' },
    { id: 'paths', header: 'Paths', accessorFn: (row) => row.occurrence_count ?? 1 },
  ];
  return (
    <section>
      <ResourceState state={state} />
      {!state.loading && !state.error && state.data && (
        <>
          {state.data.warnings.map((warning, index) => (
            <p className="warning" key={`${index}-${warning}`}>
              {warning}
            </p>
          ))}
          <DataTable
            data={state.data.items}
            columns={columns}
            getRowId={(row, index) => `${row.occurrence_id}:${index}`}
            emptyMessage="No parent assemblies reference this revision."
          />
        </>
      )}
    </section>
  );
}
export function RelationshipsSection({
  itemId,
  revisionId,
}: {
  itemId: string;
  revisionId: string;
}) {
  const root = revisionLink(itemId, revisionId);
  const [view, setView] = useState('parents');
  const [scope, setScope] = useState('current');
  return (
    <section>
      <Title
        name="Relationships"
        description={
          view === 'parents'
            ? 'Parent assemblies that reference this exact revision.'
            : view === 'reference'
              ? 'Items referenced by this revision.'
              : 'Items that reference this revision.'
        }
      />
      <div className="list-tools">
        <ViewOptions
          label="Relationship type"
          value={view}
          onChange={setView}
          options={[
            { key: 'parents', label: 'Where used' },
            { key: 'reference', label: 'References' },
            { key: 'referenced_by', label: 'Referenced by' },
          ]}
        />
        {view === 'parents' && (
          <label className="list-fields list-hint">
            Assembly revisions
            <select value={scope} onChange={(event) => setScope(event.target.value)}>
              <option value="current">Current</option>
              <option value="released">Released</option>
            </select>
          </label>
        )}
      </div>
      {view === 'parents' ? (
        <WhereUsedSection scope={scope} path={root + '/where-used'} />
      ) : (
        <References
          direction={view === 'reference' ? 'reference' : 'referenced_by'}
          path={root + '/relationships'}
        />
      )}
    </section>
  );
}
