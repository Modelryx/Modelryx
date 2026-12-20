"""Change impact analysis (L2): what a change to one revision would touch.

The analysis is read-only and deterministic. It combines facts the platform already records:

- current assemblies (each assembly's latest revision) that use the revision;
- released assemblies that use the item's production baseline (released where-used);
- open engineering changes (draft or in review) that include the item or an affected assembly;
- pending approval requests on the revision or an affected assembly;
- active checkouts on the item or an affected assembly;
- newer readable revisions of the item.

Every list is bounded and every record is re-authorized with the caller's principal.
Unreadable records are left out without revealing that they exist. Coverage is ``partial``
whenever a traversal limit, truncated list or hidden change could make the picture incomplete.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import find_where_used
from modelryx.api.engineering_changes import _read_targets, can_read_changes
from modelryx.core.access import can_read_revision
from modelryx.core.auth import Principal
from modelryx.models import (
    Checkout,
    EngineeringChange,
    EngineeringChangeRevision,
    Item,
    Revision,
    RevisionApprovalRequest,
    User,
)

MAX_ASSEMBLIES = 12
MAX_CHANGES = 10
MAX_APPROVALS = 10
MAX_CHECKOUTS = 10
MAX_NEWER = 10
DEFAULT_DEPTH = 5
OPEN_CHANGE_STATES = ("DRAFT", "IN_REVIEW")

Coverage = Literal["complete", "partial"]


@dataclass(frozen=True)
class ImpactAssembly:
    item_id: uuid.UUID
    revision_id: uuid.UUID
    item_number: str
    name: str
    revision_code: str
    direct: bool
    depth: int
    total_quantity: int

    @property
    def label(self) -> str:
        return f"{self.item_number} — {self.name}, revision {self.revision_code}"

    def data(self) -> dict:
        return {
            "item_id": str(self.item_id),
            "revision_id": str(self.revision_id),
            "item_number": self.item_number,
            "revision_code": self.revision_code,
            "direct": self.direct,
            "min_depth": self.depth,
            "total_quantity": self.total_quantity,
        }


@dataclass
class ChangeImpact:
    item: Item
    revision: Revision
    depth: int
    current_assemblies: list[ImpactAssembly] = field(default_factory=list)
    current_total: int = 0
    baseline: Revision | None = None
    released_assemblies: list[ImpactAssembly] = field(default_factory=list)
    released_total: int = 0
    open_changes: list[dict] = field(default_factory=list)
    changes_checked: bool = False
    approvals: list[dict] = field(default_factory=list)
    checkouts: list[dict] = field(default_factory=list)
    newer_revisions: list[Revision] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False

    @property
    def coverage(self) -> Coverage:
        return "partial" if self.truncated or not self.changes_checked else "complete"

    @property
    def assemblies(self) -> list[ImpactAssembly]:
        """Affected assemblies, released first, without repeating a revision."""
        seen: set[uuid.UUID] = set()
        result = []
        for row in [*self.released_assemblies, *self.current_assemblies]:
            if row.revision_id not in seen:
                seen.add(row.revision_id)
                result.append(row)
        return result

    def data(self) -> dict:
        return {
            "item_id": str(self.item.id),
            "revision_id": str(self.revision.id),
            "item_number": self.item.part_number,
            "revision_code": self.revision.revision_code,
            "lifecycle_state": self.revision.lifecycle_state,
            "max_depth": self.depth,
            "current_assemblies": [row.data() for row in self.current_assemblies],
            "current_assembly_total": self.current_total,
            "production_baseline": (
                {"revision_id": str(self.baseline.id), "revision_code": self.baseline.revision_code}
                if self.baseline is not None
                else None
            ),
            "released_assemblies": [row.data() for row in self.released_assemblies],
            "released_assembly_total": self.released_total,
            "open_changes": self.open_changes,
            "open_changes_checked": self.changes_checked,
            "pending_approvals": self.approvals,
            "active_checkouts": self.checkouts,
            "newer_revisions": [
                {
                    "revision_id": str(revision.id),
                    "revision_code": revision.revision_code,
                    "lifecycle_state": revision.lifecycle_state,
                }
                for revision in self.newer_revisions
            ],
            "coverage": self.coverage,
            "truncated": self.truncated,
            "warnings": self.warnings,
        }


def _production_baseline(db: Session, principal: Principal, item: Item) -> Revision | None:
    released = db.scalar(
        select(Revision)
        .where(Revision.part_id == item.id, Revision.lifecycle_state == "RELEASED")
        .order_by(Revision.released_at.desc().nulls_last(), Revision.id)
        .limit(1)
    )
    if released is None or not can_read_revision(db, released, principal):
        return None
    return released


def _assemblies(
    db: Session, principal: Principal, revision: Revision, depth: int, scope: str
) -> tuple[list[ImpactAssembly], int, list[str], bool]:
    items, warnings = find_where_used(db, principal, [revision], depth, scope)
    rows = [
        ImpactAssembly(
            item_id=row.parent_part.id,
            revision_id=row.parent_revision.id,
            item_number=row.parent_part.part_number,
            name=row.parent_part.name[:200],
            revision_code=row.parent_revision.revision_code,
            direct=row.direct,
            depth=row.depth,
            total_quantity=row.total_quantity,
        )
        for row in items[:MAX_ASSEMBLIES]
    ]
    truncated = len(items) > len(rows) or any("traversal" in warning for warning in warnings)
    return rows, len(items), list(warnings), truncated


def _can_take_part_in_changes(principal: Principal) -> bool:
    # The same rule as reading changes in the API: administrators see open changes too.
    return can_read_changes(principal)


def _open_changes(
    db: Session, principal: Principal, item_ids: set[uuid.UUID], impact: ChangeImpact
) -> None:
    if not _can_take_part_in_changes(principal):
        impact.warnings.append(
            "Open engineering changes were not checked: designer, reviewer or administrator "
            "role required."
        )
        return
    impact.changes_checked = True
    candidates = db.scalars(
        select(EngineeringChange)
        .join(
            EngineeringChangeRevision,
            EngineeringChangeRevision.change_id == EngineeringChange.id,
        )
        .where(
            EngineeringChangeRevision.item_id.in_(item_ids),
            EngineeringChange.status.in_(OPEN_CHANGE_STATES),
        )
        .distinct()
        .order_by(EngineeringChange.updated_at.desc(), EngineeringChange.id)
        .limit(MAX_CHANGES + 1)
    ).all()
    if len(candidates) > MAX_CHANGES:
        impact.truncated = True
        candidates = candidates[:MAX_CHANGES]
    for change in candidates:
        try:
            # Same rule as the changes list: every target revision must be readable.
            targets = _read_targets(db, change.id, principal)
        except HTTPException as exc:
            if exc.status_code == 404:
                continue
            raise
        impact.open_changes.append(
            {
                "change_id": str(change.id),
                "number": change.number,
                "title": change.title[:200],
                "status": change.status,
                "priority": change.priority,
                "items": [
                    {
                        "item_id": str(target.item_id),
                        "item_number": db.get(Item, target.item_id).part_number,
                        "after_revision_code": after.revision_code,
                    }
                    for target, _before, after in targets
                    if target.item_id in item_ids
                ],
            }
        )


def _approvals(
    db: Session, revisions: dict[uuid.UUID, tuple[Item, Revision]], impact: ChangeImpact
) -> None:
    rows = db.scalars(
        select(RevisionApprovalRequest)
        .where(
            RevisionApprovalRequest.revision_id.in_(revisions),
            RevisionApprovalRequest.status == "PENDING",
        )
        .order_by(RevisionApprovalRequest.due_at, RevisionApprovalRequest.id)
        .limit(MAX_APPROVALS + 1)
    ).all()
    if len(rows) > MAX_APPROVALS:
        impact.truncated = True
    for row in rows[:MAX_APPROVALS]:
        item, revision = revisions[row.revision_id]
        impact.approvals.append(
            {
                "approval_id": str(row.id),
                "item_id": str(item.id),
                "revision_id": str(revision.id),
                "item_number": item.part_number,
                "revision_code": revision.revision_code,
                "reviewer_group": row.reviewer_group_name,
                "due_at": row.due_at.isoformat() if row.due_at else None,
            }
        )


def _checkouts(
    db: Session,
    item: Item,
    revisions: dict[uuid.UUID, tuple[Item, Revision]],
    impact: ChangeImpact,
) -> None:
    now = datetime.now(UTC)
    rows = db.execute(
        select(Checkout, User.display_name)
        .join(User, User.id == Checkout.owner_id)
        .where(
            Checkout.expires_at > now,
            (Checkout.revision_id.in_(revisions)) | (Checkout.part_id == item.id),
        )
        .order_by(Checkout.acquired_at, Checkout.id)
        .limit(MAX_CHECKOUTS + 1)
    ).all()
    if len(rows) > MAX_CHECKOUTS:
        impact.truncated = True
    for checkout, owner in rows[:MAX_CHECKOUTS]:
        entry = revisions.get(checkout.revision_id) if checkout.revision_id else None
        if entry is None and checkout.part_id != item.id:
            continue
        checked_item, checked_revision = entry if entry else (item, None)
        impact.checkouts.append(
            {
                "item_id": str(checked_item.id),
                "item_number": checked_item.part_number,
                "revision_code": checked_revision.revision_code if checked_revision else None,
                "checked_out_by": owner,
                "scope": checkout.scope,
                "expires_at": checkout.expires_at.isoformat(),
            }
        )


def _newer_revisions(
    db: Session, principal: Principal, item: Item, revision: Revision
) -> list[Revision]:
    newer = db.scalars(
        select(Revision)
        .where(Revision.part_id == item.id, Revision.created_at > revision.created_at)
        .order_by(Revision.created_at, Revision.id)
        .limit(MAX_NEWER)
    ).all()
    return [row for row in newer if can_read_revision(db, row, principal)]


def analyze_change_impact(
    db: Session,
    principal: Principal,
    item: Item,
    revision: Revision,
    depth: int = DEFAULT_DEPTH,
) -> ChangeImpact:
    """Callers must already have authorized ``revision`` for ``principal``."""
    impact = ChangeImpact(item=item, revision=revision, depth=depth)
    rows, total, warnings, truncated = _assemblies(db, principal, revision, depth, "current")
    impact.current_assemblies, impact.current_total = rows, total
    impact.warnings.extend(warnings)
    impact.truncated |= truncated

    impact.baseline = _production_baseline(db, principal, item)
    if impact.baseline is not None:
        rows, total, warnings, truncated = _assemblies(
            db, principal, impact.baseline, depth, "released"
        )
        impact.released_assemblies, impact.released_total = rows, total
        impact.warnings.extend(w for w in warnings if w not in impact.warnings)
        impact.truncated |= truncated

    revisions: dict[uuid.UUID, tuple[Item, Revision]] = {revision.id: (item, revision)}
    if impact.baseline is not None:
        revisions[impact.baseline.id] = (item, impact.baseline)
    for row in impact.assemblies:
        revisions[row.revision_id] = (db.get(Item, row.item_id), db.get(Revision, row.revision_id))

    _open_changes(db, principal, {item.id, *(row.item_id for row in impact.assemblies)}, impact)
    _approvals(db, revisions, impact)
    _checkouts(db, item, revisions, impact)
    impact.newer_revisions = _newer_revisions(db, principal, item, revision)
    return impact


def _bullet(rows: list[str], total: int) -> str:
    text = "\n".join(f"  - {row}" for row in rows)
    if total > len(rows):
        text += f"\n  - … and {total - len(rows)} more"
    return text


def render_change_impact(impact: ChangeImpact) -> str:
    """Plain-language answer built only from the recorded impact facts."""
    item, revision = impact.item, impact.revision
    lines = [f"Changing {item.part_number} revision {revision.revision_code} would affect:"]

    lines.append(f"- Current assemblies that use this revision: {impact.current_total}")
    if impact.current_assemblies:
        lines.append(
            _bullet(
                [
                    f"{row.label} ({'direct' if row.direct else 'indirect'}, "
                    f"quantity {row.total_quantity})"
                    for row in impact.current_assemblies
                ],
                impact.current_total,
            )
        )

    if impact.baseline is None:
        lines.append("- Released assemblies: none, because the item has no released revision.")
    else:
        lines.append(
            f"- Released assemblies that use production revision "
            f"{impact.baseline.revision_code}: {impact.released_total}"
        )
        if impact.released_assemblies:
            lines.append(
                _bullet(
                    [
                        f"{row.label} ({'direct' if row.direct else 'indirect'}, "
                        f"quantity {row.total_quantity})"
                        for row in impact.released_assemblies
                    ],
                    impact.released_total,
                )
            )

    if impact.changes_checked:
        lines.append(f"- Open engineering changes: {len(impact.open_changes)}")
        if impact.open_changes:
            lines.append(
                _bullet(
                    [
                        f"{change['number']} {change['title']} ({change['status']}, "
                        f"{change['priority']} priority; includes "
                        + ", ".join(entry["item_number"] for entry in change["items"])
                        + ")"
                        for change in impact.open_changes
                    ],
                    len(impact.open_changes),
                )
            )

    lines.append(f"- Pending approvals: {len(impact.approvals)}")
    if impact.approvals:
        lines.append(
            _bullet(
                [
                    f"{row['item_number']} revision {row['revision_code']}"
                    + (f", reviewer group {row['reviewer_group']}" if row["reviewer_group"] else "")
                    + (f", due {row['due_at'][:10]}" if row["due_at"] else "")
                    for row in impact.approvals
                ],
                len(impact.approvals),
            )
        )

    lines.append(f"- Active checkouts: {len(impact.checkouts)}")
    if impact.checkouts:
        lines.append(
            _bullet(
                [
                    f"{row['item_number']}"
                    + (f" revision {row['revision_code']}" if row["revision_code"] else "")
                    + f", checked out by {row['checked_out_by']}"
                    for row in impact.checkouts
                ],
                len(impact.checkouts),
            )
        )

    if impact.newer_revisions:
        codes = ", ".join(row.revision_code for row in impact.newer_revisions)
        lines.append(
            f"Note: newer revisions already exist ({codes}); check whether the change "
            "belongs there instead."
        )
    if impact.coverage == "partial":
        lines.append(
            "Coverage is partial: some lists hit their limits or could not be checked, so "
            "there may be more impact than shown."
        )
    lines.extend(impact.warnings)
    return "\n".join(lines)
