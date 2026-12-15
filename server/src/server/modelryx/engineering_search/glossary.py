"""Organization glossary (L3): company words and abbreviations search should understand.

Two sources:

* **Learned** from search feedback that an independent administrator approved for evaluation.
  When the reviewed correction drops exactly one search word and adds one material, or adds
  replacement words, the pair (word, meaning) is proposed, for example ``ss`` -> ``stainless
  steel`` or ``bkt`` -> ``bracket``. Each proposal counts its supporting feedback. Proposals do
  nothing until an administrator activates them.
* **Manual** entries an administrator adds; they are active at once.

Search applies ACTIVE entries by rewriting whole words of the question to their meaning before
the parser or model reads it, and adds a warning naming each rewrite, so the reading is visible.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.engineering_search.feedback import KEY, envelope
from modelryx.engineering_search.models import AISearchRequest, SearchRequest
from modelryx.models import AiSearchFeedback, GlossaryTerm

TERM_PATTERN = re.compile(r"^[a-z0-9][a-z0-9.\-/ ]{0,38}[a-z0-9.]$|^[a-z0-9]$")
MAX_ACTIVE = 500


@dataclass(frozen=True)
class GlossaryEntry:
    term: str
    meaning: str


@dataclass
class LearnReport:
    examined: int = 0
    proposed: int = 0
    updated: int = 0
    skipped: int = 0


def normalize_term(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().casefold())


def valid_pair(term: str, meaning: str) -> str | None:
    """Return why a (term, meaning) pair is not allowed, or None."""
    if not TERM_PATTERN.match(term):
        return "Use 1-40 letters, digits, spaces, dots, dashes or slashes for the term"
    if not meaning or len(meaning) > 100:
        return "The meaning must be 1-100 characters"
    if term == meaning:
        return "The meaning must differ from the term"
    if re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", meaning):
        return "The meaning must not contain the term itself"
    return None


def active_glossary(db: Session) -> list[GlossaryEntry]:
    rows = db.execute(
        select(GlossaryTerm.term, GlossaryTerm.meaning)
        .where(GlossaryTerm.status == "ACTIVE")
        .order_by(GlossaryTerm.term)
        .limit(MAX_ACTIVE)
    )
    return [GlossaryEntry(term, meaning) for term, meaning in rows]


def apply_glossary(query: str, glossary: list[GlossaryEntry]) -> tuple[str, list[GlossaryEntry]]:
    """Rewrite whole-word glossary terms in ``query``; longest terms win, one pass, no loops."""
    if not glossary:
        return query, []
    by_term = {entry.term: entry for entry in glossary}
    pattern = re.compile(
        r"(?<![\w])("
        + "|".join(re.escape(term) for term in sorted(by_term, key=len, reverse=True))
        + r")(?![\w])",
        re.IGNORECASE,
    )
    applied: dict[str, GlossaryEntry] = {}

    def replace(match: re.Match) -> str:
        entry = by_term[normalize_term(match.group(1))]
        applied[entry.term] = entry
        return entry.meaning

    rewritten = pattern.sub(replace, query)
    return rewritten, list(applied.values())


def glossary_payload(
    payload: AISearchRequest, glossary: list[GlossaryEntry]
) -> tuple[AISearchRequest, list[str]]:
    """The search request with the glossary applied, and a warning per rewrite."""
    rewritten, applied = apply_glossary(payload.query, glossary)
    if not applied:
        return payload, []
    notes = [
        f'Organization glossary: read "{entry.term}" as "{entry.meaning}".' for entry in applied
    ]
    try:
        return payload.model_copy(update={"query": rewritten[:2000]}), notes
    except ValidationError:
        return payload, []


def _material_phrase(request: SearchRequest) -> str | None:
    material = request.filters.material
    if material is None:
        return None
    return normalize_term(material.raw or material.family.replace("_", " "))


def proposal_from_feedback(feedback: AiSearchFeedback) -> GlossaryEntry | None:
    """The (term, meaning) a reviewed search correction teaches, if it teaches exactly one."""
    meta = envelope(feedback)
    if (
        meta.get("state") != "APPROVED_FOR_EVALUATION"
        or meta.get("origin", "search") != "search"
        or not meta.get("corrected_request")
    ):
        return None
    try:
        original = SearchRequest.model_validate(
            {k: v for k, v in feedback.interpretation_json.items() if k != KEY}
        )
        corrected = SearchRequest.model_validate(meta["corrected_request"])
    except (ValidationError, TypeError, ValueError):
        return None
    before = [normalize_term(term) for term in original.text.terms]
    after = [normalize_term(term) for term in corrected.text.terms]
    removed = [term for term in before if term not in after]
    added = [term for term in after if term not in before]
    if len(removed) != 1:
        return None
    material = _material_phrase(corrected)
    material_added = material is not None and material != _material_phrase(original)
    if material_added and not added:
        meaning = material
    elif not material_added and 1 <= len(added) <= 3:
        meaning = " ".join(added)
    else:
        return None
    term = removed[0]
    return None if valid_pair(term, meaning) else GlossaryEntry(term, meaning)


def learn_from_feedback(db: Session, feedback_ids: list[uuid.UUID] | None = None) -> LearnReport:
    """Propose glossary entries from approved search feedback; never activates anything."""
    report = LearnReport()
    meta = AiSearchFeedback.interpretation_json[KEY]
    query = select(AiSearchFeedback).where(meta["state"].as_string() == "APPROVED_FOR_EVALUATION")
    if feedback_ids is not None:
        query = query.where(AiSearchFeedback.id.in_(feedback_ids))
    proposals: dict[GlossaryEntry, set[str]] = {}
    for feedback in db.scalars(query):
        report.examined += 1
        entry = proposal_from_feedback(feedback)
        if entry is None:
            report.skipped += 1
            continue
        proposals.setdefault(entry, set()).add(str(feedback.id))
    now = datetime.now(UTC)
    for entry, ids in proposals.items():
        row = db.scalar(
            select(GlossaryTerm).where(
                GlossaryTerm.term == entry.term, GlossaryTerm.meaning == entry.meaning
            )
        )
        if row is None:
            db.add(
                GlossaryTerm(
                    term=entry.term,
                    meaning=entry.meaning,
                    status="PROPOSED",
                    origin="feedback",
                    support_count=len(ids),
                    source_feedback_ids=sorted(ids),
                    created_at=now,
                    updated_at=now,
                )
            )
            report.proposed += 1
            continue
        merged = sorted(set(row.source_feedback_ids or []) | ids)
        if merged != sorted(row.source_feedback_ids or []):
            row.source_feedback_ids = merged
            row.support_count = len(merged)
            row.updated_at = now
            report.updated += 1
    db.flush()
    return report
