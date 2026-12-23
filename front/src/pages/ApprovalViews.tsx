import { useEffect } from 'react';
import { Bookmark } from 'lucide-react';
import { Link } from 'react-router-dom';
import { ResourceState, useResource } from '../components/ResourceState';
import type { ApprovalView } from '../workflow-api';
import type { SavedView } from './useModelViews';
import './ApprovalViews.css';

/** The server takes no more than this. */
const MAX_VIEWS = 10;

/** Chooses the saved 3D views that reviewers get with an approval request. */
export function ApprovalViewPicker({
  revisionPath,
  revisionId,
  snapshotId,
  chosen,
  onChange,
}: {
  revisionPath: string;
  revisionId: string;
  /** The content version that will be submitted. Views of other versions show something else. */
  snapshotId: string;
  chosen: string[];
  onChange: (ids: string[]) => void;
}) {
  const list = useResource<{ views: SavedView[] }>(
    `/revisions/${encodeURIComponent(revisionId)}/model-views`
  );
  const own = list.data?.views.filter((view) => view.scope !== 'REVIEW') ?? [];
  const views = own.filter((view) => view.snapshot_id === snapshotId);
  const older = own.length - views.length;
  // A view that was deleted or moved to another version cannot be unticked any more.
  const gone = !!list.data && chosen.some((id) => !views.some((view) => view.id === id));
  useEffect(() => {
    if (gone) onChange(chosen.filter((id) => views.some((view) => view.id === id)));
  });
  const reveals = views.some((view) => view.scope === 'PERSONAL' && chosen.includes(view.id));
  return (
    <fieldset className="approval-views">
      <legend>3D views for the reviewers (optional)</legend>
      {!list.data && <ResourceState state={list} />}
      {list.data && !views.length && (
        <p>
          No views are saved for this version.{' '}
          <Link to={`${revisionPath}?section=preview`}>Open the 3D preview</Link> to save one.
        </p>
      )}
      {views.length > 0 && (
        <div className="approval-view-choices">
          {views.map((view) => {
            const checked = chosen.includes(view.id);
            return (
              <label key={view.id} title={view.description ?? undefined}>
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={!checked && chosen.length >= MAX_VIEWS}
                  onChange={() =>
                    onChange(checked ? chosen.filter((id) => id !== view.id) : [...chosen, view.id])
                  }
                />
                <span>{view.name}</span>
                <small>{view.scope === 'PERSONAL' ? 'Only for you' : view.owner_name}</small>
              </label>
            );
          })}
        </div>
      )}
      {chosen.length > 0 && (
        <p>
          The request keeps these views as they are now.
          {reveals &&
            ' Your personal view will be visible in it to everyone who can open this revision.'}
        </p>
      )}
      {chosen.length >= MAX_VIEWS && <p role="status">A request can have {MAX_VIEWS} views.</p>}
      {older > 0 && (
        <p>
          {older === 1 ? '1 view was' : `${older} views were`} made on an older version. To use one,
          open it in the 3D preview, choose Try on the current version, and save it again.
        </p>
      )}
    </fieldset>
  );
}

/** Links to the views that came with an approval request. */
export function ApprovalViewLinks({
  revisionPath,
  snapshotId,
  views,
}: {
  revisionPath: string;
  snapshotId: string;
  views?: ApprovalView[];
}) {
  if (!views?.length) return null;
  return (
    <ul className="approval-view-links" aria-label="3D views in this request">
      {views.map((view) => (
        <li key={view.id}>
          <Link
            title={view.description ?? undefined}
            to={`${revisionPath}?${new URLSearchParams({ section: 'preview', version: snapshotId, view: view.id })}`}
          >
            <Bookmark size={14} aria-hidden />
            {view.name}
          </Link>
        </li>
      ))}
    </ul>
  );
}
