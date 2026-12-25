import { useId, useState, type ReactNode } from 'react';
import { Bookmark, Link2, Pencil, Plus, Trash2, X } from 'lucide-react';
import { ActionDialog } from '../components/ActionDialog';
import { Button } from '../components/Button';
import { ResourceState } from '../components/ResourceState';
import { copyText, useRequest } from '../components/useRequest';
import { missingCadViewText, type PmiView } from './pmiText';
import type { CadViews } from './useCadViews';
import type { ModelViews, SavedView, ViewDetails } from './useModelViews';

type Dialog =
  | { kind: 'save' }
  | { kind: 'edit'; view: SavedView }
  | { kind: 'delete'; view: SavedView }
  | { kind: 'link'; view: SavedView; copied: boolean }
  | { kind: 'cad-link'; view: PmiView; link: string; copied: boolean };

const hiddenParts = (count: number) => `${count} ${plural(count, 'part', 'parts')} hidden`;
const plural = (count: number, one: string, many: string) => (count === 1 ? one : many);

function DetailsDialog({
  title,
  view,
  canShare,
  submit,
  onClose,
}: {
  title: string;
  view?: SavedView;
  canShare: boolean;
  submit: (details: ViewDetails) => Promise<unknown>;
  onClose: () => void;
}) {
  const [name, setName] = useState(view?.name ?? '');
  const [description, setDescription] = useState(view?.description ?? '');
  const [shared, setShared] = useState(view?.scope === 'SHARED');
  const { busy, error, run } = useRequest();
  return (
    <ActionDialog title={title} onClose={onClose}>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (await run(() => submit({ name: name.trim(), description, shared }))) onClose();
        }}
      >
        <label className="dialog-field">
          Name
          <input
            value={name}
            maxLength={100}
            required
            autoFocus
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label className="dialog-field">
          Description (optional)
          <textarea
            value={description}
            maxLength={2000}
            rows={3}
            onChange={(event) => setDescription(event.target.value)}
          />
        </label>
        <label className="dialog-check">
          <input
            type="checkbox"
            checked={shared}
            disabled={!canShare && !shared}
            onChange={(event) => setShared(event.target.checked)}
          />
          <span>
            Share with everyone who can open this revision
            {!canShare && !shared && <small> (needs the designer or reviewer role)</small>}
          </span>
        </label>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={busy || !name.trim()}>
            {busy ? 'Saving…' : 'Save'}
          </Button>
        </div>
      </form>
    </ActionDialog>
  );
}

function DeleteDialog({
  view,
  remove,
  onClose,
}: {
  view: SavedView;
  remove: () => Promise<unknown>;
  onClose: () => void;
}) {
  const { busy, error, run } = useRequest();
  return (
    <ActionDialog title="Delete view" onClose={onClose}>
      <p>
        Delete “{view.name}”?
        {view.scope === 'SHARED' && ' It is shared, and links to it will stop working.'}
      </p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="dialog-actions">
        <Button variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button
          variant="danger"
          disabled={busy}
          onClick={async () => {
            if (await run(remove)) onClose();
          }}
        >
          {busy ? 'Deleting…' : 'Delete'}
        </Button>
      </div>
    </ActionDialog>
  );
}

function LinkDialog({
  view,
  link,
  copied,
  canShare,
  share,
  onClose,
}: {
  view: Pick<SavedView, 'name' | 'scope'>;
  link: string;
  copied: boolean;
  canShare: boolean;
  share?: () => Promise<unknown>;
  onClose: () => void;
}) {
  const { busy, error, run } = useRequest();
  const isPrivate = view.scope === 'PERSONAL';
  return (
    <ActionDialog title={isPrivate ? 'Share this view?' : 'Link to this view'} onClose={onClose}>
      {isPrivate ? (
        <p>
          Only you can open “{view.name}”.{' '}
          {canShare
            ? 'Share it with everyone who can open this revision to send a link.'
            : 'Sharing needs the designer or reviewer role.'}
        </p>
      ) : (
        <>
          <p>{copied ? 'The link was copied.' : 'Copy this link:'}</p>
          <label className="dialog-field">
            Link
            <input readOnly value={link} onFocus={(event) => event.target.select()} />
          </label>
        </>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="dialog-actions">
        <Button variant="secondary" onClick={onClose}>
          {isPrivate ? 'Cancel' : 'Close'}
        </Button>
        {isPrivate && canShare && share && (
          <Button disabled={busy} onClick={() => void run(share)}>
            {busy ? 'Sharing…' : 'Share and copy link'}
          </Button>
        )}
      </div>
    </ActionDialog>
  );
}

function ViewRow({
  view,
  isOpen,
  select,
  ask,
  copy,
}: {
  view: SavedView;
  isOpen: boolean;
  select: () => void;
  ask: (dialog: Dialog) => void;
  copy: () => void;
}) {
  return (
    <li data-open={isOpen}>
      <button className="model-view-open" aria-current={isOpen || undefined} onClick={select}>
        <span>{view.name}</span>
        <small>
          {view.scope !== 'PERSONAL' && `${view.owner_name} · `}v{view.version_number} ·{' '}
          {new Date(view.updated_at).toLocaleDateString()}
        </small>
      </button>
      <button aria-label={`Copy link to ${view.name}`} title="Copy link" onClick={copy}>
        <Link2 />
      </button>
      {view.can_edit && (
        <button
          aria-label={`Edit ${view.name}`}
          title="Rename or share"
          onClick={() => ask({ kind: 'edit', view })}
        >
          <Pencil />
        </button>
      )}
      {view.can_delete && (
        <button
          aria-label={`Delete ${view.name}`}
          title="Delete"
          onClick={() => ask({ kind: 'delete', view })}
        >
          <Trash2 />
        </button>
      )}
    </li>
  );
}

/** Name of the open view, and what can be done with it. */
function OpenViewBar({ views }: { views: ModelViews }) {
  const { busy, error, run } = useRequest();
  const { open, changed, versions, missingCadView } = views;
  if (!open || !versions) return null;
  const { view, result } = open;
  const onItsVersion = view.snapshot_id === versions.shown;
  const notes: ReactNode[] = [];
  if (result.missingParts)
    notes.push(
      `${result.missingParts} ${plural(result.missingParts, 'part is', 'parts are')} not in this version.`
    );
  if (result.measurementsLeftOut)
    notes.push(
      `${result.measurementsLeftOut} ${plural(result.measurementsLeftOut, 'measurement is', 'measurements are')} not shown, because ${onItsVersion ? 'the preview was generated again' : 'this is another version'}.`
    );
  if (missingCadView !== undefined) notes.push(missingCadViewText(missingCadView));
  return (
    <div className="model-view-bar" role="group" aria-label="Open view">
      <div>
        <Bookmark />
        <strong title={view.name}>{view.name}</strong>
        <span>
          v{view.version_number}
          {!onItsVersion && ' shown on another version'}
          {changed && ' · changed'}
        </span>
        <button aria-label="Close view" title="Close view" onClick={views.close}>
          <X />
        </button>
      </div>
      {view.description && <p>{view.description}</p>}
      {notes.map((note, i) => (
        <p key={i} role="status">
          {note}
        </p>
      ))}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div>
        {changed && <button onClick={views.reset}>Reset</button>}
        {changed && view.can_edit && onItsVersion && (
          <button disabled={busy} onClick={() => void run(views.update)}>
            {busy ? 'Updating…' : 'Update view'}
          </button>
        )}
        {!onItsVersion ? (
          <button onClick={() => views.showOn(view.snapshot_id)}>
            Back to version {view.version_number}
          </button>
        ) : (
          versions.shown !== versions.current && (
            <button onClick={() => views.showOn(versions.current)}>
              Try on the current version
            </button>
          )
        )}
      </div>
    </div>
  );
}

/** The same for a view of the CAD file, which nobody can change here. */
function CadViewBar({ views }: { views: CadViews }) {
  const { open, changed, missing } = views;
  if (missing !== undefined)
    return (
      <div className="model-view-bar" role="alert">
        <p>The CAD file of this version has no view “{missing}”.</p>
        <div>
          <button onClick={views.close}>Close</button>
        </div>
      </div>
    );
  if (!open) return null;
  return (
    <div className="model-view-bar" role="group" aria-label="Open view of the CAD file">
      <div>
        <Bookmark />
        <strong title={open.name}>{open.name}</strong>
        <span>
          from the CAD file
          {open.hidden_parts && ` · ${hiddenParts(open.hidden_parts.length)}`}
          {changed && ' · changed'}
        </span>
        <button aria-label="Close view" title="Close view" onClick={views.close}>
          <X />
        </button>
      </div>
      {changed && (
        <div>
          <button onClick={views.reset}>Reset</button>
        </div>
      )}
    </div>
  );
}

export function ModelViewsPanel({ views, cadViews }: { views: ModelViews; cadViews: CadViews }) {
  const [dialog, setDialog] = useState<Dialog>();
  const heading = useId();
  const { list, listOpen, open, error } = views;
  const close = () => setDialog(undefined);
  const copy = async (view: SavedView) => {
    const linked = view.scope !== 'PERSONAL';
    setDialog({ kind: 'link', view, copied: linked && (await copyText(views.linkTo(view))) });
  };
  const copyCad = async (view: PmiView, link: string) =>
    setDialog({ kind: 'cad-link', view, link, copied: await copyText(link) });
  const all = list.data?.views ?? [];
  const groups = [
    ['Shared', all.filter((view) => view.scope === 'SHARED')],
    ['Only for you', all.filter((view) => view.scope === 'PERSONAL')],
    ['In approval requests', all.filter((view) => view.scope === 'REVIEW')],
  ] as const;
  return (
    <>
      <OpenViewBar views={views} />
      <CadViewBar views={cadViews} />
      {error && (
        <div className="model-view-bar" role="alert">
          <p>{error}</p>
          <div>
            <button onClick={views.dismissError}>Close</button>
          </div>
        </div>
      )}
      {listOpen && (
        <section className="model-view-list" aria-labelledby={heading}>
          <header>
            <h3 id={heading}>3D views</h3>
            <button aria-label="Close views" title="Close" onClick={() => views.setListOpen(false)}>
              <X />
            </button>
          </header>
          <button className="model-view-save" onClick={() => setDialog({ kind: 'save' })}>
            <Plus />
            Save this view
          </button>
          {cadViews.list.length > 0 && (
            <div>
              <h4>From the CAD file</h4>
              <ul>
                {cadViews.list.map((view) => (
                  <li key={view.name} data-open={cadViews.open?.name === view.name}>
                    <button
                      className="model-view-open"
                      aria-current={cadViews.open?.name === view.name || undefined}
                      onClick={() => cadViews.select(view)}
                    >
                      <span>{view.name}</span>
                      <small>
                        {view.annotations.length}{' '}
                        {plural(view.annotations.length, 'annotation', 'annotations')}
                        {view.section && ' · cut'}
                        {view.hidden_parts && ` · ${hiddenParts(view.hidden_parts.length)}`}
                      </small>
                    </button>
                    {cadViews.linkTo && (
                      <button
                        aria-label={`Copy link to ${view.name}`}
                        title="Copy link"
                        onClick={() => void copyCad(view, cadViews.linkTo!(view))}
                      >
                        <Link2 />
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {!list.data && <ResourceState state={list} />}
          {list.data && !all.length && !cadViews.list.length && (
            <p>
              No views yet. Save one to return to exactly this picture, with its section, hidden
              parts and measurements.
            </p>
          )}
          {groups.map(
            ([title, entries]) =>
              entries.length > 0 && (
                <div key={title}>
                  <h4>{title}</h4>
                  <ul>
                    {entries.map((view) => (
                      <ViewRow
                        key={view.id}
                        view={view}
                        isOpen={open?.view.id === view.id}
                        select={() => views.select(view)}
                        ask={setDialog}
                        copy={() => void copy(view)}
                      />
                    ))}
                  </ul>
                </div>
              )
          )}
        </section>
      )}
      {dialog?.kind === 'save' && (
        <DetailsDialog
          title="Save view"
          canShare={views.canShare}
          submit={views.save}
          onClose={close}
        />
      )}
      {dialog?.kind === 'edit' && (
        <DetailsDialog
          title="Edit view"
          view={dialog.view}
          canShare={views.canShare}
          submit={(details) => views.edit(dialog.view, details)}
          onClose={close}
        />
      )}
      {dialog?.kind === 'delete' && (
        <DeleteDialog view={dialog.view} remove={() => views.remove(dialog.view)} onClose={close} />
      )}
      {dialog?.kind === 'cad-link' && (
        <LinkDialog
          view={{ name: dialog.view.name, scope: 'SHARED' }}
          link={dialog.link}
          copied={dialog.copied}
          canShare={false}
          onClose={close}
        />
      )}
      {dialog?.kind === 'link' && (
        <LinkDialog
          view={dialog.view}
          link={views.linkTo(dialog.view)}
          copied={dialog.copied}
          canShare={views.canShare}
          share={async () => {
            const { view } = dialog;
            await views.edit(view, {
              name: view.name,
              description: view.description ?? '',
              shared: true,
            });
            await copy({ ...view, scope: 'SHARED' });
          }}
          onClose={close}
        />
      )}
    </>
  );
}
