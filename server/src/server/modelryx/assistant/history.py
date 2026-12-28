"""Authorize stored evidence again; conversation ownership is not source access."""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select

from modelryx.api.items import readable_item_revision
from modelryx.assistant.tools import where_used_checks_available
from modelryx.models import AiConversation, Item
from modelryx.services.artifact_content import latest_content_snapshot_id

WITHHELD = "This message is withheld because its source access cannot be verified."


def expire_history(db, settings) -> None:
    from modelryx.assistant.feedback import delete_conversation_feedback

    cutoff = datetime.now(UTC) - timedelta(days=settings.ai_assistant_retention_days)
    expired = list(
        db.scalars(
            select(AiConversation.id)
            .where(AiConversation.updated_at < cutoff)
            .with_for_update(skip_locked=True)
        )
    )
    if expired:
        delete_conversation_feedback(db, expired)
        db.execute(delete(AiConversation).where(AiConversation.id.in_(expired)))


def visible_message(db, principal, message) -> bool:
    pointers = []
    context = message.context_snapshot_json or {}
    for key in ("item", "assembly"):
        if context.get(key):
            pointers.append(context[key])
    response = message.response_json or {}
    if "where_used_checks" in response and not where_used_checks_available(
        db, principal, response["where_used_checks"]
    ):
        return False
    query_evidence = context.get("query_evidence")
    if response.get("surface") == "global_query":
        query_evidence = response.get("query_evidence")
    if query_evidence is not None:
        from modelryx.assistant.query_feedback import evidence_available

        if not evidence_available(db, principal, query_evidence):
            return False
    provenance = response.get("feedback_provenance", {})
    if provenance.get("available"):
        from modelryx.engineering_search.feedback import versions_available

        if not versions_available(db, principal, provenance.get("source_versions", [])):
            return False
    if message.role == "assistant":
        references = response.get("references")
        # Old/untraceable answers cannot establish which engineering sources they used.
        if not isinstance(references, list):
            return False
        # A new part has no engineering sources, only what this user wrote about it.
        if not references and response.get("intent") != "NEW_PART" and not (
            response.get("surface") == "global_query"
            and provenance.get("available")
            and query_evidence is not None
        ):
            return False
        pointers.extend(references)
    try:
        for pointer in pointers:
            item_id = uuid.UUID(str(pointer["item_id"]))
            item = db.get(Item, item_id)
            if item is None or item.status != "ACTIVE":
                return False
            revision_id = pointer.get("revision_id")
            if not revision_id:
                revision_id = item.current_revision_id if item else None
            if revision_id is None:
                return False
            readable_item_revision(db, item_id, uuid.UUID(str(revision_id)), principal)
        for version in response.get("source_versions", []):
            current = latest_content_snapshot_id(db, uuid.UUID(version["revision_id"]))
            if (str(current) if current else None) != version.get("snapshot_id"):
                return False
    except (HTTPException, KeyError, ValueError, TypeError, AttributeError):
        return False
    return True
