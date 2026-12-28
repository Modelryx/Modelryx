import { drawingNote, type DrawingOutcome } from './cad-format';

/** Says what an edit did to the automatic drawing. Nothing if the part has none. */
export function DrawingOutcomeNote({ outcome }: { outcome: DrawingOutcome | undefined }) {
  const note = drawingNote(outcome);
  if (!note) return null;
  return note.warning ? (
    <p className="cad-drawing-warning" role="alert">
      {note.text}
    </p>
  ) : (
    <p className="muted">{note.text}</p>
  );
}
