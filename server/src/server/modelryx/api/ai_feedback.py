"""Owner controls and an opt-in administrator queue; approval never activates AI."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.assistant.feedback import (
    ExpectedTool,
    FeedbackSource,
    correction_metadata,
    validate_candidate,
)
from modelryx.core.audit import user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.engineering_search.feedback import (
    KEY,
    audit,
    bounded_request,
    candidate_view,
    envelope,
    evidence_available,
    expire_feedback,
    request_versions,
    validate_interpretations,
)
from modelryx.engineering_search.glossary import learn_from_feedback
from modelryx.engineering_search.models import SearchRequest, StrictModel
from modelryx.models import AiSearchFeedback

router = APIRouter(prefix="/api/v1/ai/feedback", tags=["ai-feedback"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]
State = Literal["PENDING", "APPROVED_FOR_EVALUATION", "REJECTED"]


class Correction(StrictModel):
    expected_version: int = Field(ge=0)
    comment: str | None = Field(default=None, max_length=1000)
    proposed_correction: str | None = Field(default=None, max_length=2000)
    corrected_request: SearchRequest | None = None
    share_for_review: bool = False
    expected_tool: ExpectedTool | None = None
    correction_sources: list[FeedbackSource] = Field(default_factory=list, max_length=20)


class Review(StrictModel):
    expected_version: int = Field(ge=1)
    decision: Literal["APPROVED_FOR_EVALUATION", "REJECTED"]
    note: str = Field(min_length=1, max_length=1000)


def owned(db, user, feedback_id):
    feedback = db.scalar(
        select(AiSearchFeedback)
        .where(AiSearchFeedback.id == feedback_id, AiSearchFeedback.created_by == user.id)
        .with_for_update()
    )
    if feedback is None:
        raise HTTPException(404, "Feedback not found")
    return feedback


def check_version(feedback, expected):
    if envelope(feedback).get("version", 0) != expected:
        raise HTTPException(409, "Feedback changed; reload before editing or reviewing")


@router.get("")
def mine(
    db: Db,
    principal: Actor,
    settings: Config,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    user = user_for_principal(db, principal)
    expire_feedback(db, settings)
    rows = db.scalars(
        select(AiSearchFeedback)
        .where(AiSearchFeedback.created_by == user.id)
        .order_by(AiSearchFeedback.created_at.desc(), AiSearchFeedback.id)
        .offset(offset)
        .limit(limit)
    )
    result = [candidate_view(db, principal, row, settings) for row in rows]
    db.commit()
    return result


@router.get("/review-queue")
def queue(
    db: Db,
    principal: Actor,
    settings: Config,
    state: State = "PENDING",
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    require_admin(principal)
    expire_feedback(db, settings)
    meta = AiSearchFeedback.interpretation_json[KEY]
    rows = db.scalars(
        select(AiSearchFeedback)
        .where(
            meta["schema"].as_integer() == 1,
            meta["share_for_review"].as_boolean().is_(True),
            meta["state"].as_string() == state,
        )
        .order_by(AiSearchFeedback.created_at, AiSearchFeedback.id)
        .offset(offset)
        .limit(limit)
    )
    result = [candidate_view(db, principal, row, settings) for row in rows]
    db.commit()
    return result


@router.get("/{feedback_id}")
def read(feedback_id: uuid.UUID, db: Db, principal: Actor, settings: Config):
    user = user_for_principal(db, principal)
    expire_feedback(db, settings)
    feedback = db.get(AiSearchFeedback, feedback_id)
    if feedback is None or (
        feedback.created_by != user.id
        and not (principal.can("system.administer") and envelope(feedback).get("share_for_review"))
    ):
        raise HTTPException(404, "Feedback not found")
    result = candidate_view(db, principal, feedback, settings)
    db.commit()
    return result


@router.put("/{feedback_id}")
def correct(
    feedback_id: uuid.UUID, payload: Correction, db: Db, principal: Actor, settings: Config
):
    user = user_for_principal(db, principal)
    expire_feedback(db, settings)
    feedback = owned(db, user, feedback_id)
    check_version(feedback, payload.expected_version)
    meta = dict(envelope(feedback))
    assistant = meta.get("origin") == "assistant"
    if assistant and payload.corrected_request is not None:
        raise HTTPException(422, "Assistant corrections use expected_tool and correction_sources")
    if not assistant and (payload.expected_tool or payload.correction_sources):
        raise HTTPException(422, "Search feedback uses corrected_request")
    correction = bounded_request(payload.corrected_request) if payload.corrected_request else None
    versions = (
        request_versions(db, principal, payload.corrected_request)
        if payload.corrected_request
        else []
    )
    meta.update(
        schema=1,
        version=payload.expected_version + 1,
        state="PENDING",
        share_for_review=payload.share_for_review,
        proposed_correction=payload.proposed_correction,
        corrected_request=correction,
        correction_versions=versions,
    )
    if assistant:
        meta.update(
            correction_metadata(
                db, principal, meta.get("kind"), payload.expected_tool, payload.correction_sources
            )
        )
    meta.pop("review", None)
    feedback.interpretation_json = {**feedback.interpretation_json, KEY: meta}
    if payload.share_for_review and not evidence_available(db, principal, feedback, settings):
        recovery = "ask the question again" if assistant else "run the search again"
        raise HTTPException(409, f"Evidence is unavailable; {recovery}")
    feedback.comment = payload.comment.strip() if payload.comment else None
    audit(db, user, feedback, "corrected")
    result = candidate_view(db, principal, feedback, settings)
    db.commit()
    return result


@router.delete("/{feedback_id}", status_code=204)
def remove(feedback_id: uuid.UUID, db: Db, principal: Actor, settings: Config):
    user = user_for_principal(db, principal)
    expire_feedback(db, settings)
    feedback = owned(db, user, feedback_id)
    audit(db, user, feedback, "deleted")
    db.delete(feedback)
    db.commit()
    return Response(status_code=204)


@router.post("/{feedback_id}/unshare")
def unshare(feedback_id: uuid.UUID, db: Db, principal: Actor, settings: Config):
    user = user_for_principal(db, principal)
    expire_feedback(db, settings)
    feedback = owned(db, user, feedback_id)
    meta = dict(envelope(feedback))
    if meta.get("share_for_review"):
        # Withdrawal only removes consent. It cannot replace another edit or
        # grant access, so it applies to the latest row without a version match.
        meta.update(share_for_review=False, state="PENDING", version=meta.get("version", 0) + 1)
        meta.pop("review", None)
        feedback.interpretation_json = {**feedback.interpretation_json, KEY: meta}
        audit(db, user, feedback, "unshared")
    result = candidate_view(db, principal, feedback, settings)
    db.commit()
    return result


@router.post("/{feedback_id}/review")
def review(feedback_id: uuid.UUID, payload: Review, db: Db, principal: Actor, settings: Config):
    require_admin(principal)
    user = user_for_principal(db, principal)
    expire_feedback(db, settings)
    feedback = db.scalar(
        select(AiSearchFeedback).where(AiSearchFeedback.id == feedback_id).with_for_update()
    )
    if feedback is None or not envelope(feedback).get("share_for_review"):
        raise HTTPException(404, "Feedback not found")
    check_version(feedback, payload.expected_version)
    if feedback.created_by == user.id:
        raise HTTPException(409, "An independent administrator must review this candidate")
    if envelope(feedback).get("state") != "PENDING":
        raise HTTPException(409, "Candidate has already been reviewed")
    if not payload.note.strip():
        raise HTTPException(422, "A review note is required")
    if payload.decision == "APPROVED_FOR_EVALUATION":
        if not evidence_available(db, principal, feedback, settings):
            raise HTTPException(409, "Evidence changed or access is unavailable")
        if not (envelope(feedback).get("proposed_correction") or "").strip():
            raise HTTPException(409, "A proposed correction is required")
        if envelope(feedback).get("origin") == "assistant":
            validate_candidate(db, principal, feedback)
        else:
            validate_interpretations(db, principal, feedback)
    meta = {
        **envelope(feedback),
        "version": payload.expected_version + 1,
        "state": payload.decision,
        "review": {
            "reviewer_id": str(user.id),
            "note": payload.note.strip(),
            "reviewed_at": datetime.now(UTC).isoformat(),
        },
    }
    feedback.interpretation_json = {**feedback.interpretation_json, KEY: meta}
    audit(db, user, feedback, "reviewed")
    if payload.decision == "APPROVED_FOR_EVALUATION":
        # L3: an approved search correction may propose a glossary entry; never activates one.
        learn_from_feedback(db, [feedback.id])
    result = candidate_view(db, principal, feedback, settings)
    db.commit()
    return result
