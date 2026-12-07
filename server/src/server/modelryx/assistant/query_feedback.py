"""Opt-in retention of global-query answers using the assistant feedback lifecycle."""

import json
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException

from modelryx.assistant.feature_search import AssemblyFeatureSearch
from modelryx.assistant.feedback import MAX_SOURCES, MAX_TRACES, seal_exchange
from modelryx.assistant.history import expire_history
from modelryx.assistant.models import AssistantAction, AssistantMessageResponse, AssistantReference
from modelryx.assistant.tool_loop import ToolExecution, ToolRun
from modelryx.assistant.tools import where_used_checks_available
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.engineering_search.feedback import digest, source_version, versions_available
from modelryx.engineering_search.feedback_sources import source_versions as batch_sources
from modelryx.models import AiConversation, AiDocument, AiMessage, AiToolExecution

MAX_GRAPH_LINES = 2000
MAX_QUERY_SOURCES = 1000
MAX_QUERY_GRAPH_LINES = 10000
MAX_MANIFEST_BYTES = 512 * 1024
CAPTURE_LIMIT_WARNING = (
    "Feedback retention is unavailable: this answer exceeds evidence capture limits."
)


def _document_version(document):
    return {
        "document_id": str(document.id),
        "fingerprint": digest(
            {
                key: getattr(document, key)
                for key in (
                    "id",
                    "item_id",
                    "revision_id",
                    "chunk_key",
                    "title",
                    "content",
                    "content_sha256",
                    "metadata_json",
                    "indexed_at",
                )
            }
        ),
    }


def _bom_digest(bom, lines):
    def columns(row):
        return {c.key: getattr(row, c.key) for c in row.__table__.columns} if row else None

    return digest(
        [columns(bom), [columns(row) for row in sorted(lines, key=lambda row: str(row.id))]]
    )


def _scope_versions(db, principal, payload):
    if payload.revision_id:
        from modelryx.models import Revision

        revision = db.get(Revision, payload.revision_id)
        if revision is None or (payload.item_id and revision.part_id != payload.item_id):
            raise HTTPException(404, "Query evidence is unavailable")
        return [source_version(db, principal, revision.part_id, revision.id)]
    if payload.item_id:
        return [source_version(db, principal, payload.item_id, item_only=True)]
    return []


def capture_indexed(db, principal, payload, sources):
    if len(sources) > MAX_SOURCES:
        return None
    versions = _scope_versions(db, principal, payload)
    versions.extend(
        batch_sources(
            db,
            [principal],
            [
                {"item_id": row.document.item_id, "revision_id": row.document.revision_id}
                for row in sources
            ],
        )
    )
    return _bounded_manifest(
        {
            "schema": 2,
            "mode": "indexed_documents",
            "source_versions": list(
                {(v["item_id"], v["revision_id"]): v for v in versions}.values()
            ),
            "documents": [_document_version(row.document) for row in sources],
            "boms": [],
        }
    )


def _bounded_manifest(evidence):
    if (
        len(evidence["source_versions"]) > MAX_QUERY_SOURCES
        or len(json.dumps(evidence, separators=(",", ":")).encode()) > MAX_MANIFEST_BYTES
    ):
        return None
    return evidence


def capture_features(db, principal, engine):
    pairs, snapshots, boms = engine.feedback_inputs()
    if (
        len(pairs) > MAX_QUERY_SOURCES
        or sum(len(lines) for _, lines in boms.values()) > MAX_QUERY_GRAPH_LINES
    ):
        return None
    versions = batch_sources(
        db,
        [principal],
        [{"item_id": item.id, "revision_id": revision.id} for item, revision in pairs],
    )
    for version in versions:
        revision_id = uuid.UUID(version["revision_id"])
        if revision_id in snapshots:
            original = snapshots[revision_id]
            if version["snapshot_id"] != (str(original) if original else None):
                raise HTTPException(409, "Engineering evidence changed; ask the question again")
    return _bounded_manifest(
        {
            "schema": 2,
            "mode": "feature_discovery",
            "source_versions": versions,
            "documents": [],
            "boms": [
                {"revision_id": str(revision_id), "fingerprint": _bom_digest(bom, lines)}
                for revision_id, (bom, lines) in boms.items()
            ],
        }
    )


def capture_assembly_impact(db, principal, run: ToolRun):
    if sum(len(result.references) for _, result in run.evidence) > MAX_SOURCES:
        return None
    snapshots = {}
    for _, result in run.evidence:
        for item_id, revision_id, snapshot_id in result.versions:
            previous = snapshots.setdefault((str(item_id), str(revision_id)), snapshot_id)
            if previous != snapshot_id:
                raise HTTPException(409, "Engineering evidence changed; ask the question again")
    versions = batch_sources(
        db,
        [principal],
        [{"item_id": item_id, "revision_id": revision_id} for item_id, revision_id in snapshots],
        fresh=True,
    )
    for version in versions:
        snapshot = snapshots[(version["item_id"], version["revision_id"])]
        if version["snapshot_id"] != (str(snapshot) if snapshot else None):
            raise HTTPException(409, "Engineering evidence changed; ask the question again")
    return _bounded_manifest(
        {
            "schema": 2,
            "mode": "assembly_impact",
            "source_versions": versions,
            "documents": [],
            "boms": [],
            "where_used_checks": [check.stored() for check in run.where_used_checks],
        }
    )


def evidence_available(db, principal, evidence, *, check_sources=True):
    try:
        schema = evidence.get("schema")
        source_limit = MAX_QUERY_SOURCES if schema == 2 else MAX_SOURCES
        line_limit = MAX_QUERY_GRAPH_LINES if schema == 2 else MAX_GRAPH_LINES
        if (
            schema not in {1, 2}
            or evidence.get("mode")
            not in {"indexed_documents", "feature_discovery", "assembly_impact"}
            or len(evidence["source_versions"]) > source_limit
            or len(evidence["documents"]) > MAX_SOURCES
            or len(evidence["boms"]) > source_limit
            or len(json.dumps(evidence, separators=(",", ":")).encode()) > MAX_MANIFEST_BYTES
            or (
                check_sources and not versions_available(db, principal, evidence["source_versions"])
            )
        ):
            return False
        known = {(v["item_id"], v["revision_id"]) for v in evidence["source_versions"]}
        if evidence["mode"] == "assembly_impact":
            checks = evidence["where_used_checks"]
            return (
                schema == 2
                and not evidence["documents"]
                and not evidence["boms"]
                and isinstance(checks, list)
                and len(checks) <= MAX_TRACES
                and all(
                    (check["arguments"]["item_id"], check["arguments"]["revision_id"]) in known
                    for check in checks
                )
                and where_used_checks_available(db, principal, checks)
            )
        revisions = {v["revision_id"] for v in evidence["source_versions"] if v["revision_id"]}
        if any(v["revision_id"] not in revisions for v in evidence["boms"]):
            return False
        for version in evidence["documents"]:
            document = db.get(AiDocument, uuid.UUID(version["document_id"]))
            if (
                document is None
                or (str(document.item_id), str(document.revision_id)) not in known
                or document.metadata_json.get("refreshPending") is True
                or _document_version(document) != version
            ):
                return False
        engine = AssemblyFeatureSearch(db, principal)
        if not engine.preload_feedback_boms(
            evidence["source_versions"],
            [v["revision_id"] for v in evidence["boms"]],
            line_limit=line_limit,
        ):
            return False
        lines_seen = 0
        for version in evidence["boms"]:
            revision_id = uuid.UUID(version["revision_id"])
            bom, lines = engine.bom(revision_id)
            lines_seen += len(lines)
            if lines_seen > line_limit or _bom_digest(bom, lines) != version["fingerprint"]:
                return False
        return True
    except (HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return False


def retain_query(
    db,
    principal,
    settings,
    request,
    payload,
    response,
    evidence,
    *,
    executions: list[ToolExecution] | None = None,
):
    if evidence is None:
        response.warnings.append(CAPTURE_LIMIT_WARNING)
        return response
    # The answer/response already contains copies of the original inputs. Expire
    # ORM caches so a concurrent source/index change cannot be silently resealed.
    db.expire_all()
    if not evidence_available(db, principal, evidence):
        raise HTTPException(409, "Engineering evidence changed; ask the question again")
    expire_history(db, settings)
    user = user_for_principal(db, principal)
    conversation = AiConversation(created_by=user.id, title="Modelryx AI query")
    db.add(conversation)
    db.flush()
    context = {"workspace": {"page": "ai-query"}}
    question = AiMessage(
        conversation_id=conversation.id,
        role="user",
        content=payload.question,
        context_snapshot_json={**context, "query_evidence": evidence},
    )
    db.add(question)
    db.flush()
    message_id = uuid.uuid4()
    assembly_impact = evidence["mode"] == "assembly_impact"
    impact_fields = (
        response.model_dump(
            mode="json",
            include={"assembly_scope", "assembly_impact_coverage", "assembly_impact_matches"},
        )
        if assembly_impact
        else {}
    )
    stored = AssistantMessageResponse(
        conversation_id=conversation.id,
        message_id=message_id,
        answer=response.answer,
        intent="TOOL_ASSISTED" if assembly_impact else "ENGINEERING_SEARCH",
        warnings=list(response.warnings),
        references=[
            AssistantReference(
                type=row.metadata["reference_type"] if assembly_impact else "SEARCH_RESULT",
                item_id=row.item_id,
                revision_id=row.revision_id,
                item_number=row.item_number,
                revision_code=row.revision_code,
                label=f"[{row.label}] {row.item_number}, revision {row.revision_code}",
            )
            for row in response.sources
        ],
        actions=[
            AssistantAction(type="OPEN_REVISION", item_id=row.item_id, revision_id=row.revision_id)
            for row in response.sources
        ],
        trace_id=request.state.request_id,
    )
    message = AiMessage(
        id=message_id,
        conversation_id=conversation.id,
        role="assistant",
        content=response.answer,
        context_snapshot_json=context,
        response_json={
            **stored.model_dump(mode="json"),
            **impact_fields,
            "surface": "global_query",
            "query_evidence": evidence,
        },
    )
    db.add(message)
    db.flush()
    if executions:
        db.add_all(
            [
                AiToolExecution(
                    message_id=message_id,
                    tool_name=execution.name[:100],
                    arguments_json=execution.arguments,
                    status=execution.status,
                    duration_ms=execution.duration_ms,
                    result_summary_json=execution.summary,
                )
                for execution in executions
            ]
        )
        db.flush()
    seal_exchange(
        db,
        principal,
        message,
        question,
        source_versions=evidence["source_versions"],
        source_limit=MAX_QUERY_SOURCES if evidence["schema"] == 2 else MAX_SOURCES,
    )
    if not message.response_json.get("feedback_provenance", {}).get("available"):
        raise HTTPException(409, "Answer evidence is not traceable; ask the question again")
    record_audit(
        db,
        actor_id=user.id,
        action="ai.query.retained",
        entity_type="ai_conversation",
        entity_id=conversation.id,
        request_id=request.state.request_id,
        details={
            "surface": "global_query",
            "mode": evidence["mode"],
            "source_count": len(evidence["source_versions"]),
        },
    )
    conversation.updated_at = datetime.now(UTC)
    db.commit()
    response.conversation_id, response.message_id = conversation.id, message.id
    response.feedback_available = True
    response.retained_until = conversation.updated_at + timedelta(
        days=settings.ai_assistant_retention_days
    )
    return response
