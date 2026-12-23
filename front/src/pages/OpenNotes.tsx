import { MapPin } from 'lucide-react';
import { Link } from 'react-router-dom';
import type { OpenNote } from '../workflow-api';
import './OpenNotes.css';

type Place = {
  revisionPath: string;
  /** The version under review. */
  snapshotId: string;
};
const count = (notes: OpenNote[]) =>
  `${notes.length} open ${notes.length === 1 ? 'note' : 'notes'}`;
const noteLink = ({ revisionPath, snapshotId }: Place, note: OpenNote) =>
  `${revisionPath}?${new URLSearchParams({ section: 'preview', version: snapshotId, note: note.id })}`;

/** Says that notes on the 3D model are not settled yet, and opens the first one. */
export function OpenNotesLink({ notes, ...place }: Place & { notes?: OpenNote[] }) {
  if (!notes?.length) return null;
  return (
    <Link className="open-notes-link" to={noteLink(place, notes[0])}>
      <MapPin size={14} aria-hidden />
      {count(notes)}
    </Link>
  );
}

/** The open notes that a reviewer has to confirm to approve anyway. */
export function OpenNotesConfirmation({
  notes,
  confirmed,
  onChange,
  ...place
}: Place & {
  notes: OpenNote[];
  confirmed: boolean;
  onChange: (confirmed: boolean) => void;
}) {
  if (!notes.length) return null;
  return (
    <div className="open-notes" role="group" aria-label="Open notes on the 3D model">
      <ul>
        {notes.map((note) => (
          <li key={note.id}>
            {/* In a new tab, so that the decision that is being written stays. */}
            <a href={noteLink(place, note)} target="_blank" rel="noreferrer">
              Note {note.number}
            </a>
            <span>
              {note.text} <small>{note.part_name}</small>
            </span>
          </li>
        ))}
      </ul>
      <label className="dialog-check">
        <input
          type="checkbox"
          required
          checked={confirmed}
          onChange={(event) => onChange(event.target.checked)}
        />{' '}
        Approve with {count(notes)}
      </label>
    </div>
  );
}
