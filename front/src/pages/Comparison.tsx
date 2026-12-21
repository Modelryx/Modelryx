import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useAssistantPage } from '../assistant/AssistantProvider';
import { readUpAxis } from '../viewer/upAxisPreference';
import { ResourceState, useResource } from '../components/ResourceState';
import {
  api,
  authorizedFetch,
  serverApiUrl,
  type ComparisonChange,
  type ComparisonDomain,
  type ComparisonExplanation,
  type Item,
  type RevisionComparison,
} from '../workflow-api';
import './Comparison.css';

type Revision = { id: string; revision_code: string; state: string; created_at: string };
type ItemRevisions = { item: Item; revisions: Revision[] };
type WhereUsedPathSegment = { occurrence_id: string; occurrence_key: string; quantity: number };
type ImpactCandidate = {
  occurrence_id: string;
  occurrence_key: string;
  parent_item: Item;
  parent_revision: Revision;
  direct: boolean;
  depth: number;
  total_quantity: number;
  path: WhereUsedPathSegment[];
};
type WhereUsed = { revision_id: string; items: ImpactCandidate[]; warnings: string[] };
type ImpactLookup = { title: string; results?: WhereUsed; error?: string };
type ComparisonMode = 'from' | 'to' | 'overlay';

const requestedDomains = [
  'METADATA',
  'PHYSICAL_PROPERTIES',
  'FILES',
  'ATTACHMENTS',
  'VALIDATION',
  'GEOMETRY',
  'FEATURES',
  'BOM',
  'DRAWING',
];
const domainLabels: Record<string, string> = {
  METADATA: 'Metadata',
  PHYSICAL_PROPERTIES: 'Physical properties',
  FILES: 'CAD files',
  ATTACHMENTS: 'Attachments',
  VALIDATION: 'Validation',
  GEOMETRY: 'Geometry',
  FEATURES: 'Features',
  BOM: 'BOM structure',
  DRAWING: 'Drawings',
};
const availableDomain = (status: string) => status === 'COMPLETED' || status === 'UNCHANGED';
const userFileKinds = new Set(['NATIVE', 'STEP', 'DRAWING', 'PDF']);
const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const displayValue = (value: unknown): string => {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.map(displayValue).join(', ') || '—';
  if (isRecord(value))
    return Object.entries(value)
      .map(([key, entry]) => `${key}: ${displayValue(entry)}`)
      .join('; ');
  return String(value);
};
const friendlyPath = (path: string) =>
  path
    .replace(/^(metadata|physical_properties|features|geometry)\./i, '')
    .split('.')
    .map((part) => part.replaceAll('_', ' '))
    .join(' › ');
type VisibleChange = ComparisonChange & { display_path: string };

function objectDifferences(change: ComparisonChange): VisibleChange[] {
  if (
    !isRecord(change.old_value) &&
    !isRecord(change.new_value) &&
    !Array.isArray(change.old_value) &&
    !Array.isArray(change.new_value)
  )
    return [{ ...change, display_path: friendlyPath(change.property_path) }];
  const rows: VisibleChange[] = [];
  const walk = (before: unknown, after: unknown, suffix: string) => {
    if (isRecord(before) || isRecord(after)) {
      const left = isRecord(before) ? before : {};
      const right = isRecord(after) ? after : {};
      for (const key of [...new Set([...Object.keys(left), ...Object.keys(right)])].sort())
        walk(left[key], right[key], suffix ? `${suffix}.${key}` : key);
      return;
    }
    if (Array.isArray(before) || Array.isArray(after)) {
      const left = Array.isArray(before) ? before : [];
      const right = Array.isArray(after) ? after : [];
      for (let index = 0; index < Math.max(left.length, right.length); index += 1)
        walk(left[index], right[index], `${suffix}[${index + 1}]`);
      return;
    }
    if (JSON.stringify(before) === JSON.stringify(after)) return;
    rows.push({
      ...change,
      id: `${change.id}:${suffix}`,
      change_type: before === undefined ? 'ADDED' : after === undefined ? 'REMOVED' : 'MODIFIED',
      old_value: before,
      new_value: after,
      display_path: friendlyPath(`${change.property_path}.${suffix}`),
    });
  };
  walk(change.old_value, change.new_value, '');
  return rows.length ? rows : [{ ...change, display_path: friendlyPath(change.property_path) }];
}

function visibleChanges(domain: ComparisonDomain): VisibleChange[] {
  if (domain.domain === 'FILES')
    return domain.changes
      .filter((change) => userFileKinds.has(String(change.metadata.kind ?? '').toUpperCase()))
      .map((change) => ({ ...change, display_path: friendlyPath(change.property_path) }));
  if (domain.domain === 'BOM')
    return domain.changes.map((change) => ({
      ...change,
      display_path: friendlyPath(change.property_path),
    }));
  return domain.changes.flatMap(objectDifferences);
}

export function bomOccurrenceIds(changes: ComparisonChange[]): string[] {
  const keys = [
    'from_occurrence_key',
    'to_occurrence_key',
    'from_native_occurrence_key',
    'to_native_occurrence_key',
    'occurrence_key',
  ];
  return [
    ...new Set(
      changes
        .flatMap((change) => keys.map((key) => change.metadata[key]))
        .filter((value): value is string => typeof value === 'string' && value.length > 0)
    ),
  ];
}

export function ComparisonPage({ embedded = false }: { embedded?: boolean } = {}) {
  const { itemId = '', revisionId = '' } = useParams();
  const [params] = useSearchParams();
  const savedId = params.get('comparison');
  if (!embedded && savedId) {
    return (
      <section className="page comparison-page">
        <Link to={`/items/${encodeURIComponent(itemId)}/compare`}>Compare current revisions</Link>
        <h1>Saved revision comparison</h1>
        <SavedRevisionComparison key={savedId} id={savedId} itemId={itemId} />
      </section>
    );
  }
  return (
    <ComparisonWorkspace key={`${itemId}:${embedded ? revisionId : ''}`} embedded={embedded} />
  );
}

export function SavedRevisionComparison({ id, itemId }: { id: string; itemId?: string }) {
  const resource = useResource<RevisionComparison>(
    `/revision-comparisons/${encodeURIComponent(id)}`
  );
  const comparison =
    resource.data && (!itemId || resource.data.item_id === itemId) ? resource.data : undefined;
  // Ask Modelryx answers about the newer revision of a saved comparison.
  useAssistantPage(
    comparison
      ? {
          label: `Saved comparison · Revision ${comparison.from_revision_code ?? '?'} to ${comparison.to_revision_code ?? '?'}`,
          context: {
            workspace: { page: 'comparison' },
            item: { item_id: comparison.to_item_id, revision_id: comparison.to_revision_id },
          },
          starters: [
            'Why was this revision changed?',
            'What changed from the previous revision?',
            'Summarize this item',
            'Which current assemblies use this revision?',
          ],
        }
      : null
  );
  if (!resource.data) return <ResourceState state={resource} />;
  if (itemId && resource.data.item_id !== itemId) {
    return <p role="alert">This comparison is unavailable for this item.</p>;
  }
  return (
    <div>
      {itemId && <ComparisonAssistant key={resource.data.id} comparison={resource.data} saved />}
      {resource.data.domains.map((domain) => (
        <details key={domain.id} className="change-order-entry">
          <summary>
            {domainLabels[domain.domain] ?? domain.domain} · {visibleChanges(domain).length} changes
          </summary>
          <DomainPanel domain={domain} />
        </details>
      ))}
    </div>
  );
}

export function SavedComparisonPreview({ id }: { id: string }) {
  const resource = useResource<RevisionComparison>(
    `/revision-comparisons/${encodeURIComponent(id)}`
  );
  if (!resource.data || resource.loading || resource.error) {
    return <ResourceState state={resource} />;
  }
  const changes = resource.data.domains
    .filter((domain) => availableDomain(domain.status))
    .flatMap(visibleChanges);
  const visible = changes.slice(0, 5);
  const unavailable = resource.data.domains
    .filter((domain) => !availableDomain(domain.status))
    .map(({ domain }) => domainLabels[domain] ?? domain);
  return (
    <div className="change-comparison-preview">
      <p>
        {changes.length
          ? `Showing ${visible.length} of ${changes.length} user-visible changes.`
          : 'No user-visible changes in the available comparison categories.'}
      </p>
      {unavailable.length > 0 && (
        <p>Unavailable comparison categories · {unavailable.join(', ')}</p>
      )}
      {visible.length > 0 && <DifferenceTable changes={visible} />}
    </div>
  );
}

function SourceItemPicker({ onSelect }: { onSelect: (itemId: string) => void }) {
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<Item[]>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const search = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const term = query.trim();
    if (!term || loading) return;
    const pattern = term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    setLoading(true);
    setError('');
    setMatches(undefined);
    try {
      const results = await Promise.all(
        ['item_number_regex', 'name_regex'].map((field) =>
          api<{ items: Item[] }>(
            `/items?${new URLSearchParams({
              limit: '25',
              include_incomplete: 'true',
              [field]: pattern,
            })}`
          )
        )
      );
      setMatches([
        ...new Map(results.flatMap(({ items }) => items.map((row) => [row.id, row]))).values(),
      ]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to search for items');
    } finally {
      setLoading(false);
    }
  };

  return (
    <details className="comparison-item-picker">
      <summary>Choose another item</summary>
      <form onSubmit={(event) => void search(event)} role="search" aria-label="Find a source item">
        <label>
          Item number or name
          <input
            type="search"
            value={query}
            maxLength={50}
            onChange={(event) => {
              setQuery(event.target.value);
              setMatches(undefined);
            }}
            readOnly={loading}
          />
        </label>
        <button type="submit" disabled={!query.trim() || loading}>
          {loading ? 'Searching…' : 'Search'}
        </button>
      </form>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {matches &&
        (matches.length ? (
          <ul aria-label="Matching items">
            {matches.map((row) => (
              <li key={row.id}>
                <button type="button" onClick={() => onSelect(row.id)}>
                  {row.item_number} — {row.name}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p role="status">No matching items</p>
        ))}
    </details>
  );
}

function previousSelection(revisions: Revision[], targetId: string): string {
  const targetIndex = revisions.findIndex((row) => row.id === targetId);
  return revisions[targetIndex + 1]?.id ?? revisions.find((row) => row.id !== targetId)?.id ?? '';
}

function ComparisonWorkspace({ embedded }: { embedded: boolean }) {
  const { itemId, revisionId: selectedRevisionId } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const comparisonRequest = useRef(0);
  const [item, setItem] = useState<Item>();
  const [revisions, setRevisions] = useState<Revision[]>([]);
  const [source, setSource] = useState<ItemRevisions>();
  const [sourceError, setSourceError] = useState('');
  const queryFromItem = searchParams.get('fromItem') ?? '';
  const queryFromItemId = queryFromItem === itemId ? '' : queryFromItem;
  const queryFrom = searchParams.get('from') ?? '';
  const queryTo = searchParams.get('to') ?? '';
  const [{ fromItemId, fromId, toId }, setSelectedRevisions] = useState(() => ({
    fromItemId: queryFromItemId,
    fromId: queryFrom,
    toId: queryTo || (embedded ? (selectedRevisionId ?? '') : ''),
  }));
  const setFromId = (value: string) =>
    setSelectedRevisions((current) => ({ ...current, fromId: value }));
  const setToId = (value: string) =>
    setSelectedRevisions((current) => ({ ...current, toId: value }));
  const [comparison, setComparison] = useState<RevisionComparison>();
  const [selectedSection, setSelectedSection] = useState('OVERVIEW');
  const [selectedBomChanges, setSelectedBomChanges] = useState<ComparisonChange[]>();
  const [impacts, setImpacts] = useState<ImpactLookup[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const lastQuery = useRef({ fromItemId: queryFromItemId, from: queryFrom, to: queryTo });
  const sourceItem = fromItemId ? (source?.item.id === fromItemId ? source.item : undefined) : item;
  const fromRevisions = fromItemId
    ? source?.item.id === fromItemId
      ? source.revisions
      : []
    : revisions;
  const readyToCompare =
    Boolean(fromId && toId && fromId !== toId) &&
    fromRevisions.some((row) => row.id === fromId) &&
    revisions.some((row) => row.id === toId);

  const clearComparison = useCallback(() => {
    comparisonRequest.current += 1;
    setComparison(undefined);
    setImpacts([]);
    setError('');
    setLoading(false);
  }, []);

  useEffect(
    () => () => {
      comparisonRequest.current += 1;
    },
    []
  );
  useEffect(() => {
    if (
      lastQuery.current.fromItemId === queryFromItemId &&
      lastQuery.current.from === queryFrom &&
      lastQuery.current.to === queryTo
    )
      return;
    lastQuery.current = { fromItemId: queryFromItemId, from: queryFrom, to: queryTo };
    if (queryFromItemId === fromItemId && queryFrom === fromId && queryTo === toId) return;
    clearComparison();
    const target = queryTo || (embedded ? selectedRevisionId : revisions[0]?.id) || '';
    setSelectedRevisions({
      fromItemId: queryFromItemId,
      fromId: queryFrom || (queryFromItemId ? '' : previousSelection(revisions, target)),
      toId: target,
    });
  }, [
    queryFromItemId,
    queryFrom,
    queryTo,
    fromItemId,
    fromId,
    toId,
    embedded,
    selectedRevisionId,
    revisions,
    clearComparison,
  ]);

  useEffect(() => {
    if (!itemId) return;
    let live = true;
    setLoading(true);
    Promise.all([api<Item>(`/items/${itemId}`), api<Revision[]>(`/items/${itemId}/revisions`)])
      .then(([loadedItem, loadedRevisions]) => {
        if (!live) return;
        setItem(loadedItem);
        setRevisions(loadedRevisions);
        setSelectedRevisions((current) => {
          const targetId = current.toId || loadedRevisions[0]?.id || '';
          return {
            ...current,
            toId: targetId,
            fromId:
              current.fromId ||
              (current.fromItemId ? '' : previousSelection(loadedRevisions, targetId)),
          };
        });
      })
      .catch((reason) => {
        if (live) setError(reason instanceof Error ? reason.message : 'Unable to load revisions');
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [itemId]);

  useEffect(() => {
    setSourceError('');
    if (!fromItemId) return;
    let live = true;
    Promise.all([
      api<Item>(`/items/${encodeURIComponent(fromItemId)}`),
      api<Revision[]>(`/items/${encodeURIComponent(fromItemId)}/revisions`),
    ])
      .then(([loadedItem, loadedRevisions]) => {
        if (live) setSource({ item: loadedItem, revisions: loadedRevisions });
      })
      .catch((reason) => {
        if (live)
          setSourceError(
            reason instanceof Error ? reason.message : 'Unable to load the source item'
          );
      });
    return () => {
      live = false;
    };
  }, [fromItemId]);

  const chooseSourceItem = (chosenId: string) => {
    const newId = chosenId === itemId ? '' : chosenId;
    if (newId === fromItemId) return;
    clearComparison();
    setSelectedRevisions({
      fromItemId: newId,
      fromId: newId ? '' : previousSelection(revisions, toId),
      toId,
    });
  };

  const runComparison = useCallback(async () => {
    if (!itemId || !readyToCompare) return;
    const requestId = ++comparisonRequest.current;
    setLoading(true);
    setError('');
    setSelectedBomChanges(undefined);
    setSelectedSection('OVERVIEW');
    setImpacts([]);
    try {
      const result = await api<RevisionComparison>(
        `/items/${itemId}/revision-comparisons`,
        'POST',
        {
          ...(fromItemId ? { from_item_id: fromItemId } : {}),
          from_revision_id: fromId,
          to_revision_id: toId,
          domains: requestedDomains,
        }
      );
      if (requestId !== comparisonRequest.current) return;
      setComparison(result);
      const params = new URLSearchParams({ from: fromId, to: toId });
      if (fromItemId) params.set('fromItem', fromItemId);
      if (embedded) params.set('section', 'compare');
      navigate(
        embedded && selectedRevisionId
          ? `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(selectedRevisionId)}?${params}`
          : `/items/${encodeURIComponent(itemId)}/compare?${params}`,
        { replace: true }
      );
      const lookups = [
        {
          title: 'Released assemblies using the source revision',
          path: `/items/${fromItemId || itemId}/revisions/${fromId}/where-used?scope=released`,
        },
        {
          title: 'Current assemblies using the target revision',
          path: `/items/${itemId}/revisions/${toId}/where-used?scope=current`,
        },
      ];
      void Promise.all(
        lookups.map(async ({ title, path }) => {
          try {
            return { title, results: await api<WhereUsed>(path) };
          } catch (reason) {
            return {
              title,
              error: reason instanceof Error ? reason.message : 'Where-used is unavailable',
            };
          }
        })
      ).then((responses) => {
        if (requestId === comparisonRequest.current) setImpacts(responses);
      });
    } catch (reason) {
      if (requestId === comparisonRequest.current)
        setError(reason instanceof Error ? reason.message : 'Unable to compare revisions');
    } finally {
      if (requestId === comparisonRequest.current) setLoading(false);
    }
  }, [itemId, fromItemId, fromId, toId, readyToCompare, navigate, embedded, selectedRevisionId]);
  useEffect(() => {
    if (readyToCompare && !comparison) void runComparison();
  }, [readyToCompare, comparison, runComparison]);
  const changed = comparison?.domains.flatMap(visibleChanges) ?? [];
  const selectedDomain = comparison?.domains.find((domain) => domain.domain === selectedSection);
  const majorCount = changed.filter((row) =>
    ['MAJOR', 'CRITICAL'].includes(row.significance)
  ).length;

  if (loading && !item)
    return (
      <section className="page">
        <p>Loading comparison…</p>
      </section>
    );
  return (
    <section className={`page comparison-page${embedded ? ' comparison-page--embedded' : ''}`}>
      {!embedded && (
        <div className="comparison-breadcrumb">
          <Link to={`/items/${itemId}`}>{item?.item_number ?? 'Item'}</Link>
          <span>/</span>
          <span>Compare revisions</span>
        </div>
      )}
      <header className="comparison-heading">
        <div>
          <p className="eyebrow">Revision comparison</p>
          {embedded ? <h2>Compare revisions</h2> : <h1>{item?.name ?? 'Comparison'}</h1>}
          <p className="page-subtitle">Review only the engineering information that changed</p>
        </div>
        {comparison && (
          <span className={`comparison-status status-${comparison.status.toLowerCase()}`}>
            {comparison.status}
          </span>
        )}
      </header>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <section className="comparison-selector" aria-label="Revision direction">
        <div className="comparison-selection">
          <label>
            From revision
            <select
              value={fromRevisions.some((row) => row.id === fromId) ? fromId : ''}
              disabled={!fromRevisions.length}
              onChange={(event) => {
                clearComparison();
                setFromId(event.target.value);
              }}
            >
              <option value="">Choose a revision</option>
              {fromRevisions.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.revision_code} — {row.state}
                </option>
              ))}
            </select>
          </label>
          {sourceItem && (
            <span>
              {sourceItem.item_number} — {sourceItem.name}
            </span>
          )}
          {sourceError && (
            <p className="error" role="alert">
              {sourceError}
            </p>
          )}
          {fromItemId && !sourceItem && !sourceError && (
            <span role="status">Loading source item…</span>
          )}
          {fromItemId && sourceItem && !fromRevisions.length && (
            <span role="status">This item has no available revisions.</span>
          )}
          <SourceItemPicker key={fromItemId} onSelect={chooseSourceItem} />
          {fromItemId && itemId && (
            <button type="button" onClick={() => chooseSourceItem(itemId)}>
              Use the target item
            </button>
          )}
        </div>
        <span className="comparison-arrow" aria-hidden="true">
          →
        </span>
        <div className="comparison-selection">
          <label>
            To revision
            <select
              value={revisions.some((row) => row.id === toId) ? toId : ''}
              disabled={!revisions.length}
              onChange={(event) => {
                clearComparison();
                setToId(event.target.value);
              }}
            >
              <option value="">Choose a revision</option>
              {revisions.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.revision_code} — {row.state}
                </option>
              ))}
            </select>
          </label>
          {item && (
            <span>
              {item.item_number} — {item.name}
            </span>
          )}
        </div>
        <button
          type="button"
          className="primary-button"
          disabled={!readyToCompare || loading}
          onClick={() => void runComparison()}
        >
          {loading ? 'Comparing…' : 'Compare'}
        </button>
      </section>
      {comparison && (
        <div className="comparison-workspace">
          <nav className="comparison-tree" aria-label="Comparison categories">
            <TreeButton
              label="Overview"
              status={comparison.status}
              selected={selectedSection === 'OVERVIEW'}
              onClick={() => setSelectedSection('OVERVIEW')}
            />
            <TreeButton
              label="3D comparison"
              selected={selectedSection === 'THREE_D'}
              onClick={() => setSelectedSection('THREE_D')}
              deferred
            />
            <div className="comparison-tree-group">
              <span>Differences</span>
              {comparison.domains.map((domain) => (
                <TreeButton
                  key={domain.id}
                  label={domainLabels[domain.domain] ?? domain.domain.replaceAll('_', ' ')}
                  count={visibleChanges(domain).length}
                  status={domain.status}
                  selected={selectedSection === domain.domain}
                  onClick={() => setSelectedSection(domain.domain)}
                />
              ))}
            </div>
          </nav>
          <div className="comparison-content">
            <div hidden={selectedSection !== 'OVERVIEW'}>
              <ComparisonOverview
                key={comparison.id}
                comparison={comparison}
                changes={changed}
                majorCount={majorCount}
                impacts={impacts}
              />
            </div>
            {selectedSection === 'THREE_D' && (
              <ComparisonViewer
                fromId={fromId}
                toId={toId}
                fromSnapshotId={comparison.from_snapshot_id ?? undefined}
                toSnapshotId={comparison.to_snapshot_id ?? undefined}
                bomChanges={
                  selectedBomChanges ?? changed.filter((row) => row.categories.includes('BOM'))
                }
              />
            )}
            {selectedDomain && (
              <DomainPanel
                domain={selectedDomain}
                onSelectChange={
                  selectedDomain.domain === 'BOM'
                    ? (change) => {
                        setSelectedBomChanges([change]);
                        setSelectedSection('THREE_D');
                      }
                    : undefined
                }
              />
            )}
          </div>
        </div>
      )}
    </section>
  );
}

function TreeButton({
  label,
  count,
  status,
  selected,
  deferred,
  onClick,
}: {
  label: string;
  count?: number;
  status?: string;
  selected: boolean;
  deferred?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      className={`comparison-tree-node${selected ? ' selected' : ''}`}
      onClick={onClick}
      aria-current={selected ? 'page' : undefined}
    >
      <span>
        {label}
        {deferred && <small>Loads on demand</small>}
      </span>
      {count !== undefined ? (
        <strong>{count}</strong>
      ) : (
        status && <i className={`tree-status domain-${status.toLowerCase()}`} title={status} />
      )}
    </button>
  );
}

function ComparisonOverview({
  comparison,
  changes,
  majorCount,
  impacts,
}: {
  comparison: RevisionComparison;
  changes: VisibleChange[];
  majorCount: number;
  impacts: ImpactLookup[];
}) {
  return (
    <>
      <section className="comparison-summary" aria-label="Comparison summary">
        <article>
          <strong>{changes.length}</strong>
          <span>User-visible changes</span>
        </article>
        <article>
          <strong>{majorCount}</strong>
          <span>Major or critical</span>
        </article>
        <article>
          <strong>
            {
              comparison.domains.filter(
                (row) => visibleChanges(row).length === 0 && row.status === 'UNCHANGED'
              ).length
            }
          </strong>
          <span>Unchanged categories</span>
        </article>
        <article>
          <strong>
            {
              comparison.domains.filter((row) => ['UNSUPPORTED', 'FAILED'].includes(row.status))
                .length
            }
          </strong>
          <span>Unavailable categories</span>
        </article>
      </section>
      <ComparisonAssistant comparison={comparison} />
      <section className="comparison-review">
        <div className="comparison-review-heading">
          <div>
            <h2>Review changes</h2>
            <p>Select a category on the left for its detailed differences.</p>
          </div>
        </div>
        <ReviewChecklist changes={changes} />
        {impacts.length > 0 && (
          <div className="impact-hints">
            <h3>Potential downstream impact</h3>
            {impacts.map(({ title, results, error }) => (
              <section key={title}>
                <h4>{title}</h4>
                {error && <p role="status">{error}</p>}
                {results?.items.length === 0 && <p>No assemblies found.</p>}
                {results?.warnings.map((warning) => (
                  <p key={warning}>{warning}</p>
                ))}
                {Boolean(results?.items.length) && (
                  <ul>
                    {results?.items.map((impact) => (
                      <li
                        key={
                          impact.path.map((row) => row.occurrence_id).join('/') ||
                          impact.occurrence_id
                        }
                      >
                        <Link
                          to={`/items/${impact.parent_item.id}/revisions/${impact.parent_revision.id}`}
                        >
                          {impact.parent_item.item_number} revision{' '}
                          {impact.parent_revision.revision_code}
                        </Link>{' '}
                        — {impact.direct ? 'direct' : `indirect · ${impact.depth} levels`} ·
                        quantity {impact.total_quantity}
                        <small>
                          {impact.path.map((row) => row.occurrence_key).join(' › ') ||
                            impact.occurrence_key}
                        </small>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ))}
          </div>
        )}
      </section>
    </>
  );
}

function ComparisonAssistant({
  comparison,
  saved = false,
}: {
  comparison: RevisionComparison;
  saved?: boolean;
}) {
  const [level, setLevel] = useState<ComparisonExplanation['level']>('QUICK');
  const [domain, setDomain] = useState('');
  const [explanation, setExplanation] = useState<ComparisonExplanation>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const inFlight = useRef(false);

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      const result = await api<ComparisonExplanation>(
        `/revision-comparisons/${encodeURIComponent(comparison.id)}/explanations`,
        'POST',
        { level, comparison_only: true, ...(domain ? { domain } : {}) }
      );
      if (result.comparison_id !== comparison.id || (result.domain ?? '') !== domain) {
        throw new Error('The explanation did not match the requested comparison scope.');
      }
      setExplanation(result);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to explain comparison');
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const scopes = [
    {
      label: 'Before',
      itemId: comparison.from_item_id,
      revisionId: comparison.from_revision_id,
      code: comparison.from_revision_code,
      snapshot: comparison.from_snapshot_id,
    },
    {
      label: 'After',
      itemId: comparison.to_item_id,
      revisionId: comparison.to_revision_id,
      code: comparison.to_revision_code,
      snapshot: comparison.to_snapshot_id,
    },
  ];
  const cited = new Set(explanation?.verified_change_keys ?? explanation?.cited_change_keys);
  const evidence = explanation
    ? comparison.domains
        .filter(
          (entry) =>
            availableDomain(entry.status) &&
            (!explanation.domain || entry.domain === explanation.domain)
        )
        .flatMap((domain) =>
          domain.changes
            .filter((change) => cited.has(change.change_key))
            .map((change) => ({ domain: domain.domain, change }))
        )
    : [];

  return (
    <section className="comparison-explanation" aria-label="Ask about this comparison">
      <div>
        <h2>Ask Modelryx</h2>
        <p>Explain the changes recorded in this comparison.</p>
      </div>
      <ul className="comparison-assistant-sources" aria-label="Compared content">
        {scopes.map(({ label, itemId, revisionId, code, snapshot }) => {
          const path = `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}`;
          return (
            <li key={label}>
              <strong>
                {label}
                {code ? ` · Revision ${code}` : ''}
              </strong>
              {snapshot ? (
                <Link to={`${path}?${new URLSearchParams({ version: snapshot })}`}>
                  Open content snapshot
                </Link>
              ) : (
                <>
                  <Link to={path}>Open revision</Link>
                  <span>No content snapshot recorded</span>
                </>
              )}
            </li>
          );
        })}
      </ul>
      {!saved && (
        <Link
          to={`/items/${encodeURIComponent(comparison.item_id)}/compare?${new URLSearchParams({ comparison: comparison.id })}`}
        >
          Open saved comparison
        </Link>
      )}
      <form className="explanation-actions" onSubmit={ask}>
        <label>
          Category
          <select
            value={domain}
            onChange={(event) => setDomain(event.target.value)}
            disabled={busy}
          >
            <option value="">All saved categories</option>
            {comparison.domains.map((entry) => (
              <option key={entry.domain} value={entry.domain}>
                {domainLabels[entry.domain] ?? entry.domain}
                {!availableDomain(entry.status) && ' (unavailable)'}
              </option>
            ))}
          </select>
        </label>
        <label>
          Detail
          <select
            value={level}
            onChange={(event) => setLevel(event.target.value as ComparisonExplanation['level'])}
            disabled={busy}
          >
            <option value="QUICK">Quick summary</option>
            <option value="ENGINEERING">Engineering summary</option>
            <option value="DETAILED">Detailed summary</option>
          </select>
        </label>
        <button type="submit" className="primary-button" disabled={busy}>
          What changed?
        </button>
      </form>
      {busy && <p role="status">Reading the saved comparison…</p>}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {explanation && (
        <article className="comparison-assistant-result" aria-label="Comparison answer">
          <p role="status">
            <strong>
              {explanation.domain
                ? (domainLabels[explanation.domain] ?? explanation.domain)
                : 'All saved categories'}
            </strong>
            {' · '}
            {evidence.length
              ? `Showing ${evidence.length} recorded ${evidence.length === 1 ? 'change' : 'changes'}.`
              : explanation.domain_status && !availableDomain(explanation.domain_status)
                ? 'Comparison evidence is unavailable for this category.'
                : 'No recorded changes in the available comparison categories.'}
          </p>
          {evidence.map(({ domain, change }, index) => (
            <details key={change.id} open={index === 0}>
              <summary>
                {domainLabels[domain] ?? domain} · {friendlyPath(change.property_path)}
              </summary>
              <dl>
                <dt>Before</dt>
                <dd>
                  {displayValue(change.old_value)}
                  {change.old_value != null && change.unit ? ` ${change.unit}` : ''}
                </dd>
                <dt>After</dt>
                <dd>
                  {displayValue(change.new_value)}
                  {change.new_value != null && change.unit ? ` ${change.unit}` : ''}
                </dd>
              </dl>
            </details>
          ))}
          {explanation.mode === 'AI' ? (
            <details>
              <summary>AI interpretation</summary>
              <p>{explanation.summary}</p>
              <ul>
                {explanation.facts.map((fact, index) => (
                  <li key={index}>{fact.text}</li>
                ))}
              </ul>
              {explanation.advisory.map((line, index) => (
                <p key={index}>{line}</p>
              ))}
            </details>
          ) : (
            evidence.length > 0 && <p>{explanation.summary}</p>
          )}
          {explanation.warnings.map((warning) => (
            <p key={warning}>{warning}</p>
          ))}
        </article>
      )}
    </section>
  );
}

function DomainPanel({
  domain,
  onSelectChange,
}: {
  domain: ComparisonDomain;
  onSelectChange?: (change: ComparisonChange) => void;
}) {
  const changes = visibleChanges(domain);
  const internalFileCount = domain.domain === 'FILES' ? domain.changes.length - changes.length : 0;
  return (
    <section className="comparison-domain-panel">
      <header>
        <div>
          <p className="eyebrow">Difference category</p>
          <h2>{domainLabels[domain.domain] ?? domain.domain.replaceAll('_', ' ')}</h2>
        </div>
        <span className={`domain-status domain-${domain.status.toLowerCase()}`}>
          {domain.status}
        </span>
      </header>
      {domain.domain === 'FILES' && internalFileCount > 0 && (
        <p className="comparison-note">
          {internalFileCount} generated preview or internal data file{' '}
          {internalFileCount === 1 ? 'change is' : 'changes are'} hidden.
        </p>
      )}
      {domain.warnings.map((warning) => (
        <p className="domain-warning" key={warning}>
          {warning}
        </p>
      ))}
      {domain.error_detail && <p className="error">{domain.error_detail}</p>}
      {!changes.length ? (
        <div className="comparison-empty">
          <strong>No user-visible differences</strong>
          <p>
            {domain.status === 'UNSUPPORTED'
              ? 'This information is unavailable for one or both revisions.'
              : internalFileCount > 0
                ? 'No CAD source or drawing files changed; generated internal files are hidden.'
                : 'The compared values are the same.'}
          </p>
        </div>
      ) : domain.domain === 'FILES' ? (
        <FileChanges changes={changes} />
      ) : (
        <DifferenceTable changes={changes} onSelectChange={onSelectChange} />
      )}
    </section>
  );
}

function DifferenceTable({
  changes,
  onSelectChange,
}: {
  changes: VisibleChange[];
  onSelectChange?: (change: ComparisonChange) => void;
}) {
  return (
    <div className="comparison-table-wrap">
      <table>
        <thead>
          <tr>
            <th>Change</th>
            <th>Property</th>
            <th>Before</th>
            <th>After</th>
            <th>Impact</th>
          </tr>
        </thead>
        <tbody>
          {changes.map((change) => (
            <tr key={change.id} className={change.confidence < 0.8 ? 'uncertain' : ''}>
              <td>
                <span className={`change-badge change-${change.change_type.toLowerCase()}`}>
                  {change.change_type}
                </span>
              </td>
              <td>
                {onSelectChange ? (
                  <button
                    className="comparison-change-link"
                    onClick={() => onSelectChange(change)}
                    aria-label={`Show ${change.change_type.toLowerCase()} ${change.display_path} in 3D`}
                  >
                    {change.display_path}
                  </button>
                ) : (
                  change.display_path
                )}
              </td>
              <td>{displayValue(change.old_value)}</td>
              <td>
                {displayValue(change.new_value)}
                {change.unit ? ` ${change.unit}` : ''}
              </td>
              <td>
                {change.significance}
                {change.confidence < 1 ? (
                  <small>{Math.round(change.confidence * 100)}% confidence</small>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FileChanges({ changes }: { changes: VisibleChange[] }) {
  return (
    <div className="file-change-list">
      {changes.map((change) => {
        const oldValue = isRecord(change.old_value) ? change.old_value : {};
        const newValue = isRecord(change.new_value) ? change.new_value : {};
        const size = Number(newValue.byte_size ?? oldValue.byte_size ?? 0);
        return (
          <article key={change.id}>
            <span className={`change-badge change-${change.change_type.toLowerCase()}`}>
              {change.change_type}
            </span>
            <div>
              <strong>{String(change.metadata.filename ?? change.display_path)}</strong>
              <small>
                {String(change.metadata.kind ?? 'CAD file')} {size ? `· ${formatBytes(size)}` : ''}
              </small>
            </div>
          </article>
        );
      })}
    </div>
  );
}
const formatBytes = (bytes: number) =>
  bytes >= 1_000_000
    ? `${(bytes / 1_000_000).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1_000))} KB`;

function ReviewChecklist({ changes }: { changes: ComparisonChange[] }) {
  const items = useMemo(() => {
    const result = new Set<string>();
    if (changes.some((row) => row.categories.includes('MATERIAL')))
      result.add('Advisory: confirm material and supplier requirements.');
    if (changes.some((row) => row.categories.includes('DIMENSIONAL')))
      result.add('Advisory: verify mating interfaces and manufacturing capability.');
    if (changes.some((row) => row.categories.includes('BOM')))
      result.add('Advisory: review assembly substitutions, quantity, and placement.');
    if (changes.some((row) => row.categories.includes('DRAWING')))
      result.add('Advisory: review drawing notes, dimensions, and tolerances.');
    if (changes.some((row) => row.confidence < 0.8))
      result.add('Advisory: manually resolve low-confidence matches.');
    return [...result];
  }, [changes]);
  return (
    <div>
      <h3>Suggested checklist</h3>
      {items.length ? (
        <ul>
          {items.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : (
        <p className="muted">No rule-based review suggestions were triggered.</p>
      )}
    </div>
  );
}

export function ComparisonViewer({
  fromId,
  toId,
  bomChanges,
  fromSnapshotId,
  toSnapshotId,
}: {
  fromId: string;
  toId: string;
  bomChanges: ComparisonChange[];
  fromSnapshotId?: string;
  toSnapshotId?: string;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<import('../viewer').ModelryxViewer | undefined>(undefined);
  const [mode, setMode] = useState<ComparisonMode>('overlay');
  const [message, setMessage] = useState('Loading 3D comparison…');
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const controller = new AbortController();
    const load = async () => {
      try {
        const { ModelryxViewer } = await import('../viewer');
        // Only sets which way is up, so a failure here must not stop the comparison.
        const cadSystem = await authorizedFetch(serverApiUrl(`/revisions/${toId}`), {
          signal: controller.signal,
        })
          .then(async (response) =>
            response.ok
              ? ((await response.json()) as { cad_system?: string }).cad_system
              : undefined
          )
          .catch(() => undefined);
        if (controller.signal.aborted) return;
        const viewer = new ModelryxViewer(container, { upAxis: readUpAxis(cadSystem) });
        viewerRef.current = viewer;
        const fetchPreview = async (revisionId: string, snapshotId?: string) => {
          for (const suffix of snapshotId
            ? [`preview/model?snapshot_id=${encodeURIComponent(snapshotId)}`]
            : ['preview', 'preview/model']) {
            const response = await authorizedFetch(
              serverApiUrl(`/revisions/${revisionId}/${suffix}`),
              {
                signal: controller.signal,
              }
            );
            if (response.ok) {
              const blob = await response.blob();
              return suffix === 'preview'
                ? new File([blob], `revision-${revisionId}.pfg`, { type: blob.type })
                : blob;
            }
          }
          throw new Error('A 3D preview is unavailable for one or both selected versions');
        };
        const [from, to] = await Promise.all([
          fetchPreview(fromId, fromSnapshotId),
          fetchPreview(toId, toSnapshotId),
        ]);
        await viewer.loadComparison(from, to, { signal: controller.signal });
        setMessage('');
      } catch (reason) {
        if (!controller.signal.aborted)
          setMessage(reason instanceof Error ? reason.message : 'Unable to load 3D comparison');
      }
    };
    void load();
    return () => {
      controller.abort();
      viewerRef.current?.dispose();
      viewerRef.current = undefined;
    };
  }, [fromId, toId, fromSnapshotId, toSnapshotId]);
  const changeMode = (next: ComparisonMode) => {
    setMode(next);
    viewerRef.current?.setComparisonMode(next);
  };
  const affected = bomOccurrenceIds(bomChanges);
  return (
    <section className="comparison-viewer-panel">
      <div className="comparison-viewer-toolbar">
        <div>
          <p className="eyebrow">Loaded on demand</p>
          <h2>3D comparison</h2>
        </div>
        <div role="group" aria-label="3D comparison mode">
          {(['from', 'overlay', 'to'] as ComparisonMode[]).map((value) => (
            <button
              className={mode === value ? 'active' : ''}
              key={value}
              onClick={() => changeMode(value)}
            >
              {value === 'from' ? 'Before' : value === 'to' ? 'After' : 'Overlay'}
            </button>
          ))}
        </div>
        {affected.length > 0 && (
          <button onClick={() => viewerRef.current?.selectOccurrences(affected)}>
            Highlight changed BOM occurrences
          </button>
        )}
      </div>
      <div className="comparison-viewer">
        <div ref={containerRef} className="comparison-viewer-canvas" />
        {message && <div className="comparison-viewer-message">{message}</div>}
      </div>
      <p className="comparison-legend">
        <span className="removed-swatch" />
        Before {fromSnapshotId ? 'version' : 'revision'} <span className="added-swatch" />
        After {toSnapshotId ? 'version' : 'revision'}
      </p>
    </section>
  );
}
