import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight, ChevronDown, ChevronUp, CircleAlert, Info, X } from 'lucide-react';
import type { ModelryxBomItem } from '../viewer';
import { revisionLink, type Occurrence } from './RevisionViews';
import { revisionViewPath } from './RevisionNavigation';
import { References, RecentHistory } from './RevisionReferences';

export type PreviewRecord = {
  node: Occurrence;
  previewId?: string;
  ambiguous: boolean;
  /** Linked by its name, because the CAD file has no ID for it. */
  byName?: boolean;
};
export type AssemblyLinks = { records: PreviewRecord[]; pending: boolean; unavailable: boolean };

export function engineeringDetails(node: Occurrence) {
  return {
    itemNumber: node.child_item.item_number,
    itemName: node.child_item.name,
    revisionCode: node.child_revision.revision_code,
    revisionPath: revisionLink(node.child_item.id, node.child_revision.id),
    referenceDesignator: node.reference_designator,
    occurrenceKey: node.occurrence_key,
    sourceReference: node.source_reference,
    quantity: node.quantity,
    isSuppressed: node.is_suppressed,
    isVisible: node.is_visible,
  };
}

export function linkIssue(record: PreviewRecord, nodes: Map<string, ModelryxBomItem>) {
  if (record.ambiguous) return 'Ambiguous link';
  if (!record.previewId) return 'Unmapped';
  const item = nodes.get(record.previewId);
  if (!item) return 'Missing preview node';
  if (item?.revision && item.revision !== record.node.child_revision.revision_code)
    return 'Model rev ' + item.revision + ' differs';
  return '';
}

// Roll up direct occurrences by referenced revision, keeping separate revisions distinct.
export function groupByRevision(records: PreviewRecord[]) {
  const groups = new Map<string, PreviewRecord[]>();
  for (const entry of records) {
    const id = entry.node.child_revision.id;
    const rows = groups.get(id);
    if (rows) rows.push(entry);
    else groups.set(id, [entry]);
  }
  return [...groups.values()];
}

export function ComponentPanel({
  selected,
  nodes,
  links,
  path,
  number,
  snapshotId,
  name,
  revision,
  close,
  clear,
  openProperties,
}: {
  selected: string[];
  nodes: Map<string, ModelryxBomItem>;
  links: Map<string, PreviewRecord>;
  path: string;
  number: string;
  snapshotId?: string;
  name: string;
  revision: string;
  close: () => void;
  clear: () => void;
  openProperties: (node: ModelryxBomItem, trigger: HTMLElement) => void;
}) {
  const [view, setView] = useState('Details');
  const node = nodes.get(selected[0]);
  const record = links.get(selected[0]);
  const component = record && engineeringDetails(record.node);
  const target = selected.length ? component?.revisionPath : path;
  const title = selected.length ? component?.itemName || node?.name || selected[0] : name;
  const issue = record && linkIssue(record, nodes);
  const facts = [
    ['Revision', component?.revisionCode || node?.revision || (!selected.length && revision)],
    ['Quantity', component?.quantity],
    ['Reference', component?.referenceDesignator],
    ['Material', node?.material],
    ['Finish', node?.finish],
    ['Type', node?.cadType || node?.nodeType],
    ['Suppression', component?.isSuppressed ? 'Suppressed' : null],
    ...Object.entries(node?.properties ?? {}).map(([key, value]) => [
      key,
      typeof value === 'object' ? JSON.stringify(value) : String(value ?? ''),
    ]),
  ];
  return (
    <aside className="component-panel" aria-label="Component details">
      <header className="pane-title">
        <Info /> {selected.length ? 'Component' : 'Model details'}
        <button aria-label="Close details" onClick={close}>
          <X />
        </button>
      </header>
      <div className="component-scroll">
        {selected.length > 1 ? (
          <>
            <strong>{selected.length} components selected</strong>
            <ul>
              {selected.map((id) => (
                <li key={id}>{links.get(id)?.node.child_item.name ?? nodes.get(id)?.name ?? id}</li>
              ))}
            </ul>
          </>
        ) : (
          <>
            <div className="component-number">
              {component?.itemNumber || (!selected.length ? number : 'Preview node')}
            </div>
            <h3>{title}</h3>
            {issue && <p className="mapping-notice">{issue}</p>}
            {target && (
              <div className="component-tabs" role="group" aria-label="Component views">
                {['Details', 'Where used', 'History'].map((tab) => (
                  <button key={tab} aria-pressed={view === tab} onClick={() => setView(tab)}>
                    {tab}
                  </button>
                ))}
              </div>
            )}
            {target && view !== 'Details' ? (
              <div key={target}>
                <p className="muted">Current revision data</p>
                {view === 'History' ? (
                  <RecentHistory
                    path={target}
                    versionId={selected.length ? undefined : snapshotId}
                  />
                ) : (
                  <References
                    path={target}
                    parents
                    versionId={selected.length ? undefined : snapshotId}
                  />
                )}
              </div>
            ) : (
              <>
                <dl>
                  {facts.map(
                    ([key, value], index) =>
                      value !== null &&
                      value !== false &&
                      value !== undefined &&
                      value !== '' && (
                        <div key={index}>
                          <dt>{key}</dt>
                          <dd>{value}</dd>
                        </div>
                      )
                  )}
                </dl>
                {record?.byName && (
                  <p className="muted">Linked to the BOM by its name; the model has no CAD ID.</p>
                )}
                {!selected.length && (
                  <p className="muted">
                    Select a component in the model or structure to inspect it.
                  </p>
                )}
                {node && (
                  <button
                    className="panel-action"
                    onClick={(event) => openProperties(node, event.currentTarget)}
                  >
                    All properties <ArrowUpRight />
                  </button>
                )}
                {target && (
                  <Link
                    className="panel-action"
                    to={
                      selected.length ? target : revisionViewPath(target, 'properties', snapshotId)
                    }
                  >
                    {selected.length ? 'Open revision' : 'Revision properties'} <ArrowUpRight />
                  </Link>
                )}
              </>
            )}
          </>
        )}
        {!!selected.length && (
          <button className="panel-action" onClick={clear}>
            Clear selection <X />
          </button>
        )}
      </div>
    </aside>
  );
}

export function PreviewDock({
  assembly,
  nodes,
  selected,
  select,
  path,
  snapshotId,
  revisionId,
  ready,
}: {
  assembly?: AssemblyLinks;
  nodes: Map<string, ModelryxBomItem>;
  selected: string[];
  select: (ids: string[]) => void;
  path: string;
  snapshotId?: string;
  revisionId: string;
  ready: boolean;
}) {
  const [tab, setTab] = useState('');
  const table = useRef<HTMLTableElement>(null);
  const groups = useMemo(() => groupByRevision(assembly?.records ?? []), [assembly?.records]);
  const issues = useMemo(
    () => assembly?.records.filter((record) => linkIssue(record, nodes)) ?? [],
    [assembly?.records, nodes]
  );
  const rows = !tab
    ? []
    : tab === 'BOM'
      ? groups
      : (tab === 'Validation' ? issues : (assembly?.records ?? [])).map((record) => [record]);
  const tabs = [...(assembly ? ['BOM', 'Occurrences', 'Validation'] : []), 'Where used', 'History'];
  const showTable = tab && tab !== 'Where used' && tab !== 'History';
  const incomplete = assembly?.unavailable || assembly?.pending || !ready;
  useEffect(() => {
    const row = table.current?.querySelector<HTMLElement>('tr[data-selected="true"]');
    if (row) row.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [selected, tab, assembly?.records, nodes]);
  return (
    <div className="preview-dock">
      <div className="dock-tabs" role="group" aria-label="Model data">
        {tabs.map((name) => (
          <button
            key={name}
            aria-expanded={tab === name}
            onClick={() => setTab(tab === name ? '' : name)}
          >
            {name}
            {name === 'Validation' && !incomplete && issues.length > 0 && (
              <span className="issue-count">
                <CircleAlert />
                {issues.length}
              </span>
            )}
          </button>
        ))}
        <Link
          to={
            snapshotId
              ? revisionViewPath(path, 'versions', snapshotId)
              : path + '?section=compare&to=' + encodeURIComponent(revisionId)
          }
        >
          {snapshotId ? 'Compare versions' : 'Compare revisions'} <ArrowUpRight />
        </Link>
        <button
          aria-label={tab ? 'Collapse model data' : 'Expand model data'}
          onClick={() => setTab(tab ? '' : tabs[0])}
        >
          {tab ? <ChevronDown /> : <ChevronUp />}
        </button>
      </div>
      {tab && (
        <div className="dock-body" role="region" aria-label={tab}>
          {showTable ? (
            <>
              <div className="dock-note">
                {assembly?.pending
                  ? 'Loading links…'
                  : assembly?.unavailable
                    ? 'Some engineering data is unavailable.'
                    : tab === 'BOM'
                      ? 'Direct components grouped by revision'
                      : tab === 'Occurrences'
                        ? 'Direct assembly occurrences'
                        : 'Preview link and revision checks'}
                <Link to={revisionViewPath(path, 'structure', snapshotId)}>
                  Full structure <ArrowUpRight />
                </Link>
              </div>
              {!rows.length && !incomplete && (
                <p className="muted">
                  {tab === 'Validation'
                    ? 'No link or revision issues found.'
                    : 'No direct components.'}
                </p>
              )}
              {rows.length > 0 && (
                <table ref={table}>
                  <thead>
                    <tr>
                      <th>Item number</th>
                      <th>Name</th>
                      <th>Rev</th>
                      <th>Qty</th>
                      <th>{tab === 'BOM' ? 'Occurrences' : 'Reference'}</th>
                      <th>Model link</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((group) => {
                      const { node } = group[0];
                      const ids = group.flatMap((rec) =>
                        rec.previewId && !rec.ambiguous && nodes.has(rec.previewId)
                          ? [rec.previewId]
                          : []
                      );
                      const issue = [
                        ...new Set(group.map((rec) => linkIssue(rec, nodes)).filter(Boolean)),
                      ].join(', ');
                      const active = ids.some((id) => selected.includes(id));
                      const canSelect = !!ids.length && !incomplete;
                      return (
                        <tr
                          key={node.id}
                          data-selected={active}
                          data-linked={canSelect}
                          onClick={(event) => {
                            if (canSelect && !(event.target as HTMLElement).closest('a,button'))
                              select(ids);
                          }}
                        >
                          <td>
                            <Link to={revisionLink(node.child_item.id, node.child_revision.id)}>
                              {node.child_item.item_number}
                            </Link>
                          </td>
                          <td>
                            <button
                              aria-pressed={active}
                              disabled={!canSelect}
                              onClick={() => select(ids)}
                            >
                              {node.child_item.name}
                            </button>
                          </td>
                          <td>{node.child_revision.revision_code}</td>
                          <td>{group.reduce((sum, { node }) => sum + node.quantity, 0)}</td>
                          <td>
                            {tab === 'BOM'
                              ? group.length
                              : node.reference_designator || node.occurrence_key}
                          </td>
                          <td>
                            {incomplete ? (
                              '—'
                            ) : issue ? (
                              <span className="issue-count">{issue}</span>
                            ) : (
                              'Linked'
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </>
          ) : (
            <>
              <div className="dock-note">Current revision data</div>
              {tab === 'Where used' ? (
                <References path={path} parents versionId={snapshotId} />
              ) : (
                <RecentHistory path={path} versionId={snapshotId} />
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
