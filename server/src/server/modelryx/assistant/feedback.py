"""Provenance and candidate corrections for retained assistant exchanges.

Feedback shares the existing search-feedback storage and review lifecycle. It
never executes an expected tool or copies original conversation text to storage.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError
from sqlalchemy import String, cast, delete, exists, select

from modelryx.assistant.models import StrictModel
from modelryx.assistant.tools import where_used_checks_available
from modelryx.engineering_search.feedback import (
    create_candidate,
    digest,
    envelope,
    source_version,
)
from modelryx.engineering_search.models import SearchFeedbackRequest, SearchRequest
from modelryx.models import AiConversation, AiMessage, AiSearchSession, AiToolExecution

MAX_SOURCES = 200
MAX_TRACES = 100


class FeedbackSource(StrictModel):
    item_id: uuid.UUID
    revision_id: uuid.UUID


class ExpectedTool(StrictModel):
    name: Literal["search_items", "get_item_revision", "get_where_used"]
    arguments: dict


class AssistantFeedbackRequest(StrictModel):
    kind: Literal["answer", "tool_choice", "missing_evidence"] = "answer"
    comment: str | None = Field(default=None, max_length=1000)
    proposed_correction: str | None = Field(default=None, max_length=2000)
    expected_tool: ExpectedTool | None = None
    correction_sources: list[FeedbackSource] = Field(default_factory=list, max_length=20)
    share_for_review: bool = False
    client_feedback_id: uuid.UUID | None = None


def _traces(db, message_id):
    return list(
        db.scalars(
            select(AiToolExecution)
            .where(AiToolExecution.message_id == message_id)
            .order_by(AiToolExecution.created_at, AiToolExecution.id)
            .limit(MAX_TRACES + 1)
        )
    )


def exchange_digest(message, question, traces):
    return digest(
        {
            "id": message.id,
            "content": message.content,
            "context": message.context_snapshot_json,
            "response": {
                k: v for k, v in message.response_json.items() if k != "feedback_provenance"
            },
            "question_id": question.id,
            "question": question.content,
            "question_context": question.context_snapshot_json,
            "tools": [
                {
                    "id": row.id,
                    "name": row.tool_name,
                    "status": row.status,
                    "arguments": row.arguments_json,
                    "result": row.result_summary_json,
                }
                for row in traces
            ],
        }
    )


def seal_exchange(
    db, principal, message, question, *, source_versions=None, source_limit=MAX_SOURCES
) -> None:
    """Capture fingerprints when generating the answer, never retrospectively."""
    pointers = list(message.response_json.get("references", []))
    pointers.extend(
        value
        for key, value in (message.context_snapshot_json or {}).items()
        if key in {"item", "assembly"} and value
    )
    traces = _traces(db, message.id)
    provenance = {"schema": 1, "available": False}
    provided = (
        {(v["item_id"], v["revision_id"]) for v in source_versions}
        if source_versions is not None
        else None
    )
    covered = provided is None or all(
        (p.get("item_id"), p.get("revision_id")) in provided for p in pointers
    )
    if (
        len(pointers) <= MAX_SOURCES
        and len(traces) <= MAX_TRACES
        and (source_versions is None or len(source_versions) <= source_limit)
        and covered
    ):
        try:
            versions = (
                source_versions
                if source_versions is not None
                else [
                    source_version(db, principal, p["item_id"], p.get("revision_id"))
                    for p in pointers
                ]
            )
            provenance = {
                "schema": 1,
                "available": True,
                "request_message_id": str(question.id),
                "exchange_sha256": exchange_digest(message, question, traces),
                "source_versions": list(
                    {(v["item_id"], v["revision_id"]): v for v in versions}.values()
                ),
            }
        except (HTTPException, KeyError, TypeError, ValueError):
            # Feedback qualification must not break an otherwise valid answer.
            pass
    message.response_json = {**message.response_json, "feedback_provenance": provenance}


def _origin(db, metadata, settings):
    try:
        message = db.get(AiMessage, uuid.UUID(metadata["assistant_message_id"]))
        conversation = db.get(AiConversation, uuid.UUID(metadata["assistant_conversation_id"]))
        if (
            message is None
            or conversation is None
            or message.role != "assistant"
            or message.conversation_id != conversation.id
            or conversation.updated_at
            < datetime.now(UTC) - timedelta(days=settings.ai_assistant_retention_days)
        ):
            return None
        provenance = message.response_json.get("feedback_provenance", {})
        if provenance.get("schema") != 1 or not provenance.get("available"):
            return None
        question = db.get(AiMessage, uuid.UUID(provenance["request_message_id"]))
        if (
            question is None
            or question.role != "user"
            or question.conversation_id != conversation.id
        ):
            return None
        traces = _traces(db, message.id)
        if (
            len(traces) > MAX_TRACES
            or exchange_digest(message, question, traces) != provenance.get("exchange_sha256")
            or provenance.get("source_versions") != metadata.get("source_versions")
        ):
            return None
        if message.response_json.get("surface") == "global_query":
            evidence = message.response_json.get("query_evidence", {})
            if (
                evidence.get("source_versions") != provenance.get("source_versions")
                or question.context_snapshot_json.get("query_evidence") != evidence
            ):
                return None
        return conversation, message, question, traces
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def origin_available(db, feedback, settings, *, principals=()) -> bool:
    origin = _origin(db, envelope(feedback), settings)
    if not origin or origin[0].created_by != feedback.created_by:
        return False
    checks = origin[1].response_json.get("where_used_checks")
    if checks is not None and (
        not principals
        or not all(where_used_checks_available(db, principal, checks) for principal in principals)
    ):
        return False
    if origin[1].response_json.get("surface") == "global_query":
        from modelryx.assistant.query_feedback import evidence_available

        return bool(principals) and all(
            evidence_available(
                db, principal, origin[1].response_json["query_evidence"], check_sources=False
            )
            for principal in principals
        )
    return True


def origin_details(db, feedback, settings):
    origin = _origin(db, envelope(feedback), settings)
    if not origin:
        return None
    _, message, question, traces = origin
    return {
        "message_id": message.id,
        "conversation_id": message.conversation_id,
        "question": question.content[:4000],
        "answer": message.content[:16000],
        "answer_truncated": len(message.content) > 16000,
        "intent": message.response_json.get("intent"),
        "surface": message.response_json.get("surface", "revision_assistant"),
        "references": [
            {
                "item_id": ref["item_id"],
                "revision_id": ref.get("revision_id"),
                "label": str(ref.get("label", "Source"))[:1000],
            }
            for ref in message.response_json.get("references", [])[:MAX_SOURCES]
        ],
        # Arguments/results may contain private source excerpts: show only bounded
        # names and statuses. Their digests remain bound to the original exchange.
        "tools": [{"name": row.tool_name[:100], "status": row.status} for row in traces],
    }


def correction_metadata(db, principal, kind, expected_tool, sources):
    from modelryx.assistant.tools import RevisionArguments, SearchArguments, WhereUsedArguments
    from modelryx.engineering_search.feedback import request_versions

    versions = [source_version(db, principal, ref.item_id, ref.revision_id) for ref in sources]
    tool = None
    if expected_tool is not None:
        if kind != "tool_choice":
            raise HTTPException(422, "Expected tools apply only to tool-choice feedback")
        if len(expected_tool.model_dump_json().encode()) > 16384:
            raise HTTPException(413, "Expected tool arguments exceed 16 KiB")
        try:
            if expected_tool.name in {"get_item_revision", "get_where_used"}:
                schema = (
                    WhereUsedArguments
                    if expected_tool.name == "get_where_used"
                    else RevisionArguments
                )
                arguments = schema.model_validate(expected_tool.arguments)
                versions.append(
                    source_version(db, principal, arguments.item_id, arguments.revision_id)
                )
            else:
                arguments = SearchArguments.model_validate(expected_tool.arguments)
                versions.extend(request_versions(db, principal, arguments.request))
        except ValidationError:
            raise HTTPException(
                422, "Expected tool arguments do not match the tool schema"
            ) from None
        tool = {"name": expected_tool.name, "arguments": arguments.model_dump(mode="json")}
    return {
        "kind": kind,
        "expected_tool": tool,
        "correction_sources": [ref.model_dump(mode="json") for ref in sources],
        "correction_versions": list(
            {(v["item_id"], v["revision_id"]): v for v in versions}.values()
        ),
    }


def validate_candidate(db, principal, feedback):
    meta = envelope(feedback)
    if meta.get("kind") == "tool_choice":
        if not meta.get("expected_tool"):
            raise HTTPException(409, "An expected tool and validated arguments are required")
        try:
            correction_metadata(
                db, principal, "tool_choice", ExpectedTool.model_validate(meta["expected_tool"]), []
            )
        except ValidationError:
            raise HTTPException(409, "Expected tool is invalid") from None
    elif meta.get("kind") in {"answer", "missing_evidence"}:
        if not any(
            v.get("scope") == "revision"
            for v in meta.get("source_versions", []) + meta.get("correction_versions", [])
        ):
            raise HTTPException(409, "Answer corrections require current revision evidence")
    else:
        raise HTTPException(409, "Unsupported assistant feedback kind")


def create_assistant_candidate(db, principal, user, conversation, message, payload, settings):
    # The caller holds the conversation lock so bridge creation, answer generation
    # and conversation deletion cannot race each other.
    provenance = message.response_json.get("feedback_provenance", {})
    metadata = {
        "assistant_message_id": str(message.id),
        "assistant_conversation_id": str(conversation.id),
        "source_versions": provenance.get("source_versions", []),
    }
    if not _origin(db, metadata, settings):
        raise HTTPException(409, "Answer provenance is unavailable; ask the question again")
    checks = message.response_json.get("where_used_checks")
    if checks is not None and not where_used_checks_available(db, principal, checks):
        raise HTTPException(409, "Assembly usage changed; ask the question again")
    if message.response_json.get("surface") == "global_query":
        from modelryx.assistant.query_feedback import evidence_available

        if not evidence_available(db, principal, message.response_json.get("query_evidence", {})):
            raise HTTPException(409, "Answer evidence changed; ask the question again")
    correction = correction_metadata(
        db, principal, payload.kind, payload.expected_tool, payload.correction_sources
    )
    marker = AiSearchSession.history_json[0]
    session = db.scalar(
        select(AiSearchSession)
        .where(
            AiSearchSession.created_by == user.id,
            marker["origin"].as_string() == "assistant_feedback",
            marker["assistant_message_id"].as_string() == str(message.id),
        )
        .with_for_update()
    )
    if session is None:
        request = SearchRequest().model_dump(mode="json")
        session = AiSearchSession(
            created_by=user.id,
            current_request_json=request,
            history_json=[
                {
                    **metadata,
                    "origin": "assistant_feedback",
                    "event_id": str(message.id),
                    "request": request,
                }
            ],
        )
        db.add(session)
        db.flush()
    search_payload = SearchFeedbackRequest(
        category="missing_result" if payload.kind == "missing_evidence" else "other",
        comment=payload.comment,
        proposed_correction=payload.proposed_correction,
        share_for_review=payload.share_for_review,
        search_event_id=message.id,
        client_feedback_id=payload.client_feedback_id,
    )
    return create_candidate(
        db,
        principal,
        user,
        session,
        search_payload,
        extra={**metadata, **correction, "origin": "assistant"},
        submission=payload.model_dump(mode="json"),
    )


def delete_conversation_feedback(db, conversation_ids):
    marker = AiSearchSession.history_json[0]
    db.execute(
        delete(AiSearchSession).where(
            marker["origin"].as_string() == "assistant_feedback",
            marker["assistant_conversation_id"].as_string().in_([str(v) for v in conversation_ids]),
        )
    )


def purge_orphaned_feedback(db, settings):
    marker = AiSearchSession.history_json[0]
    parent = exists(
        select(AiConversation.id).where(
            cast(AiConversation.id, String) == marker["assistant_conversation_id"].as_string(),
            AiConversation.updated_at
            >= datetime.now(UTC) - timedelta(days=settings.ai_assistant_retention_days),
        )
    )
    db.execute(
        delete(AiSearchSession).where(
            marker["origin"].as_string() == "assistant_feedback",
            ~parent,
        )
    )
