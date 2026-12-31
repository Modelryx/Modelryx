"""In-app notifications about notes on a 3D model."""

import uuid
from collections.abc import Iterable

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from modelryx.core.access import item_reader_condition
from modelryx.models import Item, ModelNote, Revision, User, UserNotification
from modelryx.models.common import utcnow
from modelryx.services.notifications import queue_email

KIND = "MODEL_NOTE"


def notify_about_note(
    db: Session,
    note: ModelNote,
    *,
    actor: User,
    event: str,
    recipients: Iterable[uuid.UUID],
) -> int:
    """Tell ``recipients`` what ``actor`` did, for example "replied to it".

    Nobody is told about their own actions, or about an item they can no longer open. A
    notification about the same note that is still unread is replaced, so that a lively discussion
    gives one message. The text of the note is left out: notifications stay after someone loses
    access to the item.
    """
    revision = db.get_one(Revision, note.revision_id)
    item = db.get_one(Item, revision.part_id)
    people = set(
        db.scalars(
            select(User.id).where(
                User.id.in_(set(recipients) - {actor.id}),
                User.is_active.is_(True),
                item_reader_condition(db, item),
            )
        )
    )
    unread = {
        row.user_id: row
        for row in db.scalars(
            select(UserNotification).where(
                UserNotification.kind == KIND,
                UserNotification.entity_id == note.id,
                UserNotification.user_id.in_(people),
                UserNotification.read_at.is_(None),
            )
        )
    }
    for user_id in people:
        row = unread.get(user_id)
        if row is None:
            row = UserNotification(
                id=uuid.uuid4(),
                user_id=user_id,
                kind=KIND,
                dedupe_key=f"model-note:{note.id}:{uuid.uuid4()}",
                entity_type="model_note",
                entity_id=note.id,
            )
            db.add(row)
        row.title = f"Note {note.number}: {item.part_number} Rev {revision.revision_code}"
        row.message = f"{actor.display_name} {event}. It is on {note.part_name}."
        row.created_at = utcnow()
        row.details_json = {
            "note_id": str(note.id),
            "note_number": note.number,
            "item_id": str(item.id),
            "item_number": item.part_number,
            "revision_id": str(revision.id),
            "revision_code": revision.revision_code,
        }
        queue_email(db, row)
    return len(people)


def forget_note(db: Session, note_id: uuid.UUID) -> None:
    """Remove the notifications about a note that is deleted."""
    db.execute(
        delete(UserNotification).where(
            UserNotification.kind == KIND, UserNotification.entity_id == note_id
        )
    )
