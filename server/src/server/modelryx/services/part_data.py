"""What Modelryx knows about the parts of an assembly, in a few queries for all of them."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.models import (
    ItemClassification,
    MetadataExtraction,
    PartClass,
    Revision,
    RevisionApprovalRequest,
    RevisionContentSnapshot,
)
from modelryx.services.classification import ClassTree
from modelryx.services.release_evidence import LATEST_REVIEW_ORDER, effective_review_status

ReleaseState = Literal["WORKING", "IN_APPROVAL", "APPROVED", "RELEASED", "SUPERSEDED", "OBSOLETE"]


@dataclass(frozen=True)
class Physical:
    material: str | None
    mass_kg: float | None
    status: str


def physical_by_revision(
    db: Session, revision_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Physical]:
    """Material and mass from the newest usable metadata of each revision."""
    rows = db.execute(
        select(
            MetadataExtraction.revision_id,
            MetadataExtraction.material,
            MetadataExtraction.mass_kg,
            MetadataExtraction.status,
        )
        .where(
            MetadataExtraction.revision_id.in_(set(revision_ids)),
            MetadataExtraction.status.in_(["READY", "PARTIAL"]),
        )
        .order_by(MetadataExtraction.created_at.desc(), MetadataExtraction.id.desc())
    )
    newest: dict[uuid.UUID, Physical] = {}
    for revision_id, material, mass_kg, status in rows:
        newest.setdefault(revision_id, Physical(material, mass_kg, status))
    return newest


def classes_by_item(
    db: Session, item_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[list[PartClass], str | None]]:
    """The class of each classified item, from the root of the tree down, and its status."""
    rows = db.execute(
        select(
            ItemClassification.item_id,
            ItemClassification.class_id,
            ItemClassification.standard_status,
        ).where(ItemClassification.item_id.in_(set(item_ids)))
    ).all()
    if not rows:
        return {}
    tree = ClassTree.load(db)
    return {item_id: (tree.path(class_id), status) for item_id, class_id, status in rows}


def release_states(db: Session, revisions: Iterable[Revision]) -> dict[uuid.UUID, ReleaseState]:
    """The lifecycle state, and for working revisions whether an approval is running or given."""
    by_id = {revision.id: revision for revision in revisions}
    states = {revision.id: revision.lifecycle_state for revision in by_id.values()}
    working = [revision_id for revision_id, state in states.items() if state == "WORKING"]
    latest: dict[uuid.UUID, RevisionApprovalRequest] = {}
    for review in db.scalars(
        select(RevisionApprovalRequest)
        .where(RevisionApprovalRequest.revision_id.in_(working))
        .order_by(*LATEST_REVIEW_ORDER)
    ):
        latest.setdefault(review.revision_id, review)
    for review in latest.values():
        if review.status not in {"PENDING", "APPROVED"}:
            continue
        # Changed content makes an approval outdated, which takes a closer look.
        snapshot = db.scalar(
            select(RevisionContentSnapshot)
            .where(RevisionContentSnapshot.revision_id == review.revision_id)
            .order_by(RevisionContentSnapshot.sequence.desc())
            .limit(1)
        )
        status = effective_review_status(db, by_id[review.revision_id], review, snapshot)
        if status == "PENDING":
            states[review.revision_id] = "IN_APPROVAL"
        elif status == "APPROVED":
            states[review.revision_id] = "APPROVED"
    return states
