import { Link } from 'react-router-dom';
import { ResourceState, useResource } from '../components/ResourceState';
import type { Bom, WhereUsed } from './RevisionViews';

import { revisionViewPath } from './RevisionNavigation';

export function References({
  path,
  parents,
  versionId,
}: {
  path: string;
  parents: boolean;
  versionId?: string;
}) {
  const whereUsed = useResource<WhereUsed>(parents ? path + '/where-used?scope=current' : null);
  const bom = useResource<Bom>(parents ? null : path + '/bom?depth=1');
  const rows = parents
    ? whereUsed.data?.items.map(
        ({ parent_item: item, parent_revision: rev, total_quantity: qty, occurrence_id: id }) => ({
          item,
          rev,
          qty,
          id,
        })
      )
    : bom.data?.occurrences.map(({ child_item: item, child_revision: rev, quantity: qty, id }) => ({
        item,
        rev,
        qty,
        id,
      }));
  return (
    <>
      {parents ? <ResourceState state={whereUsed} /> : <ResourceState state={bom} />}
      {whereUsed.data?.warnings?.map((warning) => (
        <p className="warning" key={warning}>
          {warning}
        </p>
      ))}
      {rows?.length === 0 && (
        <p className="muted">
          {parents ? 'No current assemblies reference this revision.' : 'No direct components.'}
        </p>
      )}
      <ul className="reference-list">
        {rows?.map(({ item, rev, qty, id }) => (
          <li key={id}>
            <Link
              to={
                '/items/' + encodeURIComponent(item.id) + '/revisions/' + encodeURIComponent(rev.id)
              }
            >
              {item.item_number} · Rev {rev.revision_code}
            </Link>
            <span>× {qty}</span>
            <small>{item.name}</small>
          </li>
        ))}
      </ul>
      <Link to={revisionViewPath(path, parents ? 'relationships' : 'structure', versionId)}>
        View full {parents ? 'relationships' : 'structure'} →
      </Link>
    </>
  );
}

type Event = { id: string; action: string; changed_by: string; occurred_at: string };
export function RecentHistory({ path, versionId }: { path: string; versionId?: string }) {
  const history = useResource<Event[]>(path + '/history');
  const events = [...(history.data ?? [])].sort(
    (a, b) => Date.parse(b.occurred_at) - Date.parse(a.occurred_at)
  );
  return (
    <>
      <ResourceState state={history} />
      {history.data && !events.length && <p className="muted">No recorded changes.</p>}
      <ul className="reference-list">
        {events.slice(0, 5).map((entry) => (
          <li key={entry.id}>
            <strong>{entry.action.replaceAll('.', ' ')}</strong>
            <small>
              {entry.changed_by} · {new Date(entry.occurred_at).toLocaleString()}
            </small>
          </li>
        ))}
      </ul>
      <Link to={revisionViewPath(path, 'history', versionId)}>View full history →</Link>
    </>
  );
}
