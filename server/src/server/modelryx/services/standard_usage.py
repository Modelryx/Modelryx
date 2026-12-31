"""Restricted and obsolete standard parts in use (part classification C4).

A part marked Restricted ("only with a reviewer's agreement") or Obsolete ("do not use in new
designs") can still sit in an assembly. This module finds such parts among an assembly's
components at any level and, for each, a Preferred or Approved part with the same sizes
(``services/standard_reuse.py``). Release warnings and revision insights use it. It warns and
suggests; it never blocks or replaces anything.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.access import can_read_revision
from modelryx.core.auth import Principal
from modelryx.models import BomLine, Item, ItemClassification, Revision, RevisionContentSnapshot
from modelryx.services.artifact_content import latest_content_snapshot_id

AVOIDED_STATUSES = ("RESTRICTED", "OBSOLETE")
STATUS_WORDS = {"RESTRICTED": "restricted", "OBSOLETE": "obsolete"}
MAX_COMPONENTS = 2000
MAX_ALTERNATIVE_LOOKUPS = 20


@dataclass
class AvoidedPart:
    item: Item
    revision: Revision
    status: str
    alternative: object | None = None  # a standard_reuse.ReuseMatch

    def data(self) -> dict:
        alternative = None
        if self.alternative is not None:
            match = self.alternative
            alternative = {
                "item_id": str(match.item.id),
                "item_number": match.item.part_number,
                "item_name": match.item.name,
                "revision_id": str(match.revision.id) if match.revision else None,
                "standard_status": match.status,
                "described": match.described,
            }
        return {
            "item_id": str(self.item.id),
            "item_number": self.item.part_number,
            "item_name": self.item.name,
            "revision_id": str(self.revision.id),
            "revision_code": self.revision.revision_code,
            "standard_status": self.status,
            "alternative": alternative,
        }


@dataclass
class AvoidedReport:
    parts: list[AvoidedPart] = field(default_factory=list)
    # Restricted or obsolete components in projects the reader cannot open.
    hidden_count: int = 0
    # True when the assembly had more components than were looked at.
    truncated: bool = False


def component_revision_ids(
    db: Session, revision: Revision, limit: int = MAX_COMPONENTS
) -> tuple[set[uuid.UUID], bool]:
    """Revisions used by ``revision``'s latest BOM, at any level, and whether ``limit`` cut it."""
    from modelryx.services.release_evidence import bom_view_at_snapshot

    found: set[uuid.UUID] = set()
    frontier = [revision.id]
    seen = {revision.id}
    while frontier:
        current = frontier.pop()
        snapshot_id = latest_content_snapshot_id(db, current)
        snapshot = db.get(RevisionContentSnapshot, snapshot_id) if snapshot_id else None
        view = bom_view_at_snapshot(db, snapshot) if snapshot else None
        if view is None:
            continue
        for child_id in db.scalars(
            select(BomLine.child_revision_id).where(BomLine.bom_view_revision_id == view.id)
        ):
            if child_id in seen:
                continue
            if len(found) >= limit:
                return found, True
            seen.add(child_id)
            found.add(child_id)
            frontier.append(child_id)
    return found, False


def avoided_parts(
    db: Session,
    principal: Principal,
    revision_ids: Iterable[uuid.UUID | str],
    *,
    with_alternatives: bool = True,
) -> AvoidedReport:
    """Restricted and obsolete parts among ``revision_ids``, most serious first."""
    from modelryx.services.standard_reuse import find_standard_parts_to_reuse

    ids = {uuid.UUID(str(value)) for value in revision_ids}
    report = AvoidedReport()
    if not ids:
        return report
    rows = db.execute(
        select(Revision, Item, ItemClassification.standard_status)
        .join(Item, Item.id == Revision.part_id)
        .join(ItemClassification, ItemClassification.item_id == Item.id)
        .where(Revision.id.in_(ids), ItemClassification.standard_status.in_(AVOIDED_STATUSES))
        .order_by(ItemClassification.standard_status, Item.part_number)  # Obsolete first
    )
    lookups = 0
    for revision, item, status in rows:
        if not can_read_revision(db, revision, principal, item):
            report.hidden_count += 1
            continue
        part = AvoidedPart(item, revision, status)
        if with_alternatives and lookups < MAX_ALTERNATIVE_LOOKUPS:
            lookups += 1
            matches = find_standard_parts_to_reuse(db, principal, item, revision).matches
            part.alternative = matches[0] if matches else None
        report.parts.append(part)
    return report


def avoided_count(db: Session, revision_ids: Iterable[uuid.UUID | str]) -> int:
    """How many restricted or obsolete parts are among ``revision_ids`` (for audit records)."""
    ids = {uuid.UUID(str(value)) for value in revision_ids}
    if not ids:
        return 0
    return len(
        db.scalars(
            select(Revision.id)
            .join(ItemClassification, ItemClassification.item_id == Revision.part_id)
            .where(Revision.id.in_(ids), ItemClassification.standard_status.in_(AVOIDED_STATUSES))
        ).all()
    )
