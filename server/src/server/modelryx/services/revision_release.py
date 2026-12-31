"""Shared, transactional release rules for revisions and engineering changes."""

import uuid
from collections.abc import Collection, Iterable
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.access import can_read_revision
from modelryx.core.audit import record_audit
from modelryx.core.auth import Principal
from modelryx.models import (
    Artifact,
    ArtifactFile,
    Checkout,
    EngineeringChange,
    EngineeringChangeRevision,
    Item,
    ProcessingJob,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
    RevisionRelease,
)
from modelryx.services.cad_routing import NATIVE_JOB_TYPES, NEUTRAL_JOB_TYPES
from modelryx.services.notifications import notify_revision_released
from modelryx.services.release_evidence import (
    capture_evidence,
    evidence_hash,
    latest_review,
    review_evidence_matches,
)
from modelryx.services.standard_usage import avoided_count


class ChangeOrderRequired(HTTPException):
    def __init__(self, change_id: uuid.UUID):
        super().__init__(status_code=409, detail="Release this revision through its change order")
        self.change_id = change_id


def can_release_revision(revision: Revision, principal: Principal, actor_id: uuid.UUID) -> bool:
    if principal.can("revision.review"):
        return True
    return principal.can("item.author") and revision.created_by == actor_id


def components_in_work(
    db: Session, pinned_ids: Iterable[str], released_ids: Collection[uuid.UUID]
) -> list[tuple[Revision, Item]]:
    """Components that can still change after a release: working revisions at any level.

    ``pinned_ids`` are the revisions of the release evidence and ``released_ids`` those that are
    released now. The baseline pins exact versions, so this is a reason to warn, not to refuse.
    """
    component_ids = {uuid.UUID(value) for value in pinned_ids} - set(released_ids)
    return [
        (revision, item)
        for revision, item in db.execute(
            select(Revision, Item)
            .join(Item, Item.id == Revision.part_id)
            .where(Revision.id.in_(component_ids), Revision.lifecycle_state == "WORKING")
            .order_by(Item.part_number, Revision.revision_code)
        )
    ]


def release_warning(
    db: Session,
    pinned_ids: Iterable[str],
    released_ids: Collection[uuid.UUID],
    principal: Principal,
) -> dict | None:
    """Components in work, and restricted or obsolete standard parts, that the reader can
    open, with the number of the others. None when there is nothing to warn about."""
    from modelryx.services.standard_usage import avoided_parts

    pinned = list(pinned_ids)
    found = components_in_work(db, pinned, released_ids)
    avoided = avoided_parts(
        db, principal, {uuid.UUID(value) for value in pinned} - set(released_ids)
    )
    if not found and not avoided.parts and not avoided.hidden_count:
        return None
    readable = [
        {
            "item_id": item.id,
            "item_number": item.part_number,
            "item_name": item.name,
            "revision_id": revision.id,
            "revision_code": revision.revision_code,
        }
        for revision, item in found
        if can_read_revision(db, revision, principal, item)
    ]
    return {
        "components": readable,
        "hidden_count": len(found) - len(readable),
        "standard_parts": [part.data() for part in avoided.parts],
        "standard_parts_hidden_count": avoided.hidden_count,
    }


def check_revision_release(
    db: Session,
    item: Item,
    revision: Revision,
    *,
    require_approval: bool,
    expected_snapshot_id: uuid.UUID | None = None,
    expected_evidence_hash: str | None = None,
    change_id: uuid.UUID | None = None,
) -> tuple[RevisionContentSnapshot, dict, uuid.UUID | None]:
    if revision.lifecycle_state != "WORKING":
        raise HTTPException(status_code=409, detail="Only a working revision can be released")
    if item.current_revision_id != revision.id:
        raise HTTPException(
            status_code=409, detail="Only the current Item Revision can be released"
        )
    if revision.state not in {"READY", "READY_WITH_WARNINGS"}:
        raise HTTPException(
            status_code=409, detail="Revision processing must finish before release"
        )
    open_change_ids = set(
        db.scalars(
            select(EngineeringChangeRevision.change_id)
            .join(EngineeringChange, EngineeringChange.id == EngineeringChangeRevision.change_id)
            .where(
                EngineeringChangeRevision.after_revision_id == revision.id,
                EngineeringChange.status == "IN_REVIEW",
            )
        )
    )
    other_changes = open_change_ids - {change_id}
    if other_changes:
        raise ChangeOrderRequired(min(other_changes))
    now = datetime.now(UTC)
    active_checkout = db.scalar(
        select(Checkout.id).where(Checkout.revision_id == revision.id, Checkout.expires_at > now)
    )
    if active_checkout is not None:
        raise HTTPException(
            status_code=409, detail="Check in or cancel the checkout before release"
        )
    snapshot = db.scalar(
        select(RevisionContentSnapshot)
        .where(RevisionContentSnapshot.revision_id == revision.id)
        .order_by(RevisionContentSnapshot.sequence.desc())
        .limit(1)
    )
    if snapshot is None:
        raise HTTPException(status_code=409, detail="Revision has no committed content snapshot")
    if expected_snapshot_id is not None and expected_snapshot_id != snapshot.id:
        raise HTTPException(status_code=409, detail="The content version changed before release")
    active_job = db.scalar(
        select(ProcessingJob.id)
        .where(
            ProcessingJob.revision_id == revision.id,
            ProcessingJob.snapshot_id == snapshot.id,
            ProcessingJob.type.in_(NATIVE_JOB_TYPES | NEUTRAL_JOB_TYPES),
            ProcessingJob.state.in_(["PENDING", "RUNNING"]),
        )
        .limit(1)
    )
    if active_job is not None:
        raise HTTPException(
            status_code=409, detail="Revision processing must finish before release"
        )

    evidence = capture_evidence(db, revision, snapshot)
    if expected_evidence_hash is not None and evidence_hash(evidence) != expected_evidence_hash:
        raise HTTPException(
            status_code=409, detail="Review evidence changed after change submission"
        )
    approval = latest_review(db, revision.id)
    current_approval = (
        approval if approval is not None and approval.snapshot_id == snapshot.id else None
    )
    approved = (
        current_approval is not None
        and current_approval.status == "APPROVED"
        and review_evidence_matches(current_approval, evidence)
    )
    review_required = require_approval or (
        current_approval is not None and current_approval.status != "WITHDRAWN"
    )
    if review_required and not approved:
        raise HTTPException(
            status_code=409,
            detail="Current revision content snapshot requires approval before release",
        )
    invalid_authoritative = db.scalar(
        select(Artifact.id)
        .join(RevisionArtifactRelation, RevisionArtifactRelation.artifact_id == Artifact.id)
        .join(
            RevisionContentSnapshotArtifact,
            RevisionContentSnapshotArtifact.relation_id == RevisionArtifactRelation.id,
        )
        .outerjoin(ArtifactFile, ArtifactFile.artifact_id == Artifact.id)
        .where(
            RevisionContentSnapshotArtifact.snapshot_id == snapshot.id,
            Artifact.classification == "AUTHORITATIVE",
            (ArtifactFile.id.is_(None) | (ArtifactFile.state != "VERIFIED")),
        )
        .limit(1)
    )
    if invalid_authoritative is not None:
        raise HTTPException(status_code=409, detail="All authoritative files must be verified")
    return snapshot, evidence, current_approval.id if approved else None


def release_revision(
    db: Session,
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    principal: Principal,
    actor_id: uuid.UUID,
    request_id: str,
    *,
    require_approval: bool,
    expected_snapshot_id: uuid.UUID | None = None,
    expected_evidence_hash: str | None = None,
    change_id: uuid.UUID | None = None,
) -> Revision:
    revision = db.get(Revision, revision_id, with_for_update=True)
    item = db.get(Item, item_id, with_for_update=True)
    if item is None or revision is None or revision.part_id != item_id:
        raise HTTPException(status_code=404, detail="Item revision not found")
    if not can_release_revision(revision, principal, actor_id):
        raise HTTPException(
            status_code=403, detail="Only the revision creator or a reviewer can release it"
        )
    if revision.lifecycle_state == "RELEASED" and change_id is None:
        return revision
    snapshot, evidence, approval_id = check_revision_release(
        db,
        item,
        revision,
        require_approval=require_approval,
        expected_snapshot_id=expected_snapshot_id,
        expected_evidence_hash=expected_evidence_hash,
        change_id=change_id,
    )
    for previous in db.scalars(
        select(Revision).where(
            Revision.part_id == item.id,
            Revision.id != revision.id,
            Revision.lifecycle_state == "RELEASED",
        )
    ):
        previous.lifecycle_state = "SUPERSEDED"
    revision.lifecycle_state = "RELEASED"
    revision.released_by = actor_id
    revision.released_at = datetime.now(UTC)
    db.add(
        RevisionRelease(
            revision_id=revision.id,
            snapshot_id=snapshot.id,
            approval_id=approval_id,
            change_id=change_id,
            evidence_json=evidence,
        )
    )
    released_ids = {revision.id}
    if change_id is not None:
        released_ids.update(
            db.scalars(
                select(EngineeringChangeRevision.after_revision_id).where(
                    EngineeringChangeRevision.change_id == change_id
                )
            )
        )
    record_audit(
        db,
        actor_id=actor_id,
        action="revision.released",
        entity_type="revision",
        entity_id=revision.id,
        request_id=request_id,
        details={
            "item_id": str(item.id),
            "snapshot_id": str(snapshot.id),
            "approval_id": str(approval_id) if approval_id else None,
            "change_id": str(change_id) if change_id else None,
            "components_in_work": len(components_in_work(db, evidence["revisions"], released_ids)),
            "restricted_or_obsolete_components": avoided_count(
                db, {uuid.UUID(value) for value in evidence["revisions"]} - set(released_ids)
            ),
        },
    )
    notify_revision_released(
        db,
        item=item,
        revision=revision,
        actor_id=actor_id,
        approval_id=approval_id,
        change_id=change_id,
    )
    return revision
