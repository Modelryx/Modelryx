import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { ColumnDef } from '@tanstack/react-table';
import { api, type Item, type Revision } from '../api';

import { DataTable } from '../components/DataTable';
import { ResourceState, useResource } from '../components/ResourceState';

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
export type Bom = { assembly_item: Item; assembly_revision: Revision; occurrences: Occurrence[] };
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
  depth: number;
  path: string;
  key: string;
  expanded: boolean;
  canExpand: boolean;
};
function StructureTable({
  occurrences,
  revisionId,
  historical,
}: {
  occurrences: Occurrence[];
  revisionId: string;
  historical: boolean;
}) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const [childrenByRevision, setChildrenByRevision] = useState<Record<string, Occurrence[]>>({});
  const [loadingRevision, setLoadingRevision] = useState('');
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const rows: StructureRow[] = [];
  const visit = (
    nodes: Occurrence[],
    depth: number,
    parentKey: string,
    parentPath: string,
    ancestors: Set<string>
  ) => {
    nodes.forEach((node) => {
      const key = `${parentKey}/${node.id}`;
      const label = node.reference_designator || node.occurrence_key;
      const path = parentPath ? `${parentPath} / ${label}` : label;
      const children = childrenByRevision[node.child_revision.id] ?? node.children;
      const canExpand =
        !historical &&
        node.child_item.item_type === 'ASSEMBLY' &&
        !ancestors.has(node.child_revision.id) &&
        (childrenByRevision[node.child_revision.id] === undefined || children.length > 0);
      const isExpanded = expanded.has(key);
      rows.push({ node, depth, path, key, expanded: isExpanded, canExpand });
      if (isExpanded && canExpand)
        visit(children, depth + 1, key, path, new Set([...ancestors, node.child_revision.id]));
    });
  };
  visit(occurrences, 0, '', '', new Set([revisionId]));
  const toggle = async (entry: StructureRow) => {
    if (entry.expanded) {
      setExpanded((current) => {
        const next = new Set(current);
        next.delete(entry.key);
        return next;
      });
      return;
    }
    const childRevisionId = entry.node.child_revision.id;
    if (childrenByRevision[childRevisionId] === undefined) {
      setLoadingRevision(childRevisionId);
      setError('');
      try {
        const result = await api<Bom>(
          `/items/${encodeURIComponent(entry.node.child_item.id)}/revisions/${encodeURIComponent(childRevisionId)}/bom?depth=1`
        );
        setChildrenByRevision((current) => ({ ...current, [childRevisionId]: result.occurrences }));
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : 'Unable to load child assembly');
        return;
      } finally {
        setLoadingRevision('');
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
      size: 260,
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
                disabled={loadingRevision === entry.node.child_revision.id}
                onClick={() => void toggle(entry)}
              >
                {loadingRevision === entry.node.child_revision.id
                  ? '…'
                  : entry.expanded
                    ? '▾'
                    : '▸'}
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
      enableSorting: false,
      accessorFn: (row) => row.node.child_item.name,
    },
    {
      id: 'revision',
      header: 'Referenced revision',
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
      enableSorting: false,
      accessorFn: (row) => row.node.quantity,
    },
    { id: 'level', header: 'Level', enableSorting: false, accessorFn: (row) => row.depth + 1 },
    { id: 'path', header: 'Occurrence path', enableSorting: false, accessorFn: (row) => row.path },
    {
      id: 'suppressed',
      header: 'Suppression',
      enableSorting: false,
      accessorFn: (row) => (row.node.is_suppressed ? 'Suppressed' : 'Not suppressed'),
    },
    {
      id: 'visibility',
      header: 'Visibility',
      enableSorting: false,
      accessorFn: (row) => (row.node.is_visible === false ? 'Hidden' : 'Visible'),
    },
  ];
  return (
    <>
      <p className="section-description">
        Expand assemblies to load one level at a time. Search covers loaded occurrences.
      </p>
      <label className="preview-picker">
        Find in loaded structure
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Occurrence, item, or revision"
        />
      </label>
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
        emptyMessage={
          search
            ? 'No loaded occurrences match.'
            : 'No assembly occurrences are recorded for this revision.'
        }
      />
    </>
  );
}
function AssemblyStructure({
  path,
  revisionId,
  historical,
}: {
  path: string;
  revisionId: string;
  historical: boolean;
}) {
  const state = useResource<Bom>(path);
  return (
    <>
      <ResourceState state={state} />
      {!state.loading && !state.error && state.data && (
        <StructureTable
          occurrences={state.data.occurrences}
          revisionId={revisionId}
          historical={historical}
        />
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
  const path = `/items/${encodeURIComponent(item.id)}/revisions/${encodeURIComponent(revisionId)}/bom?depth=1${snapshotId ? `&snapshot_id=${encodeURIComponent(snapshotId)}` : ''}`;
  return (
    <section>
      <Title
        name="Structure"
        description="The assembly hierarchy and the exact revisions referenced by each occurrence."
      />
      {snapshotId && (
        <p className="section-description">
          Historical structure shows this assembly version&apos;s direct occurrences. Child
          assemblies are not expanded because their content versions were not pinned.
        </p>
      )}
      {item.item_type === 'ASSEMBLY' ? (
        <AssemblyStructure path={path} revisionId={revisionId} historical={!!snapshotId} />
      ) : (
        <p className="empty-panel">
          Structure is available for assembly revisions. Use Relationships to see where this
          revision is used.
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
function References({ path }: { path: string }) {
  const state = useResource<Relationship[]>(path);
  return (
    <>
      <ResourceState state={state} />
      {!state.loading && !state.error && state.data && (
        <div className="relationship-sections">
          <section>
            <h3>References</h3>
            <RelationshipTable
              rows={state.data.filter((row) => row.direction === 'reference')}
              direction="reference"
            />
          </section>
          <section>
            <h3>Referenced by</h3>
            <RelationshipTable
              rows={state.data.filter((row) => row.direction === 'referenced_by')}
              direction="referenced_by"
            />
          </section>
        </div>
      )}
    </>
  );
}
function WhereUsedSection({ path }: { path: string }) {
  const [scope, setScope] = useState('current');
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
      <h3>Where used</h3>
      <p className="section-description">Parent assemblies that reference this exact revision.</p>
      <label>
        Assembly revisions{' '}
        <select value={scope} onChange={(event) => setScope(event.target.value)}>
          <option value="current">Current</option>
          <option value="released">Released</option>
        </select>
      </label>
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
  const root = `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}`;
  return (
    <section>
      <Title
        name="Relationships"
        description="References and where-used relationships for this revision."
      />
      <References path={`${root}/relationships`} />
      <WhereUsedSection path={`${root}/where-used`} />
    </section>
  );
}
