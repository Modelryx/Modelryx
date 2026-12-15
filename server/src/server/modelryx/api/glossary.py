"""Organization glossary (L3): administrators review learned terms and add their own."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.engineering_search.glossary import (
    learn_from_feedback,
    normalize_term,
    valid_pair,
)
from modelryx.models import GlossaryTerm

router = APIRouter(prefix="/api/v1/ai/glossary", tags=["ai-glossary"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Status = Literal["PROPOSED", "ACTIVE", "RETIRED"]


class GlossaryTermResponse(BaseModel):
    id: uuid.UUID
    term: str
    meaning: str
    status: Status
    origin: Literal["feedback", "manual"]
    support_count: int
    notes: str | None
    created_at: datetime
    updated_at: datetime
    reviewed_at: datetime | None


class GlossaryTermCreate(BaseModel):
    term: str = Field(min_length=1, max_length=40)
    meaning: str = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=500)


class GlossaryStatusChange(BaseModel):
    status: Literal["ACTIVE", "RETIRED"]
    notes: str | None = Field(default=None, max_length=500)


class LearnResponse(BaseModel):
    examined: int
    proposed: int
    updated: int
    skipped: int


def _response(row: GlossaryTerm) -> GlossaryTermResponse:
    return GlossaryTermResponse.model_validate(row, from_attributes=True)


def _audit(db, user, row, action, request, details=None):
    record_audit(
        db,
        actor_id=user.id,
        action=f"ai.glossary.{action}",
        entity_type="glossary_term",
        entity_id=row.id,
        request_id=getattr(request.state, "request_id", str(uuid.uuid4())),
        details={"term": row.term, "meaning": row.meaning, **(details or {})},
    )


@router.get("", response_model=list[GlossaryTermResponse])
def list_terms(
    db: Db,
    principal: Actor,
    status: Annotated[Status, Query()] = "ACTIVE",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> list[GlossaryTermResponse]:
    # Everyone may read what search does with their words; proposals are for administrators.
    if status != "ACTIVE":
        require_admin(principal)
    rows = db.scalars(
        select(GlossaryTerm)
        .where(GlossaryTerm.status == status)
        .order_by(GlossaryTerm.support_count.desc(), GlossaryTerm.term, GlossaryTerm.meaning)
        .offset(offset)
        .limit(limit)
    )
    return [_response(row) for row in rows]


@router.post("", response_model=GlossaryTermResponse, status_code=201)
def create_term(
    payload: GlossaryTermCreate, request: Request, db: Db, principal: Actor
) -> GlossaryTermResponse:
    require_admin(principal)
    user = user_for_principal(db, principal)
    term, meaning = normalize_term(payload.term), " ".join(payload.meaning.split())
    problem = valid_pair(term, meaning.casefold())
    if problem:
        raise HTTPException(422, problem)
    active = db.scalar(
        select(GlossaryTerm).where(GlossaryTerm.term == term, GlossaryTerm.status == "ACTIVE")
    )
    if active is not None:
        raise HTTPException(409, f'"{term}" already means "{active.meaning}"; retire it first')
    now = datetime.now(UTC)
    row = db.scalar(
        select(GlossaryTerm).where(GlossaryTerm.term == term, GlossaryTerm.meaning == meaning)
    )
    if row is None:
        row = GlossaryTerm(
            term=term,
            meaning=meaning,
            origin="manual",
            support_count=0,
            source_feedback_ids=[],
            created_by=user.id,
            created_at=now,
        )
        db.add(row)
    row.status = "ACTIVE"
    row.notes = payload.notes.strip() if payload.notes else row.notes
    row.reviewed_by, row.reviewed_at, row.updated_at = user.id, now, now
    db.flush()
    _audit(db, user, row, "created", request)
    db.commit()
    return _response(row)


@router.post("/learn", response_model=LearnResponse)
def learn(request: Request, db: Db, principal: Actor) -> LearnResponse:
    """Propose terms from every search correction approved for evaluation."""
    require_admin(principal)
    report = learn_from_feedback(db)
    db.commit()
    return LearnResponse(**report.__dict__)


@router.post("/{term_id}/status", response_model=GlossaryTermResponse)
def change_status(
    term_id: uuid.UUID,
    payload: GlossaryStatusChange,
    request: Request,
    db: Db,
    principal: Actor,
) -> GlossaryTermResponse:
    require_admin(principal)
    user = user_for_principal(db, principal)
    row = db.scalar(select(GlossaryTerm).where(GlossaryTerm.id == term_id).with_for_update())
    if row is None:
        raise HTTPException(404, "Glossary term not found")
    if row.status == payload.status:
        return _response(row)
    if payload.status == "ACTIVE":
        other = db.scalar(
            select(GlossaryTerm).where(
                GlossaryTerm.term == row.term,
                GlossaryTerm.status == "ACTIVE",
                GlossaryTerm.id != row.id,
            )
        )
        if other is not None:
            raise HTTPException(
                409, f'"{row.term}" already means "{other.meaning}"; retire it first'
            )
    previous = row.status
    now = datetime.now(UTC)
    row.status = payload.status
    if payload.notes:
        row.notes = payload.notes.strip()
    row.reviewed_by, row.reviewed_at, row.updated_at = user.id, now, now
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another meaning of this term was activated") from None
    _audit(
        db,
        user,
        row,
        "activated" if payload.status == "ACTIVE" else "retired",
        request,
        {"previous_status": previous},
    )
    db.commit()
    return _response(row)
