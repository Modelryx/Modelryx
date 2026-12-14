import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight, Box, Boxes, X } from 'lucide-react';
import type { Revision, SearchRow } from '../api';
import { ResourceState, useResource } from '../components/ResourceState';
import { RevisionThumbnail } from './ItemWorkspace';
import type { Bom, WhereUsed } from './RevisionViews';

export function itemTarget(row: SearchRow) {
  const item = '/items/' + encodeURIComponent(row.item_id);
  return row.revision_id ? item + '/revisions/' + encodeURIComponent(row.revision_id) : item;
}

function References({ path, parents }: { path: string; parents: boolean }) {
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
      <Link to={path + '?section=' + (parents ? 'relationships' : 'structure')}>
        View full {parents ? 'relationships' : 'structure'} →
      </Link>
    </>
  );
}

export function LibraryInspector({ row, close }: { row: SearchRow; close: () => void }) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (window.matchMedia('(max-width: 1080px)').matches) {
      panel.current?.scrollIntoView({ block: 'start' });
    }
  }, [row.item_id, row.revision_id]);
  const [view, setView] = useState('Details');
  const path = itemTarget(row);
  const revision = useResource<Revision>(row.revision_id ? path : null);
  const isAssembly = row.item_type === 'ASSEMBLY';
  const facts = [
    ['Item status', row.item_status],
    ['Lifecycle', revision.data?.lifecycle_state],
    ['Checkout', revision.data?.checkout_status?.replaceAll('_', ' ')],
    ['Approval', revision.data?.approval_status],
    ['Processing', revision.data?.state?.replaceAll('_', ' ')],
    ['CAD system', row.cad_system],
    ['Material', row.material],
    ['Mass', row.mass_kg != null ? row.mass_kg + ' kg' : null],
    ['Dimensions', row.dimensions_mm?.length ? row.dimensions_mm.join(' × ') + ' mm' : null],
  ];
  return (
    <aside ref={panel} className="inspector" aria-label="Item inspector">
      <header>
        {isAssembly ? <Boxes size={18} /> : <Box size={18} />}
        <strong>{row.item_number}</strong>
        {row.revision_code && <span>Rev {row.revision_code}</span>}
        <button
          type="button"
          className="close-inspector"
          onClick={close}
          aria-label="Close inspector"
        >
          <X size={17} />
        </button>
      </header>
      <h2>{row.name}</h2>
      {row.revision_id && (
        <>
          <RevisionThumbnail
            revisionId={row.revision_id}
            revisionCode={row.revision_code ?? ''}
            itemNumber={row.item_number}
            previewPath={path + '?section=preview'}
          />
          <div role="group" aria-label="Inspection views" className="inspector-tabs">
            {['Details', ...(isAssembly ? ['BOM'] : []), 'Where used'].map((tab) => (
              <button key={tab} aria-pressed={view === tab} onClick={() => setView(tab)}>
                {tab}
              </button>
            ))}
          </div>
        </>
      )}
      {view === 'Details' ? (
        <>
          <ResourceState state={revision} />
          <dl>
            {facts.map(
              ([label, value]) =>
                value && (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>
                )
            )}
          </dl>
        </>
      ) : (
        <References key={view} path={path} parents={view === 'Where used'} />
      )}
      <Link className="button button--primary button-link" to={path}>
        Open {row.revision_id ? 'revision' : 'item'}
        <ArrowUpRight size={16} />
      </Link>
    </aside>
  );
}
