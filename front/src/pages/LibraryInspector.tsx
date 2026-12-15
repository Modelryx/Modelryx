import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight, Box, Boxes, X } from 'lucide-react';
import type { Revision, SearchRow } from '../api';
import { ResourceState, useResource } from '../components/ResourceState';
import { RevisionThumbnail } from './RevisionThumbnail';
import { References, RecentHistory } from './RevisionReferences';
import { PanelResize, usePanelWidth } from '../components/PanelResize';

export function itemTarget(row: SearchRow) {
  const item = '/items/' + encodeURIComponent(row.item_id);
  return row.revision_id ? item + '/revisions/' + encodeURIComponent(row.revision_id) : item;
}

export function LibraryInspector({ row, close }: { row: SearchRow; close: () => void }) {
  const width = usePanelWidth('front-library-inspector-width', 336, 320, 420);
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
    <>
      <PanelResize panel={width} side="right" label="Resize item inspector" />
      <aside
        ref={panel}
        style={{ flexBasis: width.width }}
        className="inspector"
        aria-label="Item inspector"
      >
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
              {['Details', ...(isAssembly ? ['BOM'] : []), 'Where used', 'History'].map((tab) => (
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
        ) : view === 'History' ? (
          <RecentHistory path={path} />
        ) : (
          <References key={view} path={path} parents={view === 'Where used'} />
        )}
        <Link className="button button--primary button-link" to={path}>
          Open {row.revision_id ? 'revision' : 'item'}
          <ArrowUpRight size={16} />
        </Link>
      </aside>
    </>
  );
}
