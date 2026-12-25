"""Notes that are pinned to a part of the 3D preview. See docs/architecture/model-notes.md."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from modelryx.api.model_views import current_preview_sha
from modelryx.api.previews import preview_artifact
from modelryx.core.access import readable_revision_condition, require_readable_revision
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.models import (
    Item,
    ModelNote,
    ModelNoteReply,
    Revision,
    RevisionContentSnapshot,
    User,
)
from modelryx.models.common import utcnow
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.model_note_notifications import forget_note, notify_about_note
from modelryx.services.model_view_state import (
    ModelViewStateV1,
    PartId,
    StrictState,
    storable_text,
)

router = APIRouter(prefix="/api/v1", tags=["model-notes"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]

# Only what people write is trimmed. The ID of a part may begin or end with a space.
Body = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2_000),
    AfterValidator(storable_text),
]
PartName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
    AfterValidator(storable_text),
]
MAX_NOTES = 500
MAX_REPLIES = 200


class NotePlace(StrictState):
    """Where the pin is, along the part's own axes."""

    # Shares of the part's box, so that the place fits another scale or a somewhat larger part.
    position: list[Annotated[float, Field(ge=0, le=1)]] = Field(min_length=3, max_length=3)
    # Size of the box in meters, to notice that the part has another size now.
    size: list[Annotated[float, Field(ge=0, le=1e7)]] = Field(min_length=3, max_length=3)


class NoteText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: Body


class NoteCreate(NoteText):
    snapshot_id: uuid.UUID
    occurrence_id: PartId
    part_name: PartName
    place: NotePlace
    state: ModelViewStateV1


class NoteClosed(BaseModel):
    at: datetime
    by_name: str
    # The newest version at that time. Missing when that version no longer exists.
    version_number: int | None


class NoteSummary(BaseModel):
    id: uuid.UUID
    revision_id: uuid.UUID
    snapshot_id: uuid.UUID
    version_number: int
    number: int
    body: str
    author_id: uuid.UUID
    author_name: str
    occurrence_id: str
    part_name: str
    place: dict
    closed: NoteClosed | None
    reply_count: int
    # False after the preview was generated again: measured points may no longer fit.
    same_preview: bool
    can_edit: bool
    can_delete: bool
    can_close: bool
    can_reopen: bool
    created_at: datetime
    edited_at: datetime | None


class NoteReplyResponse(BaseModel):
    id: uuid.UUID
    body: str
    author_id: uuid.UUID
    author_name: str
    can_edit: bool
    can_delete: bool
    created_at: datetime
    edited_at: datetime | None


class NoteDetail(NoteSummary):
    can_reply: bool
    state: dict
    replies: list[NoteReplyResponse]


class OpenNotesElsewhere(BaseModel):
    revision_id: uuid.UUID
    revision_code: str
    open_count: int


class NoteList(BaseModel):
    notes: list[NoteSummary]
    can_write: bool
    # Notes are not copied to a new revision, so point at the ones that are still open.
    other_revisions: list[OpenNotesElsewhere]


def can_write(principal: Principal) -> bool:
    """Designers and reviewers, like sharing a view."""
    return principal.can("item.author") or principal.can("revision.review")


def require_write(principal: Principal) -> None:
    if not can_write(principal):
        raise HTTPException(
            status_code=403, detail="Designer or reviewer role required to write notes"
        )


def can_close(note: ModelNote, revision: Revision, user: User, principal: Principal) -> bool:
    return (
        user.id in {note.author_id, revision.created_by}
        or principal.can("revision.review")
        or principal.can("system.administer")
    )


def summaries(
    db: Session,
    revision: Revision,
    user: User,
    principal: Principal,
    note_id: uuid.UUID | None = None,
) -> list[tuple[ModelNote, dict]]:
    """The notes of a revision, or one of them, with the fields of ``NoteSummary``."""
    author, closer = aliased(User), aliased(User)
    written, closed = aliased(RevisionContentSnapshot), aliased(RevisionContentSnapshot)
    replies = (
        select(func.count(ModelNoteReply.id))
        .where(ModelNoteReply.note_id == ModelNote.id)
        .correlate(ModelNote)
        .scalar_subquery()
    )
    query = (
        select(
            ModelNote,
            author.display_name,
            written.sequence,
            closer.display_name,
            closed.sequence,
            replies,
        )
        .join(author, author.id == ModelNote.author_id)
        .join(written, written.id == ModelNote.snapshot_id)
        .outerjoin(closer, closer.id == ModelNote.closed_by)
        .outerjoin(closed, closed.id == ModelNote.closed_snapshot_id)
        .where(ModelNote.revision_id == revision.id)
        .order_by(ModelNote.number)
    )
    if note_id is not None:
        query = query.where(ModelNote.id == note_id)
    rows = db.execute(query).all()
    previews = {
        snapshot_id: current_preview_sha(db, revision.id, snapshot_id)
        for snapshot_id in {row[0].snapshot_id for row in rows}
    }
    result = []
    for note, author_name, version, closer_name, closed_version, reply_count in rows:
        own = note.author_id == user.id
        fields = {
            "id": note.id,
            "revision_id": note.revision_id,
            "snapshot_id": note.snapshot_id,
            "version_number": version,
            "number": note.number,
            "body": note.body,
            "author_id": note.author_id,
            "author_name": author_name,
            "occurrence_id": note.occurrence_id,
            "part_name": note.part_name,
            "place": note.place_json,
            "closed": NoteClosed(
                at=note.closed_at, by_name=closer_name, version_number=closed_version
            )
            if note.closed_at is not None
            else None,
            "reply_count": reply_count,
            "same_preview": note.preview_sha256 == previews[note.snapshot_id],
            "can_edit": own,
            "can_delete": (own and not reply_count) or principal.can("system.administer"),
            "can_close": note.closed_at is None and can_close(note, revision, user, principal),
            "can_reopen": note.closed_at is not None and (own or can_write(principal)),
            "created_at": note.created_at,
            "edited_at": note.edited_at,
        }
        result.append((note, fields))
    return result


def detail(
    db: Session, revision: Revision, note_id: uuid.UUID, user: User, principal: Principal
) -> NoteDetail:
    [(note, fields)] = summaries(db, revision, user, principal, note_id)
    replies = db.execute(
        select(ModelNoteReply, User.display_name)
        .join(User, User.id == ModelNoteReply.author_id)
        .where(ModelNoteReply.note_id == note_id)
        .order_by(ModelNoteReply.created_at, ModelNoteReply.id)
    )
    return NoteDetail(
        **fields,
        can_reply=can_write(principal),
        state=note.state_json,
        replies=[
            NoteReplyResponse(
                id=reply.id,
                body=reply.body,
                author_id=reply.author_id,
                author_name=name,
                can_edit=reply.author_id == user.id,
                can_delete=reply.author_id == user.id or principal.can("system.administer"),
                created_at=reply.created_at,
                edited_at=reply.edited_at,
            )
            for reply, name in replies
        ],
    )


def readable_note(
    db: Session, note_id: uuid.UUID, principal: Principal, *, lock: bool = False
) -> tuple[ModelNote, Revision]:
    """A note of a readable revision. Anything else is not disclosed."""
    note = db.get(ModelNote, note_id, with_for_update=lock)
    if note is None:
        raise HTTPException(status_code=404, detail="Note not found")
    try:
        revision = require_readable_revision(db, note.revision_id, principal)
    except HTTPException:
        raise HTTPException(status_code=404, detail="Note not found") from None
    return note, revision


def readable_reply(
    db: Session, reply_id: uuid.UUID, principal: Principal
) -> tuple[ModelNoteReply, ModelNote, Revision]:
    reply = db.get(ModelNoteReply, reply_id)
    if reply is None:
        raise HTTPException(status_code=404, detail="Reply not found")
    try:
        note, revision = readable_note(db, reply.note_id, principal, lock=True)
    except HTTPException:
        raise HTTPException(status_code=404, detail="Reply not found") from None
    return reply, note, revision


def audit(
    db: Session, request: Request, user: User, note: ModelNote, action: str, **details
) -> None:
    record_audit(
        db,
        actor_id=user.id,
        action=f"model_note.{action}",
        entity_type="model_note",
        entity_id=note.id,
        request_id=request.state.request_id,
        details={"revision_id": str(note.revision_id), "number": note.number, **details},
    )


@router.get("/revisions/{revision_id}/model-notes", response_model=NoteList)
def list_model_notes(revision_id: uuid.UUID, db: Db, principal: Actor) -> NoteList:
    revision = require_readable_revision(db, revision_id, principal)
    user = user_for_principal(db, principal)
    others = db.execute(
        select(Revision.id, Revision.revision_code, func.count(ModelNote.id))
        .join(ModelNote, ModelNote.revision_id == Revision.id)
        .join(Item, Item.id == Revision.part_id)
        .where(
            Revision.part_id == revision.part_id,
            Revision.id != revision.id,
            ModelNote.closed_at.is_(None),
            readable_revision_condition(db, principal),
        )
        .group_by(Revision.id)
        .order_by(Revision.created_at, Revision.id)
    )
    return NoteList(
        notes=[
            NoteSummary(**fields) for _, fields in summaries(db, revision, user, principal)
        ],
        can_write=can_write(principal),
        other_revisions=[
            OpenNotesElsewhere(revision_id=other_id, revision_code=code, open_count=count)
            for other_id, code, count in others
        ],
    )


@router.post(
    "/revisions/{revision_id}/model-notes",
    response_model=NoteDetail,
    status_code=status.HTTP_201_CREATED,
)
def create_model_note(
    revision_id: uuid.UUID, payload: NoteCreate, request: Request, db: Db, principal: Actor
) -> NoteDetail:
    require_readable_revision(db, revision_id, principal)
    require_write(principal)
    user = user_for_principal(db, principal)
    preview = preview_artifact(db, revision_id, "GLB", payload.snapshot_id)
    # The lock gives notes that are written at the same moment different numbers.
    revision = db.get_one(
        Revision, revision_id, with_for_update=True, populate_existing=True
    )
    count = db.scalar(
        select(func.count()).select_from(ModelNote).where(ModelNote.revision_id == revision_id)
    )
    if (count or 0) >= MAX_NOTES:
        raise HTTPException(
            status_code=409, detail=f"This revision already has {count} notes, which is the limit"
        )
    revision.last_note_number += 1
    note = ModelNote(
        revision_id=revision_id,
        snapshot_id=payload.snapshot_id,
        number=revision.last_note_number,
        author_id=user.id,
        body=payload.body,
        occurrence_id=payload.occurrence_id,
        part_name=payload.part_name,
        place_json=payload.place.model_dump(mode="json"),
        state_json=payload.state.stored(),
        preview_sha256=preview.sha256,
    )
    db.add(note)
    db.flush()
    audit(db, request, user, note, "created", part=note.part_name)
    notify_about_note(
        db, note, actor=user, event="wrote a note", recipients={revision.created_by}
    )
    db.commit()
    return detail(db, revision, note.id, user, principal)


@router.get("/model-notes/{note_id}", response_model=NoteDetail)
def read_model_note(note_id: uuid.UUID, db: Db, principal: Actor) -> NoteDetail:
    _, revision = readable_note(db, note_id, principal)
    return detail(db, revision, note_id, user_for_principal(db, principal), principal)


@router.patch("/model-notes/{note_id}", response_model=NoteDetail)
def update_model_note(
    note_id: uuid.UUID, payload: NoteText, db: Db, principal: Actor
) -> NoteDetail:
    note, revision = readable_note(db, note_id, principal, lock=True)
    user = user_for_principal(db, principal)
    if note.author_id != user.id:
        raise HTTPException(status_code=403, detail="Only the writer can change this note")
    if payload.body != note.body:
        note.body = payload.body
        note.edited_at = utcnow()
    db.commit()
    return detail(db, revision, note_id, user, principal)


@router.delete("/model-notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_model_note(note_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> None:
    note, _ = readable_note(db, note_id, principal, lock=True)
    user = user_for_principal(db, principal)
    if not principal.can("system.administer"):
        if note.author_id != user.id:
            raise HTTPException(status_code=403, detail="Only the writer can delete this note")
        if db.scalar(select(ModelNoteReply.id).where(ModelNoteReply.note_id == note.id).limit(1)):
            raise HTTPException(
                status_code=409, detail="This note has replies. Close it instead of deleting it"
            )
    audit(db, request, user, note, "deleted", author_id=str(note.author_id))
    forget_note(db, note.id)
    db.delete(note)
    db.commit()


@router.post("/model-notes/{note_id}/close", response_model=NoteDetail)
def close_model_note(
    note_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> NoteDetail:
    note, revision = readable_note(db, note_id, principal, lock=True)
    user = user_for_principal(db, principal)
    if not can_close(note, revision, user, principal):
        raise HTTPException(
            status_code=403,
            detail="Only the writer, the creator of the revision or a reviewer can close this note",
        )
    # Closing twice, for example by two people at once, keeps the first.
    if note.closed_at is None:
        note.closed_at = utcnow()
        note.closed_by = user.id
        note.closed_snapshot_id = latest_content_snapshot_id(db, revision.id)
        audit(db, request, user, note, "closed", snapshot_id=str(note.closed_snapshot_id))
        notify_about_note(
            db, note, actor=user, event="closed your note", recipients={note.author_id}
        )
    db.commit()
    return detail(db, revision, note_id, user, principal)


@router.post("/model-notes/{note_id}/reopen", response_model=NoteDetail)
def reopen_model_note(
    note_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> NoteDetail:
    note, revision = readable_note(db, note_id, principal, lock=True)
    user = user_for_principal(db, principal)
    if note.author_id != user.id:
        require_write(principal)
    if note.closed_at is not None:
        note.closed_at = note.closed_by = note.closed_snapshot_id = None
        audit(db, request, user, note, "reopened")
        notify_about_note(
            db, note, actor=user, event="reopened your note", recipients={note.author_id}
        )
    db.commit()
    return detail(db, revision, note_id, user, principal)


@router.post(
    "/model-notes/{note_id}/replies",
    response_model=NoteDetail,
    status_code=status.HTTP_201_CREATED,
)
def create_note_reply(
    note_id: uuid.UUID, payload: NoteText, db: Db, principal: Actor
) -> NoteDetail:
    # The lock keeps a note from being deleted, or filled up, while a reply is added.
    note, revision = readable_note(db, note_id, principal, lock=True)
    require_write(principal)
    user = user_for_principal(db, principal)
    writers = list(
        db.scalars(select(ModelNoteReply.author_id).where(ModelNoteReply.note_id == note.id))
    )
    if len(writers) >= MAX_REPLIES:
        raise HTTPException(
            status_code=409, detail=f"This note already has {len(writers)} replies"
        )
    db.add(ModelNoteReply(note_id=note.id, author_id=user.id, body=payload.body))
    notify_about_note(
        db, note, actor=user, event="replied to a note", recipients={note.author_id, *writers}
    )
    db.commit()
    return detail(db, revision, note_id, user, principal)


@router.patch("/model-note-replies/{reply_id}", response_model=NoteDetail)
def update_note_reply(
    reply_id: uuid.UUID, payload: NoteText, db: Db, principal: Actor
) -> NoteDetail:
    reply, note, revision = readable_reply(db, reply_id, principal)
    user = user_for_principal(db, principal)
    if reply.author_id != user.id:
        raise HTTPException(status_code=403, detail="Only the writer can change this reply")
    if payload.body != reply.body:
        reply.body = payload.body
        reply.edited_at = utcnow()
    db.commit()
    return detail(db, revision, note.id, user, principal)


@router.delete("/model-note-replies/{reply_id}", response_model=NoteDetail)
def delete_note_reply(
    reply_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> NoteDetail:
    """Answers with the note, as its discussion stays open on the page."""
    reply, note, revision = readable_reply(db, reply_id, principal)
    user = user_for_principal(db, principal)
    if reply.author_id != user.id and not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Only the writer can delete this reply")
    audit(db, request, user, note, "reply_deleted", author_id=str(reply.author_id))
    db.delete(reply)
    db.commit()
    return detail(db, revision, note.id, user, principal)
