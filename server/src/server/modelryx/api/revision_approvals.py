import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from modelryx.api.organization import eligible_reviewer_ids
from modelryx.api.parts import require_engineer
from modelryx.core.access import (
    can_access_item,
    item_project_ids,
    item_reader_condition,
    item_scope_condition,
    readable_revision_condition,
    require_readable_revision,
)
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.core.roles import holds_permission_condition
from modelryx.models import (
    ApprovalReviewerDelegation,
    Item,
    ModelNote,
    ModelView,
    Revision,
    RevisionApprovalDecision,
    RevisionApprovalRequest,
    RevisionContentSnapshot,
    User,
    UserGroup,
)
from modelryx.services.approval_escalations import create_overdue_approval_escalations
from modelryx.services.approval_notifications import (
    notify_requester_of_decision,
    notify_reviewers,
)
from modelryx.services.release_evidence import (
    APPROVAL_EVIDENCE_KEY,
    actor_is_eligible,
    capture_evidence,
    effective_review_status,
    review_evidence_matches,
    reviewer_has_decided,
)

router = APIRouter(prefix="/api/v1", tags=["revision-approvals"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]

MAX_REQUEST_VIEWS = 10
# A long note is only summed up in the inbox.
NOTE_EXCERPT = 200


class ApprovalRequestCreate(BaseModel):
    expected_snapshot_id: uuid.UUID | None = None
    comment: str | None = Field(default=None, max_length=2000)
    reviewer_group_id: uuid.UUID | None = None
    emergency: bool = False
    incident_reference: str | None = Field(default=None, max_length=200)
    # Saved 3D views to show to the reviewers. The request keeps copies of them.
    view_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_REQUEST_VIEWS)


class ApprovalDecision(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    comment: str = Field(min_length=1, max_length=2000)
    warnings_acknowledged: bool = False
    # The open notes on the 3D model that the reviewer has seen. Only an approval needs them.
    open_note_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1_000)


class ApprovalView(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None


class ApprovalResponse(BaseModel):
    id: uuid.UUID
    revision_id: uuid.UUID
    snapshot_id: uuid.UUID
    reviewer_group_id: uuid.UUID | None
    reviewer_group_name: str | None
    status: str
    policy_version: str
    policy: dict
    required_approvals: int
    approval_count: int
    due_at: datetime
    request_comment: str | None
    requested_by: uuid.UUID
    requested_at: datetime
    decision_comment: str | None
    warnings_acknowledged: bool
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    can_withdraw: bool = False
    can_decide: bool = False
    views: list[ApprovalView] = []


class OpenNote(BaseModel):
    id: uuid.UUID
    number: int
    part_name: str
    text: str


class ReviewInboxEntry(BaseModel):
    approval: ApprovalResponse
    open_notes: list[OpenNote]
    item_id: uuid.UUID
    item_number: str
    item_name: str
    revision_code: str
    revision_state: str
    snapshot_sequence: int


def _approval_count() -> ColumnElement[int]:
    """Count approvals for the request selected by the enclosing query."""
    return (
        select(func.count(RevisionApprovalDecision.id))
        .where(
            RevisionApprovalDecision.approval_request_id == RevisionApprovalRequest.id,
            RevisionApprovalDecision.decision == "APPROVED",
        )
        .scalar_subquery()
    )


def approval_response(
    value: RevisionApprovalRequest,
    effective_status: str | None = None,
    *,
    approval_count: int = 0,
    can_withdraw: bool = False,
    can_decide: bool = False,
    views: list[ApprovalView] | None = None,
) -> ApprovalResponse:
    return ApprovalResponse(
        id=value.id,
        revision_id=value.revision_id,
        snapshot_id=value.snapshot_id,
        reviewer_group_id=value.reviewer_group_id,
        reviewer_group_name=value.reviewer_group_name,
        status=effective_status or value.status,
        policy_version=value.policy_version,
        policy={
            key: value
            for key, value in value.policy_json.items()
            if key != APPROVAL_EVIDENCE_KEY
        },
        required_approvals=value.required_approvals,
        approval_count=approval_count,
        due_at=value.due_at,
        request_comment=value.request_comment,
        requested_by=value.requested_by,
        requested_at=value.requested_at,
        decision_comment=value.decision_comment,
        warnings_acknowledged=value.warnings_acknowledged,
        decided_by=value.decided_by,
        decided_at=value.decided_at,
        can_withdraw=can_withdraw,
        can_decide=can_decide and (effective_status or value.status) == "PENDING",
        views=views or [],
    )


def views_by_request(
    db: Session, principal: Principal, approval_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[ApprovalView]]:
    """The 3D views of several requests, as far as the caller may read the revisions."""
    found: dict[uuid.UUID, list[ApprovalView]] = {}
    if not approval_ids:
        return found
    rows = db.scalars(
        select(ModelView)
        .join(Revision, Revision.id == ModelView.revision_id)
        .join(Item, Item.id == Revision.part_id)
        .where(
            ModelView.approval_request_id.in_(approval_ids),
            readable_revision_condition(db, principal),
        )
        .order_by(func.lower(ModelView.name), ModelView.id)
    )
    for row in rows:
        found.setdefault(row.approval_request_id, []).append(
            ApprovalView(id=row.id, name=row.name, description=row.description)
        )
    return found


def open_notes_by_revision(
    db: Session, principal: Principal, revision_ids: set[uuid.UUID]
) -> dict[uuid.UUID, list[OpenNote]]:
    """Open notes on the 3D models, as far as the caller may read the revisions."""
    found: dict[uuid.UUID, list[OpenNote]] = {}
    if not revision_ids:
        return found
    rows = db.execute(
        select(
            ModelNote.revision_id,
            ModelNote.id,
            ModelNote.number,
            ModelNote.part_name,
            func.left(ModelNote.body, NOTE_EXCERPT + 1),
        )
        .join(Revision, Revision.id == ModelNote.revision_id)
        .join(Item, Item.id == Revision.part_id)
        .where(
            ModelNote.revision_id.in_(revision_ids),
            ModelNote.closed_at.is_(None),
            readable_revision_condition(db, principal),
        )
        .order_by(ModelNote.number)
    )
    for revision_id, note_id, number, part_name, text in rows:
        found.setdefault(revision_id, []).append(
            OpenNote(
                id=note_id,
                number=number,
                part_name=part_name,
                text=text if len(text) <= NOTE_EXCERPT else f"{text[:NOTE_EXCERPT].rstrip()}…",
            )
        )
    return found


def confirmed_open_notes(
    db: Session, revision_id: uuid.UUID, confirmed: list[uuid.UUID]
) -> list[int]:
    """Numbers of the open notes, all of which an approval must name.

    The caller holds the lock on the revision, so no note is added in between.
    """
    notes = db.execute(
        select(ModelNote.id, ModelNote.number)
        .where(ModelNote.revision_id == revision_id, ModelNote.closed_at.is_(None))
        .order_by(ModelNote.number)
    ).all()
    known = set(confirmed)
    unseen = [number for note_id, number in notes if note_id not in known]
    if unseen:
        listed = ", ".join(str(number) for number in unseen[:10])
        more = f" and {len(unseen) - 10} more" if len(unseen) > 10 else ""
        raise HTTPException(
            status_code=409,
            detail=(
                f"There are open notes on the 3D model: {listed}{more}. "
                "Confirm them to approve, or close them first"
            ),
        )
    return [number for _, number in notes]


def views_to_submit(
    db: Session,
    principal: Principal,
    actor: User,
    snapshot: RevisionContentSnapshot,
    view_ids: list[uuid.UUID],
) -> list[ModelView]:
    """The chosen views, all of them made on the version that is submitted."""
    wanted = set(view_ids)
    if not wanted:
        return []
    require_readable_revision(db, snapshot.revision_id, principal)
    views = list(
        db.scalars(
            select(ModelView).where(
                ModelView.id.in_(wanted),
                ModelView.snapshot_id == snapshot.id,
                or_(
                    ModelView.scope == "SHARED",
                    (ModelView.scope == "PERSONAL") & (ModelView.owner_id == actor.id),
                ),
            )
        )
    )
    if len(views) != len(wanted):
        raise HTTPException(
            status_code=409,
            detail=(
                "A chosen 3D view is no longer available for this version. "
                "Choose the views again"
            ),
        )
    return views


def revision_for_item(
    db: Session,
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    principal: Principal,
    *,
    lock: bool = False,
) -> Revision:
    item = db.get(Item, item_id)
    if item is None or not can_access_item(db, item, principal):
        raise HTTPException(status_code=404, detail="Item not found")
    revision = db.get(Revision, revision_id, with_for_update=lock)
    if revision is None or revision.part_id != item_id:
        raise HTTPException(status_code=404, detail="Item revision not found")
    return revision


def latest_snapshot(db: Session, revision_id: uuid.UUID) -> RevisionContentSnapshot:
    snapshot = db.scalar(
        select(RevisionContentSnapshot)
        .where(RevisionContentSnapshot.revision_id == revision_id)
        .order_by(RevisionContentSnapshot.sequence.desc())
    )
    if snapshot is None:
        raise HTTPException(status_code=409, detail="Revision has no committed content snapshot")
    return snapshot


def mark_stale(
    db: Session,
    approval: RevisionApprovalRequest,
    snapshot: RevisionContentSnapshot,
    request_id: str | None,
    actor_id: uuid.UUID,
    audit_details: dict | None = None,
) -> None:
    approval.status = "STALE"
    record_audit(
        db,
        actor_id=actor_id,
        action="revision.approval_stale",
        entity_type="revision_approval_request",
        entity_id=approval.id,
        request_id=request_id,
        details={
            **(audit_details or {}),
            "revision_id": str(approval.revision_id),
            "approved_snapshot_id": str(approval.snapshot_id),
            "current_snapshot_id": str(snapshot.id),
        },
    )


@dataclass
class ReviewSubmission:
    """What a review request would be made against; ``pending`` gets marked stale."""

    actor: User
    item: Item
    revision: Revision
    snapshot: RevisionContentSnapshot
    evidence: dict
    pending: RevisionApprovalRequest | None
    views: list[ModelView]


def check_review_submission(
    db: Session,
    principal: Principal,
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    payload: ApprovalRequestCreate,
    *,
    lock: bool = False,
) -> ReviewSubmission:
    """Every rule a review request must pass, without writing anything.

    Shared by the approval-request route and the ``request_review`` controlled action, so the
    assistant can never submit a revision the regular page would refuse.
    """
    if payload.emergency and not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Emergency review requires administrator role")
    if not payload.emergency:
        require_engineer(principal)
    incident_reference = (payload.incident_reference or "").strip()
    if payload.emergency and not incident_reference:
        raise HTTPException(
            status_code=422, detail="Emergency review requires an incident reference"
        )
    if payload.emergency and not (payload.comment or "").strip():
        raise HTTPException(status_code=422, detail="Emergency review requires a justification")
    if payload.emergency and payload.reviewer_group_id is not None:
        raise HTTPException(status_code=422, detail="Emergency review cannot use a reviewer group")
    revision = revision_for_item(db, item_id, revision_id, principal, lock=lock)
    actor = user_for_principal(db, principal)
    if not payload.emergency and revision.created_by != actor.id:
        raise HTTPException(
            status_code=403, detail="Only the revision creator can request approval"
        )
    if revision.lifecycle_state != "WORKING":
        raise HTTPException(status_code=409, detail="Only a working revision can be submitted")
    if revision.state not in {"READY", "READY_WITH_WARNINGS"}:
        raise HTTPException(status_code=409, detail="Revision processing must finish before review")
    item = db.get(Item, item_id)
    if item is None or item.current_revision_id != revision.id:
        raise HTTPException(
            status_code=409, detail="Only the current Item Revision can be submitted"
        )
    snapshot = latest_snapshot(db, revision.id)
    if payload.expected_snapshot_id is not None and payload.expected_snapshot_id != snapshot.id:
        raise HTTPException(status_code=409, detail="The content version changed before submission")
    review_evidence = capture_evidence(db, revision, snapshot)
    pending_query = select(RevisionApprovalRequest).where(
        RevisionApprovalRequest.revision_id == revision.id,
        RevisionApprovalRequest.status == "PENDING",
    )
    pending = db.scalar(pending_query.with_for_update() if lock else pending_query)
    if (
        pending is not None
        and pending.snapshot_id == snapshot.id
        and review_evidence_matches(pending, review_evidence)
    ):
        raise HTTPException(status_code=409, detail="Revision already has a pending review")
    views = views_to_submit(db, principal, actor, snapshot, payload.view_ids)
    return ReviewSubmission(actor, item, revision, snapshot, review_evidence, pending, views)


def create_approval_request(
    db: Session,
    principal: Principal,
    settings: Settings,
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    payload: ApprovalRequestCreate,
    request_id: str | None,
    *,
    audit_details: dict | None = None,
) -> RevisionApprovalRequest:
    """Submit a revision for review. Flushes but never commits; the caller owns the commit.

    A concurrent pending review surfaces as IntegrityError from the flush.
    """
    checked = check_review_submission(db, principal, item_id, revision_id, payload, lock=True)
    actor, item, revision, snapshot = (
        checked.actor,
        checked.item,
        checked.revision,
        checked.snapshot,
    )
    review_evidence = checked.evidence
    incident_reference = (payload.incident_reference or "").strip()
    if checked.pending is not None:
        mark_stale(db, checked.pending, snapshot, request_id, actor.id, audit_details)
    required_approvals = 1 if payload.emergency else (
        settings.approval_assembly_required_count
        if item.part_type == "ASSEMBLY"
        else settings.approval_required_count
    )
    reviewer_group = (
        db.get(UserGroup, payload.reviewer_group_id)
        if payload.reviewer_group_id is not None
        else None
    )
    if payload.reviewer_group_id is not None and (
        reviewer_group is None
        or not reviewer_group.is_active
    ):
        raise HTTPException(
            status_code=422, detail="Reviewer group is not active or does not exist"
        )
    # People outside the item's projects never see the request, so they cannot be counted on.
    can_see_item = item_reader_condition(db, item)
    eligible_user_ids = (
        list(
            db.scalars(
                select(User.id).where(
                    User.id.in_(eligible_reviewer_ids(db, reviewer_group)), can_see_item
                )
            )
        )
        if reviewer_group is not None
        else None
    )
    if payload.emergency:
        eligible_user_ids = list(
            db.scalars(
                select(User.id).where(
                    User.is_active.is_(True),
                    holds_permission_condition("system.administer"),
                    holds_permission_condition("revision.review"),
                    User.id != actor.id,
                )
            )
        )
    submitted_at = datetime.now(UTC)
    delegation_rows = (
        list(
            db.execute(
                select(
                    ApprovalReviewerDelegation.grantor_id,
                    ApprovalReviewerDelegation.delegate_id,
                )
                .join(User, User.id == ApprovalReviewerDelegation.delegate_id)
                .where(
                    ApprovalReviewerDelegation.grantor_id.in_(eligible_user_ids),
                    ApprovalReviewerDelegation.is_active.is_(True),
                    ApprovalReviewerDelegation.starts_at <= submitted_at,
                    ApprovalReviewerDelegation.ends_at > submitted_at,
                    User.is_active.is_(True),
                    holds_permission_condition("revision.review"),
                    can_see_item,
                )
            )
        )
        if eligible_user_ids is not None and not payload.emergency
        else []
    )
    eligible_other_users = (
        sorted(
            (
                {*eligible_user_ids, *(delegate_id for _, delegate_id in delegation_rows)}
                - {actor.id}
            ),
            key=str,
        )
        if eligible_user_ids is not None
        else None
    )
    if eligible_other_users is not None and len(eligible_other_users) < required_approvals:
        raise HTTPException(
            status_code=409,
            detail=(
                "Emergency review requires another administrator with review permission"
                if payload.emergency
                else "Reviewer group does not contain enough independent eligible reviewers "
                "who can open this item"
            ),
        )
    if eligible_other_users is None and item_project_ids(db, item.id):
        available = db.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.is_active.is_(True),
                holds_permission_condition("revision.review"),
                User.id != actor.id,
                can_see_item,
            )
        )
        if (available or 0) < required_approvals:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This item is restricted to its projects, and they have {available or 0} "
                    f"other reviewers; {required_approvals} needed. Ask an administrator to add "
                    "a reviewer to a project"
                ),
            )
    approval = RevisionApprovalRequest(
        revision_id=revision.id,
        snapshot_id=snapshot.id,
        request_comment=payload.comment,
        requested_by=actor.id,
        reviewer_group_id=reviewer_group.id if reviewer_group is not None else None,
        reviewer_group_name=reviewer_group.name if reviewer_group is not None else None,
        policy_version="emergency-1" if payload.emergency else "1",
        required_approvals=required_approvals,
        due_at=submitted_at
        + timedelta(
            hours=(
                settings.approval_emergency_due_hours
                if payload.emergency
                else settings.approval_due_hours
            )
        ),
        policy_json={
            "version": "emergency-1" if payload.emergency else "1",
            APPROVAL_EVIDENCE_KEY: review_evidence,
            "eligible_roles": ["administrator"] if payload.emergency else ["reviewer"],
            "due_hours": settings.approval_emergency_due_hours
            if payload.emergency
            else settings.approval_due_hours,
            "item_type": item.part_type,
            "emergency": payload.emergency,
            "incident_reference": incident_reference if payload.emergency else None,
            "reviewer_group_id": str(reviewer_group.id) if reviewer_group is not None else None,
            "reviewer_group_name": reviewer_group.name if reviewer_group is not None else None,
            "eligible_user_ids": [str(value) for value in eligible_other_users]
            if eligible_other_users is not None
            else None,
            "delegations": [
                {"grantor_id": str(grantor_id), "delegate_id": str(delegate_id)}
                for grantor_id, delegate_id in delegation_rows
            ],
        },
    )
    db.add(approval)
    db.flush()
    # Owners can change or delete their views at any time; reviewers must see what was submitted.
    db.add_all(
        ModelView(
            revision_id=view.revision_id,
            snapshot_id=view.snapshot_id,
            preview_sha256=view.preview_sha256,
            owner_id=view.owner_id,
            scope="REVIEW",
            approval_request_id=approval.id,
            name=view.name,
            description=view.description,
            state_json=view.state_json,
        )
        for view in checked.views
    )
    db.flush()
    record_audit(
        db,
        actor_id=actor.id,
        action=(
            "revision.emergency_approval_requested"
            if payload.emergency
            else "revision.approval_requested"
        ),
        entity_type="revision_approval_request",
        entity_id=approval.id,
        request_id=request_id,
        details={
            **(audit_details or {}),
            "revision_id": str(revision.id),
            "snapshot_id": str(snapshot.id),
            **({"views": sorted(view.name for view in checked.views)} if checked.views else {}),
            "notified_reviewers": notify_reviewers(
                db,
                approval=approval,
                item=item,
                revision=revision,
                eligible_user_ids=eligible_other_users,
            ),
        },
    )
    return approval


@router.post(
    "/items/{item_id}/revisions/{revision_id}/approval-requests",
    response_model=ApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_approval_request(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    payload: ApprovalRequestCreate,
    request: Request,
    db: Db,
    principal: Actor,
    settings: Config,
) -> ApprovalResponse:
    try:
        approval = create_approval_request(
            db, principal, settings, item_id, revision_id, payload, request.state.request_id
        )
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Revision already has a pending review"
        ) from exc
    db.commit()
    db.refresh(approval)
    views = views_by_request(db, principal, [approval.id])
    return approval_response(approval, views=views.get(approval.id))


@router.get(
    "/items/{item_id}/revisions/{revision_id}/approval-requests",
    response_model=list[ApprovalResponse],
)
def list_approval_requests(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
) -> list[ApprovalResponse]:
    revision = revision_for_item(db, item_id, revision_id, principal)
    snapshot = latest_snapshot(db, revision_id)
    actor = user_for_principal(db, principal)
    values = db.execute(
        select(RevisionApprovalRequest, reviewer_has_decided(actor.id), _approval_count())
        .where(RevisionApprovalRequest.revision_id == revision_id)
        .order_by(RevisionApprovalRequest.requested_at.desc())
    ).all()
    views = views_by_request(db, principal, [value.id for value, _, _ in values])
    responses = []
    for value, decided, count in values:
        status = effective_review_status(db, revision, value, snapshot)
        responses.append(
            approval_response(
                value,
                status,
                approval_count=count,
                can_withdraw=value.status == "PENDING" and value.requested_by == actor.id,
                can_decide=(
                    status == "PENDING"
                    and not decided
                    and actor_is_eligible(value, actor.id, principal.roles)
                ),
                views=views.get(value.id),
            )
        )
    return responses


@router.get("/approval-requests/inbox", response_model=list[ReviewInboxEntry])
def review_inbox(db: Db, principal: Actor) -> list[ReviewInboxEntry]:
    if not principal.can("revision.review"):
        raise HTTPException(status_code=403, detail="Reviewer role required")
    actor = user_for_principal(db, principal)
    newer = aliased(RevisionContentSnapshot)
    superseded = (
        select(newer.id)
        .where(
            newer.revision_id == RevisionContentSnapshot.revision_id,
            newer.sequence > RevisionContentSnapshot.sequence,
        )
        .exists()
    )
    rows = db.execute(
        select(
            RevisionApprovalRequest,
            Revision,
            Item,
            RevisionContentSnapshot,
            superseded,
            _approval_count(),
        )
        .join(Revision, Revision.id == RevisionApprovalRequest.revision_id)
        .join(Item, Item.id == Revision.part_id)
        .join(
            RevisionContentSnapshot,
            RevisionContentSnapshot.id == RevisionApprovalRequest.snapshot_id,
        )
        .where(
            RevisionApprovalRequest.status == "PENDING",
            ~reviewer_has_decided(actor.id),
            item_scope_condition(db, principal),
        )
        .order_by(RevisionApprovalRequest.requested_at.asc())
    ).all()
    views = views_by_request(db, principal, [row[0].id for row in rows])
    notes = open_notes_by_revision(db, principal, {row[1].id for row in rows})
    return [
        ReviewInboxEntry(
            approval=approval_response(
                approval,
                effective_review_status(
                    db,
                    revision,
                    approval,
                    None if has_newer else snapshot,
                ),
                approval_count=count,
                can_decide=True,
                views=views.get(approval.id),
            ),
            item_id=item.id,
            item_number=item.part_number,
            item_name=item.name,
            revision_code=revision.revision_code,
            revision_state=revision.state,
            snapshot_sequence=snapshot.sequence,
            open_notes=notes.get(revision.id, []),
        )
        for approval, revision, item, snapshot, has_newer, count in rows
        if actor_is_eligible(approval, actor.id, principal.roles)
    ]


def require_request_access(db: Session, revision: Revision | None, principal: Principal) -> None:
    """Answer as if the request did not exist to people outside the item's projects."""
    item = db.get(Item, revision.part_id) if revision is not None else None
    if item is None or not can_access_item(db, item, principal):
        raise HTTPException(status_code=404, detail="Approval request not found")


@router.post("/approval-requests/{approval_id}/decision", response_model=ApprovalResponse)
def decide_approval_request(
    approval_id: uuid.UUID,
    payload: ApprovalDecision,
    request: Request,
    db: Db,
    principal: Actor,
) -> ApprovalResponse:
    if not principal.can("revision.review"):
        raise HTTPException(status_code=403, detail="Reviewer role required")
    revision_id = db.scalar(
        select(RevisionApprovalRequest.revision_id).where(RevisionApprovalRequest.id == approval_id)
    )
    if revision_id is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    revision = db.get(Revision, revision_id, with_for_update=True)
    if revision is None:
        raise HTTPException(status_code=409, detail="Approval target no longer exists")
    require_request_access(db, revision, principal)
    approval = db.scalar(
        select(RevisionApprovalRequest)
        .where(RevisionApprovalRequest.id == approval_id)
        .with_for_update()
    )
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if approval.status != "PENDING":
        raise HTTPException(status_code=409, detail="Approval request is no longer pending")
    actor = user_for_principal(db, principal)
    if approval.policy_json.get("emergency") is True and approval.due_at <= datetime.now(UTC):
        create_overdue_approval_escalations(
            db, actor_id=actor.id, request_id=request.state.request_id
        )
        db.commit()
        raise HTTPException(status_code=409, detail="Emergency approval request has expired")
    if actor.id == approval.requested_by:
        raise HTTPException(
            status_code=409, detail="Requester cannot approve or reject own request"
        )
    if not actor_is_eligible(approval, actor.id, principal.roles):
        raise HTTPException(status_code=403, detail="Reviewer is not assigned to this request")
    prior_decision = db.scalar(
        select(RevisionApprovalDecision.id).where(
            RevisionApprovalDecision.approval_request_id == approval.id,
            RevisionApprovalDecision.decided_by == actor.id,
        )
    )
    if prior_decision is not None:
        raise HTTPException(status_code=409, detail="Reviewer already decided this request")
    current_snapshot = latest_snapshot(db, approval.revision_id)
    if effective_review_status(db, revision, approval, current_snapshot) == "STALE":
        mark_stale(db, approval, current_snapshot, request.state.request_id, actor.id)
        db.commit()
        raise HTTPException(
            status_code=409,
            detail="Approval request is stale after its content or evidence changed",
        )
    if (
        payload.decision == "APPROVED"
        and revision.state == "READY_WITH_WARNINGS"
        and not payload.warnings_acknowledged
    ):
        raise HTTPException(
            status_code=409,
            detail="Approval must explicitly acknowledge revision processing warnings",
        )
    open_notes = (
        confirmed_open_notes(db, revision.id, payload.open_note_ids)
        if payload.decision == "APPROVED"
        else []
    )
    decision = RevisionApprovalDecision(
        approval_request_id=approval.id,
        decision=payload.decision,
        comment=payload.comment,
        warnings_acknowledged=payload.warnings_acknowledged,
        decided_by=actor.id,
    )
    db.add(decision)
    approved_count = db.scalar(
        select(func.count())
        .select_from(RevisionApprovalDecision)
        .where(
            RevisionApprovalDecision.approval_request_id == approval.id,
            RevisionApprovalDecision.decision == "APPROVED",
        )
    ) or 0
    if payload.decision == "REJECTED" or approved_count >= approval.required_approvals:
        approval.status = payload.decision
        approval.decision_comment = payload.comment
        approval.warnings_acknowledged = payload.warnings_acknowledged
        approval.decided_by = actor.id
        approval.decided_at = datetime.now(UTC)
    item = db.get(Item, revision.part_id) if revision is not None else None
    if revision is None or item is None:
        raise HTTPException(status_code=409, detail="Approval target no longer exists")
    requester_notified = notify_requester_of_decision(
        db,
        approval=approval,
        item=item,
        revision=revision,
        reviewer_id=actor.id,
        decision=payload.decision,
        approval_count=int(approved_count),
    )
    is_terminal = approval.status in {"APPROVED", "REJECTED"}
    if is_terminal and approval.policy_json.get("emergency") is True:
        audit_action = f"revision.emergency_approval_{payload.decision.lower()}"
    elif is_terminal:
        audit_action = f"revision.approval_{payload.decision.lower()}"
    else:
        audit_action = "revision.approval_recorded"
    record_audit(
        db,
        actor_id=actor.id,
        action=audit_action,
        entity_type="revision_approval_request",
        entity_id=approval.id,
        request_id=request.state.request_id,
        details={
            "revision_id": str(approval.revision_id),
            "snapshot_id": str(approval.snapshot_id),
            "decision": payload.decision,
            "approval_count": int(approved_count),
            "required_approvals": approval.required_approvals,
            "requester_notified": requester_notified,
            **({"open_notes": open_notes} if open_notes else {}),
        },
    )
    db.commit()
    db.refresh(approval)
    views = views_by_request(db, principal, [approval.id])
    return approval_response(
        approval, approval_count=int(approved_count), views=views.get(approval.id)
    )


@router.post("/approval-requests/{approval_id}/withdraw", response_model=ApprovalResponse)
def withdraw_approval_request(
    approval_id: uuid.UUID,
    request: Request,
    db: Db,
    principal: Actor,
) -> ApprovalResponse:
    require_engineer(principal)
    approval = db.scalar(
        select(RevisionApprovalRequest)
        .where(RevisionApprovalRequest.id == approval_id)
        .with_for_update()
    )
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    actor = user_for_principal(db, principal)
    # People can take back their own request, even after they left the project.
    if approval.requested_by != actor.id:
        require_request_access(db, db.get(Revision, approval.revision_id), principal)
    if approval.status != "PENDING":
        raise HTTPException(status_code=409, detail="Only a pending request can be withdrawn")
    if approval.requested_by != actor.id:
        raise HTTPException(status_code=403, detail="Only the requester can withdraw this request")
    approval.status = "WITHDRAWN"
    approval.decided_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=actor.id,
        action="revision.approval_withdrawn",
        entity_type="revision_approval_request",
        entity_id=approval.id,
        request_id=request.state.request_id,
        details={
            "revision_id": str(approval.revision_id),
            "snapshot_id": str(approval.snapshot_id),
        },
    )
    db.commit()
    db.refresh(approval)
    views = views_by_request(db, principal, [approval.id])
    return approval_response(approval, views=views.get(approval.id))
