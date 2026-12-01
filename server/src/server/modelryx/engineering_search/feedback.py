"""Private search corrections and independently reviewed evaluation candidates.

The existing feedback JSON holds a versioned envelope. Nothing in this module is
read by interpretation, retrieval, tools, or engineering-record mutation paths.
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, func, select

from modelryx.core.audit import record_audit
from modelryx.core.auth import Principal
from modelryx.core.roles import effective_role, roles_for_user
from modelryx.engineering_search.models import SearchRequest
from modelryx.models import (
    AiSearchFeedback,
    AiSearchSession,
    Item,
    MetadataExtraction,
    Revision,
    User,
)
from modelryx.services.artifact_content import latest_content_snapshot_id

KEY = "_learning"


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def bounded_request(request: SearchRequest) -> dict:
    value = request.model_dump(mode="json")
    if len(json.dumps(value).encode()) > 16384:
        raise HTTPException(413, "Feedback interpretation exceeds 16 KiB")
    return value


def expire_feedback(db, settings) -> None:
    # Neither editing nor reviewing renews retention. Session deletion cascades.
    now = datetime.now(UTC)
    db.execute(
        delete(AiSearchFeedback).where(
            AiSearchFeedback.created_at < now - timedelta(days=settings.ai_feedback_retention_days)
        )
    )
    db.execute(
        delete(AiSearchSession).where(
            AiSearchSession.updated_at
            < now - timedelta(days=settings.ai_search_history_retention_days)
        )
    )
    from modelryx.assistant.feedback import purge_orphaned_feedback

    purge_orphaned_feedback(db, settings)


def is_assistant_session(session) -> bool:
    history = session.history_json or []
    return bool(history and history[0].get("origin") == "assistant_feedback")


def source_version(db, principal, item_id, revision_id=None, *, item_only=False) -> dict:
    from modelryx.api.items import readable_item_revision

    item_id = uuid.UUID(str(item_id))
    item = db.get(Item, item_id)
    if item is None or item.status != "ACTIVE":
        raise HTTPException(404, "Feedback evidence is unavailable")
    selected_revision = revision_id or item.current_revision_id
    revision = None
    if selected_revision and not item_only:
        try:
            revision = readable_item_revision(
                db, item_id, uuid.UUID(str(selected_revision)), principal
            )
        except HTTPException:
            raise HTTPException(404, "Feedback evidence is unavailable") from None
    extraction = (
        db.get(MetadataExtraction, revision.current_metadata_extraction_id)
        if revision and revision.current_metadata_extraction_id
        else None
    )
    snapshot = latest_content_snapshot_id(db, revision.id) if revision else None

    return source_record(item, revision, extraction, snapshot)


def source_record(item, revision, extraction, snapshot):
    # Hash authoritative identity/metadata and the selected extraction, never copy
    # engineering text into feedback. Current access is checked again on reads.
    def columns(row):
        return {c.key: getattr(row, c.key) for c in row.__table__.columns} if row else None

    return {
        "item_id": str(item.id),
        "revision_id": str(revision.id) if revision else None,
        "scope": "revision" if revision else "item",
        "snapshot_id": str(snapshot) if snapshot else None,
        "fingerprint": digest([columns(item), columns(revision), columns(extraction), snapshot]),
    }


def request_versions(db, principal, request: SearchRequest) -> list[dict]:
    versions = []
    for relationship in request.relationships:
        versions.append(source_version(db, principal, relationship.target_item_id))
    if request.similarity:
        revision = db.get(Revision, request.similarity.source_item_revision_id)
        if revision is None:
            raise HTTPException(404, "Feedback evidence is unavailable")
        versions.append(source_version(db, principal, revision.part_id, revision.id))
    return versions


def capture_event(db, principal, response, query: str) -> dict:
    versions = request_versions(db, principal, response.interpretation)
    for result in response.results:
        versions.append(
            source_version(
                db,
                principal,
                result.item_id,
                result.revision_id,
                item_only=result.revision_id is None,
            )
        )
    return {
        "event_id": str(uuid.uuid4()),
        "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
        "source_versions": list({(v["item_id"], v["revision_id"]): v for v in versions}.values()),
    }


def live_principal(db, user_id):
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    roles = tuple(sorted(roles_for_user(user)))
    return Principal(
        user.external_subject,
        user.display_name,
        effective_role(roles),
        auth_version=user.auth_version or 0,
        roles=roles,
    )


def versions_available(db, principal, versions) -> bool:
    from modelryx.engineering_search.feedback_sources import versions_available as batch_available

    return batch_available(db, [principal], versions)


def envelope(feedback) -> dict:
    return (feedback.interpretation_json or {}).get(KEY, {})


def evidence_available(db, principal, feedback, settings=None) -> bool:
    meta = envelope(feedback)
    owner = live_principal(db, feedback.created_by)
    if meta.get("schema") != 1 or not owner or not meta.get("search_event_id"):
        return False
    versions = meta.get("source_versions", []) + meta.get("correction_versions", [])
    from modelryx.engineering_search.feedback_sources import versions_available as batch_available

    if not batch_available(db, [owner, principal], versions):
        return False
    if meta.get("origin") == "assistant":
        from modelryx.assistant.feedback import origin_available
        from modelryx.core.config import get_settings

        if not origin_available(
            db, feedback, settings or get_settings(), principals=(owner, principal)
        ):
            return False
    return True


def audit(db, user, feedback, action):
    meta = envelope(feedback)
    record_audit(
        db,
        actor_id=user.id,
        action=f"ai.feedback.{action}",
        entity_type="ai_search_feedback",
        entity_id=feedback.id,
        request_id=str(uuid.uuid4()),
        details={
            "version": meta.get("version", 0),
            "state": meta.get("state", "LEGACY"),
            "shared": meta.get("share_for_review", False),
            "candidate_sha256": digest(feedback.interpretation_json),
        },
    )


def create_candidate(db, principal, user, session, payload, *, extra=None, submission=None):
    # Caller locks the parent row: bounds and event selection stay consistent.
    submission_digest = digest(
        submission if submission is not None else payload.model_dump(mode="json")
    )
    if payload.client_feedback_id:
        existing = db.scalar(
            select(AiSearchFeedback).where(
                AiSearchFeedback.session_id == session.id,
                AiSearchFeedback.interpretation_json[KEY]["client_feedback_id"].as_string()
                == str(payload.client_feedback_id),
            )
        )
        if existing:
            if envelope(existing).get("submission_sha256") != submission_digest:
                raise HTTPException(
                    409, "Feedback retry identifier already used for another payload"
                )
            return existing
    count = db.scalar(
        select(func.count())
        .select_from(AiSearchFeedback)
        .where(AiSearchFeedback.session_id == session.id)
    )
    if count >= 50:
        raise HTTPException(409, "Maximum feedback entries for this session reached")
    history = session.history_json or []
    event = (
        next(
            (e for e in reversed(history) if e.get("event_id") == str(payload.search_event_id)),
            None,
        )
        if payload.search_event_id
        else (history[-1] if history else None)
    )
    if payload.search_event_id and event is None:
        raise HTTPException(409, "Search event is no longer retained")
    if payload.share_for_review and (not event or not event.get("event_id")):
        raise HTTPException(409, "Run the search again before sharing feedback")
    original = bounded_request(
        SearchRequest.model_validate(event["request"] if event else session.current_request_json)
    )
    correction = bounded_request(payload.corrected_request) if payload.corrected_request else None
    correction_versions = (
        request_versions(db, principal, payload.corrected_request)
        if payload.corrected_request
        else []
    )
    versions = event.get("source_versions", []) if event else []
    if event and not versions_available(db, principal, versions):
        if extra and extra.get("origin") == "assistant":
            raise HTTPException(409, "Answer evidence changed; ask the question again")
        raise HTTPException(409, "Search evidence changed; run the search again")
    original[KEY] = {
        "schema": 1,
        "version": 1,
        "state": "PENDING",
        "share_for_review": payload.share_for_review,
        "proposed_correction": payload.proposed_correction,
        "corrected_request": correction,
        "correction_versions": correction_versions,
        "search_event_id": event.get("event_id") if event else None,
        "query_sha256": event.get("query_sha256") if event else None,
        "source_versions": versions,
        "client_feedback_id": str(payload.client_feedback_id)
        if payload.client_feedback_id
        else None,
        "submission_sha256": submission_digest,
        **(extra or {}),
    }
    feedback = AiSearchFeedback(
        session_id=session.id,
        created_by=user.id,
        category=payload.category,
        comment=payload.comment.strip() if payload.comment else None,
        interpretation_json=original,
    )
    db.add(feedback)
    db.flush()
    audit(db, user, feedback, "created")
    return feedback


def candidate_view(db, principal, feedback, settings):
    meta = envelope(feedback)
    available = evidence_available(db, principal, feedback, settings)
    assistant = meta.get("origin") == "assistant"
    details = None
    if assistant and available:
        from modelryx.assistant.feedback import origin_details

        details = origin_details(db, feedback, settings)
    return {
        "id": feedback.id,
        "session_id": feedback.session_id,
        "category": feedback.category,
        "origin": meta.get("origin", "search"),
        "kind": meta.get("kind", "interpretation"),
        "created_at": feedback.created_at,
        "expires_at": feedback.created_at + timedelta(days=settings.ai_feedback_retention_days),
        "version": meta.get("version", 0),
        "state": meta.get("state", "LEGACY"),
        "share_for_review": meta.get("share_for_review", False),
        "evidence_available": available,
        "comment": feedback.comment if available else None,
        "interpretation": {k: v for k, v in feedback.interpretation_json.items() if k != KEY}
        if available and not assistant
        else None,
        "proposed_correction": meta.get("proposed_correction") if available else None,
        "corrected_request": meta.get("corrected_request") if available else None,
        "search_event_id": meta.get("search_event_id") if available else None,
        "source_versions": meta.get("source_versions", [])[:200] if available else [],
        "source_count": len(meta.get("source_versions", [])) if available else 0,
        "sources_truncated": available and len(meta.get("source_versions", [])) > 200,
        "correction_versions": meta.get("correction_versions", []) if available else [],
        "expected_tool": meta.get("expected_tool") if available else None,
        "correction_sources": meta.get("correction_sources", []) if available else [],
        "assistant": details,
        "review": meta.get("review") if available else None,
    }


def validate_interpretations(db, principal, feedback):
    """Reject corrupted records and verify every UUID-bearing request afresh."""
    meta = envelope(feedback)
    try:
        original = SearchRequest.model_validate(
            {k: v for k, v in feedback.interpretation_json.items() if k != KEY}
        )
        correction = SearchRequest.model_validate(meta["corrected_request"])
        request_versions(db, principal, original)
        request_versions(db, principal, correction)
    except (ValidationError, KeyError, TypeError, ValueError):
        raise HTTPException(409, "Candidate interpretation is invalid") from None
