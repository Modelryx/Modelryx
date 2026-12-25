"""Overlaps that are intended, such as a screw in its thread. See docs/architecture/clash-check.md.

The clash check runs in the browser. The server only keeps which pairs of items it leaves out.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from modelryx.api.model_notes import can_write
from modelryx.core.access import readable_item_ids, require_readable_revision
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.models import ClashException, Item, User
from modelryx.models.common import utcnow

router = APIRouter(prefix="/api/v1", tags=["clash-exceptions"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]

MAX_EXCEPTIONS = 1_000


class ClashExceptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # In any order. Twice the same item for two equal parts that overlap each other.
    item_ids: list[uuid.UUID] = Field(min_length=2, max_length=2)


class ClashExceptionResponse(BaseModel):
    id: uuid.UUID
    item_ids: list[uuid.UUID]
    created_by_name: str
    created_at: datetime


class ClashExceptionList(BaseModel):
    exceptions: list[ClashExceptionResponse]
    can_edit: bool


def _require_edit(principal: Principal) -> None:
    """Designers and reviewers, like writing notes."""
    if not can_write(principal):
        raise HTTPException(
            status_code=403, detail="Designer or reviewer role required to mark overlaps"
        )


def _assembly(db: Session, revision_id: uuid.UUID, principal: Principal) -> Item:
    return db.get_one(Item, require_readable_revision(db, revision_id, principal).part_id)


def _marks(
    db: Session, assembly: Item, principal: Principal, pair: list[uuid.UUID] | None = None
) -> list[ClashExceptionResponse]:
    """The marks of an assembly, without those of an item that the caller must not know about."""
    query = (
        select(ClashException, User.display_name)
        .join(User, User.id == ClashException.created_by)
        .where(ClashException.assembly_item_id == assembly.id)
        .order_by(ClashException.created_at, ClashException.id)
    )
    if pair is not None:
        query = query.where(
            ClashException.first_item_id == pair[0], ClashException.second_item_id == pair[1]
        )
    marks = [
        ClashExceptionResponse(
            id=row.id,
            item_ids=[row.first_item_id, row.second_item_id],
            created_by_name=name,
            created_at=row.created_at,
        )
        for row, name in db.execute(query)
    ]
    readable = readable_item_ids(
        db, principal, {item_id for mark in marks for item_id in mark.item_ids}
    )
    return [mark for mark in marks if readable.issuperset(mark.item_ids)]


@router.get("/revisions/{revision_id}/clash-exceptions", response_model=ClashExceptionList)
def list_clash_exceptions(revision_id: uuid.UUID, db: Db, principal: Actor) -> ClashExceptionList:
    """They belong to the item, so every revision of an assembly has the same ones."""
    assembly = _assembly(db, revision_id, principal)
    return ClashExceptionList(
        exceptions=_marks(db, assembly, principal), can_edit=can_write(principal)
    )


@router.post(
    "/revisions/{revision_id}/clash-exceptions",
    response_model=ClashExceptionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_clash_exception(
    revision_id: uuid.UUID,
    payload: ClashExceptionCreate,
    request: Request,
    db: Db,
    principal: Actor,
) -> ClashExceptionResponse:
    assembly = _assembly(db, revision_id, principal)
    _require_edit(principal)
    if assembly.part_type != "ASSEMBLY":
        raise HTTPException(status_code=409, detail="Only an assembly has parts that can overlap")
    if readable_item_ids(db, principal, payload.item_ids) != set(payload.item_ids):
        raise HTTPException(status_code=404, detail="Item not found")
    count = db.scalar(
        select(func.count())
        .select_from(ClashException)
        .where(ClashException.assembly_item_id == assembly.id)
    )
    if (count or 0) >= MAX_EXCEPTIONS:
        raise HTTPException(
            status_code=409, detail=f"This assembly already has {count} marked pairs"
        )
    user = user_for_principal(db, principal)
    pair = sorted(payload.item_ids)
    created = db.scalar(
        insert(ClashException)
        .values(
            id=uuid.uuid4(),
            assembly_item_id=assembly.id,
            first_item_id=pair[0],
            second_item_id=pair[1],
            created_by=user.id,
            created_at=utcnow(),
        )
        # Two people can mark the same pair. The first one stays.
        .on_conflict_do_nothing(constraint="uq_clash_exceptions_pair")
        .returning(ClashException.id)
    )
    if created is not None:
        _audit(db, request, user, "created", created, assembly.id, pair)
    db.commit()
    marks = _marks(db, assembly, principal, pair)
    if not marks:
        raise HTTPException(status_code=409, detail="The mark was removed at the same moment")
    return marks[0]


@router.delete("/clash-exceptions/{exception_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_clash_exception(
    exception_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> None:
    row = db.get(ClashException, exception_id, with_for_update=True)
    items = {row.assembly_item_id, row.first_item_id, row.second_item_id} if row else set()
    if row is None or readable_item_ids(db, principal, items) != items:
        raise HTTPException(status_code=404, detail="Marked overlap not found")
    _require_edit(principal)
    user = user_for_principal(db, principal)
    pair = [row.first_item_id, row.second_item_id]
    _audit(db, request, user, "deleted", row.id, row.assembly_item_id, pair)
    db.delete(row)
    db.commit()


def _audit(
    db: Session,
    request: Request,
    user: User,
    action: str,
    exception_id: uuid.UUID,
    assembly_item_id: uuid.UUID,
    pair: list[uuid.UUID],
) -> None:
    record_audit(
        db,
        actor_id=user.id,
        action=f"clash_exception.{action}",
        entity_type="clash_exception",
        entity_id=exception_id,
        request_id=request.state.request_id,
        details={
            "assembly_item_id": str(assembly_item_id),
            "item_ids": [str(item_id) for item_id in pair],
        },
    )
