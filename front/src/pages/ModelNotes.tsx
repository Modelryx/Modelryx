import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, Link2, MapPinPlus, Pencil, Trash2, X } from 'lucide-react';
import { ActionDialog } from '../components/ActionDialog';
import { Button } from '../components/Button';
import { shortDate } from '../components/ListTools';
import { ResourceState } from '../components/ResourceState';
import { copyText, useRequest } from '../components/useRequest';
import { missingCadViewText } from './pmiText';
import { DRAFT_PIN, type ModelNotes, type Note, type NoteReply } from './useModelNotes';
import './ModelNotes.css';

const MAX_TEXT = 2000;

/** Pins in the 3D view. The viewer says where they are; they are moved without drawing the page. */
export function ModelPins({ notes }: { notes: ModelNotes }) {
  const { viewer, pins, all, open, select } = notes;
  const elements = useRef(new Map<string, HTMLElement>());
  useEffect(
    () =>
      viewer?.on('pinsMoved', (positions) =>
        positions.forEach(({ id, x, y, state }) => {
          const element = elements.current.get(id);
          if (!element) return;
          element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
          element.dataset.state = state;
        })
      ),
    [viewer]
  );
  const keep = (id: string) => (element: HTMLElement | null) => {
    if (element) elements.current.set(id, element);
    else elements.current.delete(id);
  };
  return (
    <div className="model-pins">
      {pins.map(({ id }) => {
        if (id === DRAFT_PIN)
          return (
            <span key={id} ref={keep(id)} className="model-pin" data-current aria-hidden="true">
              <span>+</span>
            </span>
          );
        const note = all.find((entry) => entry.id === id);
        if (!note) return null;
        return (
          <button
            key={id}
            ref={keep(id)}
            className="model-pin"
            data-closed={!!note.closed || undefined}
            data-current={open?.note.id === id || undefined}
            aria-label={`Note ${note.number} on ${note.part_name}`}
            title={note.body.length > 120 ? `${note.body.slice(0, 120)}…` : note.body}
            onClick={() => select(note)}
          >
            <span>{note.number}</span>
          </button>
        );
      })}
    </div>
  );
}

function TextForm({
  label,
  initial = '',
  action,
  busyAction,
  submit,
  onCancel,
  autoFocus,
}: {
  label: string;
  initial?: string;
  action: string;
  busyAction: string;
  submit: (text: string) => Promise<unknown>;
  onCancel?: () => void;
  autoFocus?: boolean;
}) {
  const [text, setText] = useState(initial);
  const { busy, error, run } = useRequest();
  const ready = !busy && !!text.trim();
  const send = async () => {
    if (ready && (await run(() => submit(text.trim())))) setText('');
  };
  return (
    <form
      className="model-note-form"
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
    >
      <textarea
        aria-label={label}
        placeholder={label}
        rows={3}
        maxLength={MAX_TEXT}
        value={text}
        autoFocus={autoFocus}
        // What is typed goes behind a text that is there already.
        onFocus={({ target }) => {
          if (target.value === initial) target.setSelectionRange(initial.length, initial.length);
        }}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
            event.preventDefault();
            void send();
          }
        }}
      />
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div>
        <button type="submit" className="model-note-main" disabled={!ready}>
          {busy ? busyAction : action}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}

function ConfirmDialog({
  title,
  text,
  action,
  onClose,
}: {
  title: string;
  text: string;
  action: () => Promise<unknown>;
  onClose: () => void;
}) {
  const { busy, error, run } = useRequest();
  return (
    <ActionDialog title={title} onClose={onClose}>
      <p>{text}</p>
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
            if (await run(action)) onClose();
          }}
        >
          {busy ? 'Deleting…' : 'Delete'}
        </Button>
      </div>
    </ActionDialog>
  );
}

function Written({ by, at, edited }: { by: string; at: string; edited: string | null }) {
  return (
    <small>
      {by} · <time dateTime={at}>{shortDate(at)}</time>
      {edited && ' · edited'}
    </small>
  );
}

function Reply({
  reply,
  notes,
  askToDelete,
}: {
  reply: NoteReply;
  notes: ModelNotes;
  askToDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  return (
    <li>
      <div>
        <Written by={reply.author_name} at={reply.created_at} edited={reply.edited_at} />
        {reply.can_edit && !editing && (
          <button aria-label="Edit reply" title="Edit" onClick={() => setEditing(true)}>
            <Pencil />
          </button>
        )}
        {reply.can_delete && !editing && (
          <button aria-label="Delete reply" title="Delete" onClick={askToDelete}>
            <Trash2 />
          </button>
        )}
      </div>
      {editing ? (
        <TextForm
          label="Reply"
          initial={reply.body}
          action="Save"
          busyAction="Saving…"
          autoFocus
          submit={async (text) => {
            await notes.editReply(reply, text);
            setEditing(false);
          }}
          onCancel={() => setEditing(false)}
        />
      ) : (
        <p>{reply.body}</p>
      )}
    </li>
  );
}

/** One note with its discussion. */
function NoteCard({ notes }: { notes: ModelNotes }) {
  const { open, versions, viewer } = notes;
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState<{ reply?: NoteReply }>();
  const [link, setLink] = useState<{ copied: boolean }>();
  const { busy, error, run } = useRequest();
  const heading = useId();
  const panel = useRef<HTMLElement>(null);
  const { uncover } = notes;
  const shown = open?.shown;
  useEffect(() => {
    const picture = panel.current?.closest('.model-stage');
    if (shown && panel.current && picture)
      uncover(panel.current.getBoundingClientRect(), picture.getBoundingClientRect());
  }, [shown, uncover]);
  if (!open || !versions) return null;
  const { note, result } = open;
  const onItsVersion = note.snapshot_id === versions.shown;
  const part = viewer?.comparePlace({ occurrenceId: note.occurrence_id, place: note.place });
  const remarks: string[] = [];
  if (part === 'missing') remarks.push('This part is not in this version, so there is no pin.');
  else if (part === 'resized' && !onItsVersion)
    remarks.push('This part has another size in this version, so the pin can be a little off.');
  if (result.measurementsLeftOut)
    remarks.push(
      `Measurements are not shown, because ${onItsVersion ? 'the preview was generated again' : 'this is another version'}.`
    );
  if (notes.missingCadView !== undefined) remarks.push(missingCadViewText(notes.missingCadView));
  return (
    <section ref={panel} className="model-note-panel" aria-labelledby={heading}>
      <header>
        <button
          aria-label="All notes"
          title="All notes"
          onClick={() => {
            notes.setListOpen(true);
            notes.close();
          }}
        >
          <ArrowLeft />
        </button>
        <h3 id={heading}>Note {note.number}</h3>
        <span title={note.part_name}>{note.part_name}</span>
        <button aria-label="Close notes" title="Close" onClick={() => leave(notes)}>
          <X />
        </button>
      </header>
      <div className="model-note-body">
        <div>
          <Written by={note.author_name} at={note.created_at} edited={note.edited_at} />
          {note.can_edit && !editing && (
            <button aria-label="Edit note" title="Edit" onClick={() => setEditing(true)}>
              <Pencil />
            </button>
          )}
          {note.can_delete && !editing && (
            <button aria-label="Delete note" title="Delete" onClick={() => setRemoving({})}>
              <Trash2 />
            </button>
          )}
          <button
            aria-label="Copy link to this note"
            title="Copy link"
            onClick={async () => setLink({ copied: await copyText(notes.linkTo(note)) })}
          >
            <Link2 />
          </button>
        </div>
        {editing ? (
          <TextForm
            label="Note"
            initial={note.body}
            action="Save"
            busyAction="Saving…"
            autoFocus
            submit={async (text) => {
              await notes.edit(note, text);
              setEditing(false);
            }}
            onCancel={() => setEditing(false)}
          />
        ) : (
          <p>{note.body}</p>
        )}
        {!onItsVersion && (
          <p className="model-note-remark">Written on version {note.version_number}.</p>
        )}
        {remarks.map((text) => (
          <p key={text} role="status" className="model-note-remark">
            {text}
          </p>
        ))}
        {note.replies.length > 0 && (
          <ul aria-label="Replies">
            {note.replies.map((reply) => (
              <Reply
                key={reply.id}
                reply={reply}
                notes={notes}
                askToDelete={() => setRemoving({ reply })}
              />
            ))}
          </ul>
        )}
        {note.closed && (
          <p className="model-note-closed">
            Closed by {note.closed.by_name} on {shortDate(note.closed.at)}
            {note.closed.version_number !== null && `, version ${note.closed.version_number}`}.
          </p>
        )}
        {note.can_reply && (
          <TextForm
            key={note.id}
            label="Reply"
            action="Reply"
            busyAction="Sending…"
            submit={(text) => notes.reply(note, text)}
          />
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
      </div>
      <footer>
        {note.can_close && (
          <button disabled={busy} onClick={() => void run(() => notes.setClosed(note, true))}>
            Close note
          </button>
        )}
        {note.can_reopen && (
          <button disabled={busy} onClick={() => void run(() => notes.setClosed(note, false))}>
            Reopen note
          </button>
        )}
        {notes.canGoBack && <button onClick={notes.goBack}>Back to my view</button>}
        {!onItsVersion ? (
          <button onClick={() => notes.showOn(note.snapshot_id)}>
            Show on version {note.version_number}
          </button>
        ) : (
          versions.shown !== versions.current && (
            <button onClick={() => notes.showOn(versions.current)}>
              Show on the current version
            </button>
          )
        )}
      </footer>
      {removing && (
        <ConfirmDialog
          title={removing.reply ? 'Delete reply' : 'Delete note'}
          text={
            removing.reply
              ? `Delete the reply of ${removing.reply.author_name}?`
              : `Delete note ${note.number}${note.reply_count ? ' and its replies' : ''}? Its number is not used again.`
          }
          action={() => (removing.reply ? notes.removeReply(removing.reply) : notes.remove(note))}
          onClose={() => setRemoving(undefined)}
        />
      )}
      {link && (
        <ActionDialog title="Link to this note" onClose={() => setLink(undefined)}>
          <p>{link.copied ? 'The link was copied.' : 'Copy this link:'}</p>
          <label className="dialog-field">
            Link
            <input readOnly value={notes.linkTo(note)} onFocus={(event) => event.target.select()} />
          </label>
          <div className="dialog-actions">
            <Button variant="secondary" onClick={() => setLink(undefined)}>
              Close
            </Button>
          </div>
        </ActionDialog>
      )}
    </section>
  );
}

function WriteCard({ notes }: { notes: ModelNotes }) {
  const { draft, stopWriting, write } = notes;
  const heading = useId();
  if (!draft) return null;
  return (
    <section className="model-note-panel" aria-labelledby={heading}>
      <header>
        <h3 id={heading}>New note</h3>
        <span title={draft.target?.name}>{draft.target?.name}</span>
        <button aria-label="Cancel the new note" title="Cancel" onClick={stopWriting}>
          <X />
        </button>
      </header>
      <div className="model-note-body">
        {draft.target ? (
          <>
            <TextForm
              label="What is the matter here?"
              initial={draft.text}
              action="Save note"
              busyAction="Saving…"
              autoFocus
              submit={write}
              onCancel={stopWriting}
            />
            <p className="model-note-remark">
              The note keeps the picture as it is when you save: turn, cut or hide parts so that
              others see the problem.
            </p>
          </>
        ) : (
          <p role="status">
            {draft.missed
              ? 'There is no part at that place. Click on the model.'
              : 'Click the place on the model. You can still turn it by dragging.'}
          </p>
        )}
      </div>
    </section>
  );
}

function NoteRow({ note, missing, select }: { note: Note; missing: boolean; select: () => void }) {
  const about = [
    note.part_name,
    note.author_name,
    note.reply_count && `${note.reply_count} ${note.reply_count === 1 ? 'reply' : 'replies'}`,
    note.closed && 'closed',
    missing && 'not in this version',
  ].filter(Boolean);
  return (
    <li>
      <button data-closed={!!note.closed || undefined} onClick={select}>
        <b>{note.number}</b>
        <span>
          <span>{note.body}</span>
          <small>{about.join(' · ')}</small>
        </span>
      </button>
    </li>
  );
}

function NoteListCard({ notes, revisionPath }: { notes: ModelNotes; revisionPath: string }) {
  const { list, all, viewer, showClosed, setShowClosed, otherRevisions } = notes;
  const heading = useId();
  const closed = all.filter((note) => note.closed).length;
  const rows = all.filter((note) => showClosed || !note.closed);
  let empty: ReactNode;
  if (list.data && !rows.length)
    empty = closed
      ? 'No open notes.'
      : notes.canWrite
        ? 'No notes yet. Add one to point at a place on a part.'
        : 'No notes yet. Designers and reviewers can add them.';
  return (
    <section className="model-note-panel" aria-labelledby={heading}>
      <header>
        <h3 id={heading}>Notes</h3>
        <span />
        <button aria-label="Close notes" title="Close" onClick={() => leave(notes)}>
          <X />
        </button>
      </header>
      <div className="model-note-body">
        {notes.canWrite && (
          <button className="model-note-add" onClick={notes.startWriting}>
            <MapPinPlus />
            Add note
          </button>
        )}
        {!list.data && <ResourceState state={list} />}
        {empty && <p>{empty}</p>}
        {rows.length > 0 && (
          <ul className="model-note-rows">
            {rows.map((note) => (
              <NoteRow
                key={note.id}
                note={note}
                missing={!!viewer && !viewer.hasPart(note.occurrence_id)}
                select={() => notes.select(note)}
              />
            ))}
          </ul>
        )}
        {closed > 0 && (
          <label>
            <input
              type="checkbox"
              checked={showClosed}
              onChange={(event) => setShowClosed(event.target.checked)}
            />
            Show closed notes ({closed})
          </label>
        )}
        {otherRevisions.map(({ revision_id, revision_code, open_count }) => (
          <p key={revision_id} className="model-note-remark">
            {open_count === 1 ? '1 note is' : `${open_count} notes are`} still open on{' '}
            <Link
              to={`${revisionPath.slice(0, revisionPath.lastIndexOf('/') + 1)}${encodeURIComponent(revision_id)}?section=preview`}
            >
              revision {revision_code}
            </Link>
            .
          </p>
        ))}
      </div>
    </section>
  );
}

function leave(notes: ModelNotes) {
  notes.setListOpen(false);
  if (notes.open) notes.close();
}

export function ModelNotesPanel({
  notes,
  revisionPath,
}: {
  notes: ModelNotes;
  revisionPath: string;
}) {
  if (notes.draft) return <WriteCard notes={notes} />;
  if (notes.error)
    return (
      <div className="model-view-bar" role="alert">
        <p>{notes.error}</p>
        <div>
          <button onClick={notes.dismissError}>Close</button>
        </div>
      </div>
    );
  if (notes.open) return <NoteCard key={notes.open.note.id} notes={notes} />;
  return notes.listOpen ? <NoteListCard notes={notes} revisionPath={revisionPath} /> : null;
}
