"""Knowledge retrieval for Ask Modelryx answers (L1).

The knowledge layer (``modelryx.knowledge``) indexes published engineering knowledge
(procedures, standards, known issues, best practices, change records, engineering documents)
and each revision's canonical record into ``knowledge_sources`` and ``knowledge_chunks``. This
module turns a knowledge search into assistant evidence:

* the ``search_knowledge`` tool, which the model calls for questions about procedures,
  standards, known issues, change reasons and the like;
* automatic grounding, which searches published knowledge (never revision records: the
  structured tools cover those) before the model's first turn and gives the passages that
  share the question's terms to the model as citable evidence.

Every passage is authorized by ``search_knowledge`` (``authorize_source``) and checked again,
with its content hash, before the answer is returned. Passages are untrusted text.
"""

import re
import uuid
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy.orm import Session

from modelryx.assistant.models import AssistantSource
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.knowledge.models import (
    KnowledgeFilter,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    KnowledgeSourceType,
)
from modelryx.knowledge.service import authorize_source, evidence_bundle, search_knowledge
from modelryx.models import KnowledgeSource

# Published knowledge, as opposed to the indexed record of a revision (ITEM_REVISION,
# ASSEMBLY), which the structured tools already read with exact values.
PUBLISHED_SOURCE_TYPES: tuple[KnowledgeSourceType, ...] = (
    "SPECIFICATION",
    "DRAWING",
    "CHANGE_REQUEST",
    "CHANGE_NOTICE",
    "REVISION_NOTE",
    "VALIDATION_REPORT",
    "WORKER_REPORT",
    "ENGINEERING_DOCUMENT",
    "PROCEDURE",
    "STANDARD",
    "MATERIAL_REFERENCE",
    "MODELRYX_DOCUMENTATION",
    "CAD_DOCUMENTATION",
    "KNOWN_ISSUE",
    "BEST_PRACTICE",
)
EXCERPT_CHARS = 800
# Words that never make a passage relevant on their own.
_IGNORED = {
    "a", "about", "all", "an", "and", "any", "are", "can", "could", "did", "do", "does", "for",
    "from", "has", "have", "how", "i", "in", "is", "it", "its", "me", "my", "of", "on", "or",
    "our", "should", "show", "tell", "that", "the", "there", "this", "to", "use", "used", "was",
    "we", "what", "when", "where", "which", "who", "why", "with", "would", "you",
}  # fmt: skip
_WORD = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _terms(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.casefold()) if word not in _IGNORED}


def shares_question_terms(question: str, passage: str) -> bool:
    """A grounding passage must share at least two of the question's terms (or its only one).

    Vector retrieval always returns a nearest neighbour, related or not; this keeps automatic
    grounding to passages that are visibly about the question.
    """
    terms = _terms(question)
    if not terms:
        return False
    found = {term for term in terms if term in _terms(passage)}
    return len(found) >= min(2, len(terms))


@dataclass
class KnowledgeEvidence:
    data: dict
    summary: str
    sources: list[AssistantSource] = field(default_factory=list)
    # (source ID, content hash) of every passage, checked again before the answer is returned.
    versions: list[tuple[uuid.UUID, str]] = field(default_factory=list)


def knowledge_evidence(
    db: Session,
    principal: Principal,
    settings: Settings,
    query: str,
    *,
    source_types: list[KnowledgeSourceType] | None = None,
    item_id: uuid.UUID | None = None,
    limit: int = 5,
    grounding: bool = False,
) -> KnowledgeEvidence | None:
    """Search the knowledge layer and shape the passages as assistant evidence.

    With ``grounding`` only published knowledge that shares the question's terms is kept, and
    ``None`` is returned when nothing qualifies, so no evidence is added for it.
    """
    request = KnowledgeSearchRequest(
        query=query[:4000],
        filters=KnowledgeFilter(
            source_types=list(source_types or (PUBLISHED_SOURCE_TYPES if grounding else [])),
            item_ids=[item_id] if item_id else [],
        ),
        limit=limit,
    )
    response = search_knowledge(db, principal, settings, request)
    if grounding:
        kept = [
            row
            for row in response.results
            if shares_question_terms(query, f"{row.title}\n{row.snippet}")
        ]
        if not kept:
            return None
        response = KnowledgeSearchResponse(
            results=kept, total=len(kept), parser=response.parser, warnings=response.warnings
        )
    bundle = evidence_bundle(query, response)
    hashes = {
        source.id: source.content_hash
        for source in db.query(KnowledgeSource).filter(
            KnowledgeSource.id.in_({row.source_id for row in response.results})
        )
    }
    passages, sources = [], []
    for row in response.results:
        location = row.location.model_dump(exclude_none=True)
        passages.append(
            {
                "source_id": str(row.source_id),
                "chunk_id": str(row.chunk_id),
                "source_type": row.source_type,
                "title": row.title[:300],
                **location,
                "lifecycle_state": row.lifecycle_state,
                "authority_rank": row.authority_rank,
                **(
                    {"item_number": row.metadata["item_number"]}
                    if row.metadata.get("item_number")
                    else {}
                ),
                **(
                    {"revision_code": row.metadata["revision_code"]}
                    if row.metadata.get("revision_code")
                    else {}
                ),
                "excerpt": row.snippet[:EXCERPT_CHARS],
                "excerpt_truncated": len(row.snippet) > EXCERPT_CHARS,
            }
        )
        sources.append(
            AssistantSource(
                source_id=row.source_id,
                chunk_id=row.chunk_id,
                source_type=row.source_type,
                title=row.title[:512],
                section=row.location.section[:255] if row.location.section else None,
                page=row.location.page,
                lifecycle_state=row.lifecycle_state,
                item_id=row.item_id,
                revision_id=row.revision_id,
            )
        )
    # Retrieval problems are always reported; "no recorded change reason" and similar
    # observations only for an explicit search, not for automatic grounding.
    warnings = list(response.warnings) if grounding else list(bundle.warnings)
    summary = f"Knowledge search returned {len(passages)} passage(s)." + (
        " "
        + "; ".join(
            f"{row['title']}" + (f" ({row['section']})" if row.get("section") else "")
            for row in passages
        )
        if passages
        else ""
    )
    return KnowledgeEvidence(
        data={
            "passages": passages,
            "returned": len(passages),
            "evidence_quality": bundle.evidence_quality,
            "automatic": grounding,
            "truncated": False,
            "warnings": warnings,
        },
        summary=summary,
        sources=sources,
        versions=[(row.source_id, hashes[row.source_id]) for row in response.results],
    )


def verify_knowledge(
    db: Session, principal: Principal, versions: list[tuple[uuid.UUID, str]]
) -> None:
    """Raise 409 when a cited passage changed, was withdrawn, went stale or became unreadable."""
    for source_id, content_hash in versions:
        source = db.get(KnowledgeSource, source_id)
        if (
            source is None
            or source.status != "ACTIVE"
            or source.is_stale
            or source.content_hash != content_hash
            or not authorize_source(db, principal, source)
        ):
            raise HTTPException(409, "Knowledge sources changed; retry the question")
