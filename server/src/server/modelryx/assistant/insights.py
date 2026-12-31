"""Proactive insights for a revision (L3): what Modelryx noticed after the upload.

Five checks, each from recorded data only, each re-authorized for the person asking:

* **Likely duplicate**: the duplicate check that runs after processing classified a readable
  existing revision as an exact file, engineering or likely duplicate, and nobody has
  recorded a decision on that check yet.
* **Missing material**: a part whose current, up-to-date metadata has no material, so mass,
  material search and similarity cannot use it.
* **Differs from similar parts**: among readable parts with a similar shape and size
  (``find_similar_shapes``) with complete feature extraction, at least three agree on a
  feature count or a material and this part does not. Agreement needs three quarters of them.
* **Standard part exists**: the library has a preferred or approved part with the same sizes,
  or one that a CAD system calls by this part's name (``services/standard_reuse.py``).
* **Restricted or obsolete**: this part, or an assembly component at any level, is a
  restricted or obsolete standard part; a preferred alternative is named when one fits
  (``services/standard_usage.py``).

An insight is a prompt to look, not a verdict: the message says what was compared.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.access import can_read_revision
from modelryx.core.auth import Principal
from modelryx.metadata.reading import section_status
from modelryx.models import (
    DuplicateCandidate,
    DuplicateCheck,
    DuplicateFeedback,
    Item,
    ItemClassification,
    MetadataExtraction,
    Revision,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.standard_reuse import find_standard_parts_to_reuse
from modelryx.services.standard_usage import (
    AVOIDED_STATUSES,
    STATUS_WORDS,
    avoided_parts,
    component_revision_ids,
)

from .shape_similarity import find_similar_shapes

Severity = Literal["warning", "info"]
DUPLICATE_CLASSES = {
    "exact_file_duplicate": "an exact copy of the file",
    "engineering_duplicate": "an engineering duplicate",
    "likely_duplicate": "a likely duplicate",
}
COMPARED_FEATURES = ("hole", "thread", "fillet", "chamfer", "pocket", "pattern")
MIN_PEERS = 3
AGREEMENT = 0.75
PEER_SCORE = 0.85
MAX_PEERS = 10


@dataclass
class Insight:
    code: str
    severity: Severity
    title: str
    message: str
    # A library part without a CAD file has no revision.
    related: list[tuple[Item, Revision | None]] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    def data(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "title": self.title,
            "message": self.message,
            "related": [
                {
                    "item_id": str(item.id),
                    "revision_id": str(revision.id) if revision else None,
                    "item_number": item.part_number,
                    "revision_code": revision.revision_code if revision else None,
                }
                for item, revision in self.related
            ],
            "evidence": self.evidence,
        }


@dataclass
class InsightReport:
    item: Item
    revision: Revision
    insights: list[Insight] = field(default_factory=list)
    checks: dict[str, str] = field(default_factory=dict)

    def data(self) -> dict:
        return {
            "item_id": str(self.item.id),
            "revision_id": str(self.revision.id),
            "item_number": self.item.part_number,
            "revision_code": self.revision.revision_code,
            "insights": [insight.data() for insight in self.insights],
            "checks": self.checks,
        }


def _current_extraction(db: Session, revision: Revision) -> MetadataExtraction | None:
    if not revision.current_metadata_extraction_id:
        return None
    extraction = db.get(MetadataExtraction, revision.current_metadata_extraction_id)
    if extraction is None or extraction.status not in {"READY", "PARTIAL"}:
        return None
    if extraction.snapshot_id is not None and extraction.snapshot_id != latest_content_snapshot_id(
        db, revision.id
    ):
        return None
    return extraction


def _material(extraction: MetadataExtraction | None) -> str | None:
    value = (extraction.material or "").strip() if extraction is not None else ""
    return value or None


def _features_complete(extraction: MetadataExtraction | None) -> bool:
    return (
        extraction is not None
        and section_status(extraction.metadata_json or {}, "features") == "complete"
    )


def _duplicates(db: Session, principal: Principal, report: InsightReport) -> None:
    check = db.scalar(
        select(DuplicateCheck)
        .where(DuplicateCheck.source_revision_id == report.revision.id)
        .order_by(DuplicateCheck.created_at.desc(), DuplicateCheck.id.desc())
    )
    if check is None or check.status != "COMPLETED":
        report.checks["duplicates"] = "not_checked"
        return
    if db.scalar(
        select(DuplicateFeedback.id).where(DuplicateFeedback.duplicate_check_id == check.id)
    ):
        report.checks["duplicates"] = "reviewed"
        return
    report.checks["duplicates"] = "checked"
    rows = db.execute(
        select(DuplicateCandidate, Revision, Item)
        .join(Revision, Revision.id == DuplicateCandidate.candidate_revision_id)
        .join(Item, Item.id == Revision.part_id)
        .where(
            DuplicateCandidate.duplicate_check_id == check.id,
            DuplicateCandidate.classification.in_(DUPLICATE_CLASSES),
            Item.status == "ACTIVE",
        )
    ).all()
    readable = [
        (candidate, revision, item)
        for candidate, revision, item in rows
        if revision.id != report.revision.id and can_read_revision(db, revision, principal, item)
    ]
    if not readable:
        return
    order = list(DUPLICATE_CLASSES)
    readable.sort(
        key=lambda row: (
            order.index(row[0].classification),
            -float((row[0].score_breakdown_json or {}).get("combined") or 0),
        )
    )
    candidate, revision, item = readable[0]
    score = float((candidate.score_breakdown_json or {}).get("combined") or 0)
    others = len(readable) - 1
    report.insights.append(
        Insight(
            code="LIKELY_DUPLICATE",
            severity="warning",
            title="This may duplicate an existing item",
            message=(
                f"The duplicate check found {item.part_number} revision {revision.revision_code} "
                f"({item.name}) to be {DUPLICATE_CLASSES[candidate.classification]}"
                + (f", {score:.0%} similar" if score else "")
                + (f", and {others} more" if others else "")
                + ". Review it and record a decision (use the existing item, or not a duplicate)."
            ),
            related=[(item, revision) for _, revision, item in readable[:5]],
            evidence={
                "duplicate_check_id": str(check.id),
                "classification": candidate.classification,
                "score": score,
                "reasons": (candidate.reasons_json or [])[:5],
            },
        )
    )


def _missing_material(report: InsightReport, extraction: MetadataExtraction | None) -> None:
    if report.item.part_type != "PART" or extraction is None:
        report.checks["material"] = "not_checked"
        return
    report.checks["material"] = "checked"
    if _material(extraction) is None:
        report.insights.append(
            Insight(
                code="MISSING_MATERIAL",
                severity="warning",
                title="No material is recorded",
                message=(
                    "The CAD data has no material, so mass, material searches and similar-part "
                    "comparisons cannot use this part. Assign a material in the CAD model and "
                    "check the file in again."
                ),
            )
        )


def _similar_parts(
    db: Session, principal: Principal, report: InsightReport, extraction: MetadataExtraction | None
) -> None:
    if report.item.part_type != "PART" or extraction is None:
        report.checks["similar_parts"] = "not_checked"
        return
    search = find_similar_shapes(
        db, principal, report.item, report.revision, limit=MAX_PEERS, similar_size=True
    )
    if search.unavailable_reason:
        report.checks["similar_parts"] = "not_checked"
        return
    peers = []
    for match in search.matches:
        if match.score < PEER_SCORE:
            continue
        peer = _current_extraction(db, match.revision)
        if peer is not None:
            peers.append((match, peer))
    if len(peers) < MIN_PEERS:
        report.checks["similar_parts"] = "too_few_similar_parts"
        return
    report.checks["similar_parts"] = "checked"
    related = [(match.item, match.revision) for match, _ in peers]

    if _features_complete(extraction):
        with_features = [(match, peer) for match, peer in peers if _features_complete(peer)]
        if len(with_features) >= MIN_PEERS:
            for feature in COMPARED_FEATURES:
                own = getattr(extraction, f"{feature}_count", None)
                counts = [getattr(peer, f"{feature}_count", None) for _, peer in with_features]
                counts = [count for count in counts if count is not None]
                if own is None or len(counts) < MIN_PEERS:
                    continue
                common, agreeing = Counter(counts).most_common(1)[0]
                if agreeing / len(counts) < AGREEMENT or own == common:
                    continue
                report.insights.append(
                    Insight(
                        code="FEATURE_MISMATCH",
                        severity="info",
                        title=f"{feature.capitalize()} count differs from similar parts",
                        message=(
                            f"{agreeing} of {len(counts)} parts with a similar shape and size "
                            f"have {common} {feature}(s); this one has {own}. Check whether a "
                            f"{feature} is missing or extra."
                        ),
                        related=[
                            (match.item, match.revision)
                            for match, peer in with_features
                            if getattr(peer, f"{feature}_count", None) == common
                        ][:5],
                        evidence={"feature": feature, "this_part": own, "common": common},
                    )
                )

    own_material = _material(extraction)
    materials = [_material(peer) for _, peer in peers]
    materials = [value for value in materials if value]
    if own_material and len(materials) >= MIN_PEERS:
        normalized = Counter(value.casefold() for value in materials)
        common, agreeing = normalized.most_common(1)[0]
        if agreeing / len(materials) >= AGREEMENT and own_material.casefold() != common:
            shown = next(value for value in materials if value.casefold() == common)
            report.insights.append(
                Insight(
                    code="MATERIAL_MISMATCH",
                    severity="info",
                    title="Material differs from similar parts",
                    message=(
                        f"{agreeing} of {len(materials)} parts with a similar shape and size are "
                        f"made of {shown}; this one is {own_material}. Check that the material "
                        "is intended."
                    ),
                    related=related[:5],
                    evidence={"this_part": own_material, "common": shown},
                )
            )


def _standard_parts(db: Session, principal: Principal, report: InsightReport) -> None:
    found = find_standard_parts_to_reuse(db, principal, report.item, report.revision)
    report.checks["standard_parts"] = found.state
    if not found.matches:
        return
    best = found.matches[0]
    others = len(found.matches) - 1
    report.insights.append(
        Insight(
            code="STANDARD_PART_EXISTS",
            severity="info",
            title="A standard part may already exist",
            message=(
                best.described
                + (f" {others} more may fit." if others else "")
                + " Use it instead of a new part if it fits."
            ),
            related=[(match.item, match.revision) for match in found.matches],
            evidence={
                "standard_status": best.status,
                "cad_name": best.cad_name,
                "same": best.same,
                "different": best.different,
                "unknown": best.unknown,
            },
        )
    )


def _avoided_standard_parts(db: Session, principal: Principal, report: InsightReport) -> None:
    """This part, or components of this assembly, are restricted or obsolete standard parts."""
    own = db.get(ItemClassification, report.item.id)
    if own is not None and own.standard_status in AVOIDED_STATUSES:
        found = avoided_parts(db, principal, [report.revision.id])
        part = found.parts[0] if found.parts else None
        word = STATUS_WORDS[own.standard_status]
        message = (
            "Do not use it in new designs."
            if own.standard_status == "OBSOLETE"
            else "Use it only with a reviewer's agreement."
        )
        if part is not None and part.alternative is not None:
            message += f" Instead: {part.alternative.described}"
        report.insights.append(
            Insight(
                code="STANDARD_PART_AVOIDED",
                severity="warning",
                title=f"This is {'an' if word == 'obsolete' else 'a'} {word} standard part",
                message=message,
                related=[(part.alternative.item, part.alternative.revision)]
                if part is not None
                and part.alternative is not None
                and part.alternative.revision is not None
                else [],
                evidence={"standard_status": own.standard_status},
            )
        )
    if report.item.part_type != "ASSEMBLY":
        report.checks["avoided_components"] = "not_checked"
        return
    ids, truncated = component_revision_ids(db, report.revision)
    found = avoided_parts(db, principal, ids)
    report.checks["avoided_components"] = "partial" if truncated else "checked"
    total = len(found.parts) + found.hidden_count
    if not total:
        return
    lines = []
    for part in found.parts[:10]:
        line = f"{part.item.part_number} ({part.item.name}) is {STATUS_WORDS[part.status]}"
        if part.alternative is not None:
            line += f"; use {part.alternative.item.part_number} ({part.alternative.item.name})"
        lines.append(line + ".")
    if found.hidden_count:
        lines.append(f"{found.hidden_count} more in projects you cannot open.")
    noun = "component is a" if total == 1 else "components are"
    report.insights.append(
        Insight(
            code="AVOIDED_STANDARD_COMPONENTS",
            severity="warning",
            title=f"{total} {noun} restricted or obsolete standard part{'s' if total > 1 else ''}",
            message=" ".join(lines),
            related=[(part.item, part.revision) for part in found.parts[:10]]
            + [
                (part.alternative.item, part.alternative.revision)
                for part in found.parts[:10]
                if part.alternative is not None and part.alternative.revision is not None
            ],
            evidence={
                "parts": [part.data() for part in found.parts[:20]],
                "hidden_count": found.hidden_count,
                "truncated": truncated,
            },
        )
    )


def revision_insights(
    db: Session, principal: Principal, item: Item, revision: Revision
) -> InsightReport:
    """Callers must already have authorized ``revision`` for ``principal``."""
    report = InsightReport(item=item, revision=revision)
    extraction = _current_extraction(db, revision)
    _duplicates(db, principal, report)
    _standard_parts(db, principal, report)
    _avoided_standard_parts(db, principal, report)
    _missing_material(report, extraction)
    _similar_parts(db, principal, report, extraction)
    order = {"warning": 0, "info": 1}
    report.insights.sort(key=lambda insight: order[insight.severity])
    return report


def render_insights(report: InsightReport) -> str:
    head = f"{report.item.part_number} revision {report.revision.revision_code}"
    if not report.insights:
        checked = [name.replace("_", " ") for name, state in report.checks.items()]
        return (
            f"Nothing stands out for {head}. Checked: "
            + ", ".join(
                f"{name} ({state.replace('_', ' ')})"
                for name, state in zip(checked, report.checks.values(), strict=True)
            )
            + "."
        )
    lines = [f"Insights for {head}:"]
    for insight in report.insights:
        lines.append(f"- {insight.title}: {insight.message}")
    lines.append(
        "These compare recorded metadata with other parts; they are prompts to check, not errors."
    )
    return "\n".join(lines)
