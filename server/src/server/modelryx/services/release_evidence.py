"""Capture the dependency graph and exact evidence used for revision decisions."""

import hashlib
import json
import uuid
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from modelryx.core.roles import REVIEW, permissions_for
from modelryx.models import (
    BomLine,
    BomViewRevision,
    Revision,
    RevisionApprovalDecision,
    RevisionApprovalRequest,
    RevisionContentSnapshot,
    RevisionRelease,
    StagingSession,
    ValidationRun,
)
from modelryx.services.artifact_content import (
    artifact_files_for_snapshot,
    latest_content_snapshot_id,
)

APPROVAL_EVIDENCE_KEY = "review_evidence"
LATEST_REVIEW_ORDER = (
    RevisionApprovalRequest.requested_at.desc(), RevisionApprovalRequest.id.desc()
)


def evidence_hash(evidence: dict) -> str:
    return hashlib.sha256(
        json.dumps(evidence, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def released_evidence(
    db: Session, revision: Revision, snapshot_id: uuid.UUID | None = None
) -> dict | None:
    if revision.lifecycle_state == "WORKING":
        return None
    baseline = db.get(RevisionRelease, revision.id)
    if baseline is None or (snapshot_id is not None and baseline.snapshot_id != snapshot_id):
        return None
    return baseline.evidence_json["revisions"]


def bom_view_at_snapshot(db: Session, snapshot: RevisionContentSnapshot) -> BomViewRevision | None:
    """Carry the last BOM forward across attachment-only versions, including empty BOMs."""
    return db.scalar(
        select(BomViewRevision)
        .join(RevisionContentSnapshot, RevisionContentSnapshot.id == BomViewRevision.snapshot_id)
        .where(
            BomViewRevision.revision_id == snapshot.revision_id,
            RevisionContentSnapshot.sequence <= snapshot.sequence,
        )
        .order_by(RevisionContentSnapshot.sequence.desc(), BomViewRevision.sequence.desc())
        .limit(1)
    )


def validation_evidence(db: Session, snapshot: RevisionContentSnapshot) -> dict | None:
    run = db.scalar(
        select(ValidationRun)
        .join(StagingSession, StagingSession.id == ValidationRun.staging_id)
        .where(StagingSession.commit_id == snapshot.commit_id)
        .order_by(ValidationRun.run_number.desc())
        .limit(1)
    )
    if run is None:
        return None
    return {"id": str(run.id), "status": run.status, "report_hash": run.report_hash}


def capture_evidence(
    db: Session, revision: Revision, root_snapshot: RevisionContentSnapshot
) -> dict:
    """Resolve one content version per revision, following any already released baselines."""
    nodes: dict[str, dict] = {}
    ancestors: set[uuid.UUID] = set()
    resolved: set[uuid.UUID] = set()

    def pin(key: str, node: dict) -> None:
        if key in nodes and nodes[key] != node:
            raise HTTPException(
                status_code=409,
                detail="Assembly dependencies require incompatible content versions",
            )
        nodes[key] = node

    def visit(revision_id: uuid.UUID) -> None:
        if revision_id in ancestors:
            raise HTTPException(status_code=409, detail="Cannot capture a cyclic assembly baseline")
        if revision_id in resolved:
            return
        resolved.add(revision_id)
        rev = revision if revision_id == revision.id else db.get(Revision, revision_id)
        if rev is None:
            raise HTTPException(status_code=409, detail="A BOM component revision is unavailable")
        if revision_id != revision.id:
            released = db.get(RevisionRelease, revision_id)
            if released is not None:
                for pinned_id, node in released.evidence_json["revisions"].items():
                    if uuid.UUID(pinned_id) in ancestors:
                        raise HTTPException(
                            status_code=409, detail="Cannot capture a cyclic assembly baseline"
                        )
                    pin(pinned_id, node)
                return
        snapshot = root_snapshot
        if revision_id != revision.id:
            snapshot_id = latest_content_snapshot_id(db, revision_id)
            snapshot = db.get(RevisionContentSnapshot, snapshot_id) if snapshot_id else None
        if snapshot is None:
            raise HTTPException(status_code=409, detail="A BOM component has no content snapshot")
        view = bom_view_at_snapshot(db, snapshot)
        files = artifact_files_for_snapshot(
            db, revision_id, snapshot.id, states={"VERIFIED", "READY"}
        )
        node = {
            "snapshot_id": str(snapshot.id),
            "bom_view_id": str(view.id) if view else None,
            "validation": validation_evidence(db, snapshot),
            "metadata_extraction_id": (
                str(rev.current_metadata_extraction_id)
                if rev.current_metadata_extraction_id
                else None
            ),
            "metadata_hash": evidence_hash(
                {
                    "source": rev.metadata_json,
                    "derived": rev.derived_metadata_json,
                }
            ),
            "files": sorted(
                ({"id": str(file.id), "sha256": file.sha256} for file in files),
                key=lambda file: file["id"],
            ),
        }
        pin(str(revision_id), node)
        if view is not None:
            ancestors.add(revision_id)
            for child_id in db.scalars(
                select(BomLine.child_revision_id)
                .where(BomLine.bom_view_revision_id == view.id)
                .order_by(BomLine.sequence, BomLine.id)
            ):
                visit(child_id)
            ancestors.remove(revision_id)

    visit(revision.id)
    return {"revision_id": str(revision.id), "revisions": nodes}


def latest_review(db: Session, revision_id: uuid.UUID) -> RevisionApprovalRequest | None:
    return db.scalar(
        select(RevisionApprovalRequest)
        .where(RevisionApprovalRequest.revision_id == revision_id)
        .order_by(*LATEST_REVIEW_ORDER)
        .limit(1)
    )


def reviewer_has_decided(actor_id: uuid.UUID) -> ColumnElement[bool]:
    """Correlated predicate for review queues and revision actions."""
    return select(RevisionApprovalDecision.id).where(
        RevisionApprovalDecision.approval_request_id == RevisionApprovalRequest.id,
        RevisionApprovalDecision.decided_by == actor_id,
    ).exists()


def actor_is_eligible(
    approval: RevisionApprovalRequest, actor_id: uuid.UUID, roles: Iterable[str]
) -> bool:
    """Whether a user holding ``roles`` may decide ``approval``.

    The frozen assignment policy is additional to the current review permission.
    """
    roles = frozenset(roles)
    if REVIEW not in permissions_for(roles):
        return False
    policy = approval.policy_json or {}
    eligible_roles = set(policy.get("eligible_roles", ["reviewer"]))
    if not eligible_roles.intersection(roles) or actor_id == approval.requested_by:
        return False
    eligible_user_ids = policy.get("eligible_user_ids")
    return eligible_user_ids is None or str(actor_id) in eligible_user_ids


def review_evidence_matches(approval: RevisionApprovalRequest, evidence: dict) -> bool:
    return (approval.policy_json or {}).get(APPROVAL_EVIDENCE_KEY) == evidence


def effective_review_status(
    db: Session,
    revision: Revision,
    approval: RevisionApprovalRequest,
    snapshot: RevisionContentSnapshot | None,
) -> str:
    if approval.status not in {"PENDING", "APPROVED"}:
        return approval.status
    released = (
        db.get(RevisionRelease, revision.id) if revision.lifecycle_state != "WORKING" else None
    )
    if released is not None and released.approval_id == approval.id:
        return approval.status
    if released is None and revision.lifecycle_state != "WORKING":
        return approval.status
    if snapshot is None or approval.snapshot_id != snapshot.id:
        return "STALE"
    try:
        evidence = capture_evidence(db, revision, snapshot)
    except HTTPException:
        return "STALE"
    return approval.status if review_evidence_matches(approval, evidence) else "STALE"
