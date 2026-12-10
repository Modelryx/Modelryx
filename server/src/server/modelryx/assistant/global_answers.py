"""Answers for questions asked with no part open (AI-05).

The Ask Modelryx page used to offer two modes beside the assistant: an assembly impact check
and a question over indexed revision text. Both now run inside the assistant conversation so
every page has one entry point. The handlers reuse the same authorized evidence tools as the
legacy ``/api/v1/ai/query`` endpoint, which stays available for API clients.
"""

import re

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import WhereUsedScope
from modelryx.api.items import readable_item_revision
from modelryx.assistant.assembly_impact import (
    assembly_impact_coverage,
    describe_assembly_impact,
    group_assembly_impact,
)
from modelryx.assistant.knowledge import knowledge_evidence
from modelryx.assistant.models import (
    AssistantAction,
    AssistantAssemblyImpact,
    AssistantContext,
    AssistantReference,
)
from modelryx.assistant.service import ToolResult
from modelryx.assistant.suggestions import is_change_request, suggest_phrasings
from modelryx.assistant.tool_loop import ToolRun
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.models import Item
from modelryx.services.ai import AiGateway, retrieve

_TOKEN_EDGES = ".,;:!?()[]{}<>\"'`"
# Provider failures that degrade to the deterministic list instead of failing the request.
_DEGRADED_STATUSES = frozenset({413, 429, 502, 503})


def assembly_impact_available(settings: Settings, gateway: AiGateway) -> bool:
    """Description-based impact search needs a search round and a where-used round."""
    return (
        settings.ai_tool_calling_enabled
        and gateway.chat_enabled
        and settings.ai_tool_max_rounds >= 2
        and settings.ai_tool_max_calls >= 2
    )


def exact_part_number(db: Session, message: str) -> str | None:
    """Return the one part number named verbatim in the question, if any.

    Only tokens that look like identifiers (contain a digit, dash or underscore) are tried, so
    ordinary words never match. The lookup that follows applies access checks; an item the
    caller cannot read gives the same answer as one that does not exist.
    """
    candidates = {token.strip(_TOKEN_EDGES) for token in message.split()}
    candidates = {
        token
        for token in candidates
        if 1 <= len(token) <= 100 and re.search(r"[0-9_-]", token)
    }
    if not candidates:
        return None
    matches = set(
        db.scalars(
            select(Item.part_number).where(
                func.lower(Item.part_number).in_({token.casefold() for token in candidates}),
                Item.status == "ACTIVE",
            )
        )
    )
    return matches.pop() if len(matches) == 1 else None


def assembly_impact_result(run: ToolRun, scope: WhereUsedScope) -> ToolResult:
    """Present a where-used run as grouped usage per searched revision."""
    coverage = assembly_impact_coverage(run)
    matches = group_assembly_impact(run)
    references: dict[tuple, AssistantReference] = {}
    for _, result in run.evidence:
        for ref in result.references:
            references.setdefault((ref.item_id, ref.revision_id), ref)
    actions = {
        (action.item_id, action.revision_id): action
        for _, result in run.evidence
        for action in result.actions
    }
    for ref in references.values():
        if ref.revision_id is not None:
            actions.setdefault(
                (ref.item_id, ref.revision_id),
                AssistantAction(
                    type="OPEN_REVISION", item_id=ref.item_id, revision_id=ref.revision_id
                ),
            )
    return ToolResult(
        describe_assembly_impact(matches, scope, unverified=coverage.status == "unverified"),
        list(references.values()),
        list(actions.values()),
        {"scope": scope, "coverage": coverage.model_dump(mode="json")},
        assembly_impact=AssistantAssemblyImpact(scope=scope, coverage=coverage, matches=matches),
    )


def document_search_result(
    db: Session,
    principal: Principal,
    settings: Settings,
    message: str,
    context: AssistantContext | None = None,
) -> tuple[ToolResult, list[str]] | None:
    """Answer a free-text question from indexed revision text, or None when nothing matched."""
    if is_change_request(message):
        return None
    warnings: list[str] = []
    sources = retrieve(db, message, principal, settings, warnings=warnings)
    readable = []
    for source in sources:
        try:
            readable_item_revision(
                db, source.document.item_id, source.document.revision_id, principal
            )
        except HTTPException:
            continue
        readable.append(source)
    # L1: published knowledge (procedures, standards, known issues...) sharing the question's
    # terms is listed beside the indexed revisions.
    try:
        knowledge = knowledge_evidence(
            db,
            principal,
            settings,
            message,
            limit=settings.ai_knowledge_grounding_limit,
            grounding=True,
        )
    except HTTPException:
        knowledge = None
    if not readable and knowledge is None:
        return None
    gateway = AiGateway(settings)
    answer = None
    if readable and gateway.chat_enabled:
        try:
            answer = gateway.answer(message, readable)
        except HTTPException as exc:
            if exc.status_code not in _DEGRADED_STATUSES:
                raise
            warnings.append("AI explanation unavailable. Showing matching indexed items.")
    elif gateway.chat_status == "blocked":
        warnings.append("AI explanations are disabled by deployment policy.")
    references: dict = {}
    lines = []
    for index, source in enumerate(readable, 1):
        document = source.document
        key = document.revision_id
        if key not in references:
            references[key] = AssistantReference(
                type="REVISION",
                item_id=document.item_id,
                revision_id=document.revision_id,
                item_number=source.item_number,
                revision_code=source.revision_code,
                label=f"{source.item_number} revision {source.revision_code}",
            )
            lines.append(f"- {source.item_number}, revision {source.revision_code} [S{index}]")
    if answer is None and lines:
        answer = "Matching indexed items:\n" + "\n".join(lines)
    sources = []
    if knowledge is not None:
        knowledge_lines = []
        passages = knowledge.data["passages"]
        for offset, (source, passage) in enumerate(
            zip(knowledge.sources, passages, strict=True), len(readable) + 1
        ):
            label = f"S{offset}"
            sources.append(source.model_copy(update={"evidence_id": label}))
            where = f", {source.section}" if source.section else ""
            draft = " (draft)" if (source.lifecycle_state or "").upper() == "DRAFT" else ""
            excerpt = " ".join(passage["excerpt"].split())
            if len(excerpt) > 300:
                excerpt = excerpt[:297].rstrip() + "..."
            # The recorded text itself, quoted; no model wrote it.
            knowledge_lines.append(f"- {source.title}{where}{draft} [{label}]: \"{excerpt}\"")
        listing = "Matching engineering knowledge:\n" + "\n".join(knowledge_lines)
        answer = f"{answer}\n\n{listing}" if answer else listing
        warnings.extend(knowledge.data["warnings"])
    result = ToolResult(
        answer,
        list(references.values()),
        [
            AssistantAction(type="OPEN_REVISION", item_id=ref.item_id, revision_id=ref.revision_id)
            for ref in references.values()
        ],
        {
            "sources": [
                {
                    "label": f"S{index}",
                    "document_id": str(source.document.id),
                    "revision_id": str(source.document.revision_id),
                    "score": round(source.score, 4),
                }
                for index, source in enumerate(readable, 1)
            ]
        },
        # Indexed matches are broad; also offer the closest supported phrasings.
        suggest_phrasings(message, context),
        sources=sources,
    )
    return result, warnings
