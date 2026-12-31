"""Engineering change intake, implementation tasks, and coordinated revision release."""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Literal, NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import ColumnElement, and_, exists, not_, or_, select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import can_read_revision, where_used
from modelryx.api.items import item_revision_response, readable_item_revision
from modelryx.comparison.service import create_comparison
from modelryx.core.access import readable_revision_condition
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.core.roles import holds_permission_condition, user_has_permission
from modelryx.models import (
    ChangeRequest,
    EngineeringChange,
    EngineeringChangeRevision,
    EngineeringChangeSubmission,
    Item,
    Revision,
    RevisionContentSnapshot,
    RevisionRelease,
    User,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.change_requests import can_read_request, request_items
from modelryx.services.release_evidence import capture_evidence, evidence_hash, validation_evidence
from modelryx.services.revision_release import (
    can_release_revision,
    check_revision_release,
    release_revision,
    release_warning,
)

router = APIRouter(prefix="/api/v1/engineering-changes", tags=["engineering-changes"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Priority = Literal["LOW", "NORMAL", "HIGH", "URGENT"]
ChangeStatus = Literal["DRAFT", "IN_REVIEW", "RELEASED", "CLOSED", "CANCELLED"]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RevisionTarget(Payload):
    item_id: uuid.UUID
    before_revision_id: uuid.UUID | None = None
    after_revision_id: uuid.UUID
    impact: Notes
    baseline_override_reason: Notes | None = None


class TaskDraft(Payload):
    id: uuid.UUID | None = None
    title: Title
    assignee_id: uuid.UUID
    due_on: date | None = None


class ChangeDraft(Payload):
    title: Title
    reason: Notes
    priority: Priority = "NORMAL"
    owner_id: uuid.UUID | None = None
    effective_on: date | None = None
    effectivity_note: Notes | None = None
    stock_disposition: Notes | None = None
    revisions: list[RevisionTarget] = Field(default_factory=list, max_length=32)
    tasks: list[TaskDraft] = Field(default_factory=list, max_length=50)


class Verification(Payload):
    note: Notes


class PackageDecision(Payload):
    submission_id: uuid.UUID
    decision: Literal["APPROVED", "REJECTED"]
    note: Notes


class ReleaseBlocker(NamedTuple):
    message: str
    section: Literal["package", "tasks", "revisions"]
    revision_id: uuid.UUID | None = None


def _load(db: Session, change_id: uuid.UUID, *, lock: bool = False) -> EngineeringChange:
    change = db.get(EngineeringChange, change_id, with_for_update=lock)
    if change is None:
        raise HTTPException(status_code=404, detail="Engineering change not found")
    return change


def _targets(db: Session, change_id: uuid.UUID) -> list[EngineeringChangeRevision]:
    return list(
        db.scalars(
            select(EngineeringChangeRevision)
            .where(EngineeringChangeRevision.change_id == change_id)
            .order_by(EngineeringChangeRevision.item_id)
        )
    )


def _read_targets(db: Session, change_id: uuid.UUID, principal: Principal):
    result = []
    for target in _targets(db, change_id):
        after = readable_item_revision(db, target.item_id, target.after_revision_id, principal)
        before = (
            readable_item_revision(db, target.item_id, target.before_revision_id, principal)
            if target.before_revision_id
            else None
        )
        result.append((target, before, after))
    return result


def _readable_change_condition(db: Session, principal: Principal) -> ColumnElement[bool]:
    """SQL form of :func:`_read_targets`: every revision of the change is readable."""
    readable = readable_revision_condition(db, principal)
    return and_(
        *(
            ~exists(
                select(EngineeringChangeRevision.id)
                .join(Revision, Revision.id == revision_id)
                .join(Item, Item.id == EngineeringChangeRevision.item_id)
                .where(
                    EngineeringChangeRevision.change_id == EngineeringChange.id,
                    not_(readable),
                )
                .correlate(EngineeringChange)
            )
            for revision_id in (
                EngineeringChangeRevision.after_revision_id,
                EngineeringChangeRevision.before_revision_id,
            )
        )
    )


def _can_manage(change: EngineeringChange, principal: Principal, actor: User) -> bool:
    return principal.can("system.administer") or actor.id in {change.owner_id, change.created_by}


def _require_manager(change: EngineeringChange, principal: Principal, actor: User) -> None:
    require_change_participant(principal)
    if not _can_manage(change, principal, actor):
        raise HTTPException(
            status_code=403, detail="Only the change owner or requester can edit it"
        )


def require_change_participant(principal: Principal) -> None:
    """Designers and reviewers take part in engineering changes."""
    if not (principal.can("item.author") or principal.can("revision.review")):
        raise HTTPException(status_code=403, detail="Designer or reviewer role required")


def can_read_changes(principal: Principal) -> bool:
    """Designers and reviewers take part; administrators read everything, changes included."""
    return (
        principal.can("item.author")
        or principal.can("revision.review")
        or principal.can("system.administer")
    )


def require_change_reader(principal: Principal) -> None:
    if not can_read_changes(principal):
        raise HTTPException(
            status_code=403, detail="Designer, reviewer or administrator role required"
        )


def _participant(db: Session, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if (
        user is None
        or not user.is_active
        or not (
            user_has_permission(user, "item.author")
            or user_has_permission(user, "revision.review")
        )
    ):
        raise HTTPException(status_code=422, detail="Select an active engineering user")
    return user


def _event(
    db: Session,
    request: Request,
    change: EngineeringChange,
    actor: User,
    action: str,
    details: dict | None = None,
) -> None:
    record_audit(
        db,
        actor_id=actor.id,
        action=f"engineering_change.{action}",
        entity_type="engineering_change",
        entity_id=change.id,
        request_id=request.state.request_id,
        details={"number": change.number, "status": change.status, **(details or {})},
    )


def _summary(change: EngineeringChange) -> dict:
    return {
        "id": change.id,
        "number": change.number,
        "title": change.title,
        "priority": change.priority,
        "status": change.status,
        "owner_id": change.owner_id,
        "created_by": change.created_by,
        "updated_at": change.updated_at,
        "effective_on": change.effective_on,
    }


def _submission(db: Session, change: EngineeringChange) -> EngineeringChangeSubmission | None:
    if change.submitted_at is None:
        return None
    return db.scalar(select(EngineeringChangeSubmission).where(
        EngineeringChangeSubmission.change_id == change.id,
        EngineeringChangeSubmission.submitted_at == change.submitted_at,
    ))


def _can_review_package(
    change: EngineeringChange, submission: EngineeringChangeSubmission, principal: Principal,
    actor: User,
) -> bool:
    return principal.can("revision.review") and actor.id not in {
        change.created_by, change.owner_id, submission.submitted_by,
    }


def _source_request(
    db: Session, change: EngineeringChange, principal: Principal, actor: User, item_ids: set
) -> dict | None:
    """The change request that led to this order, with the items that the order leaves out."""
    source = db.scalar(select(ChangeRequest).where(ChangeRequest.change_id == change.id))
    if source is None or not can_read_request(db, source, principal, actor.id):
        return None
    return {
        "id": source.id,
        "number": source.number,
        "title": source.title,
        "items_left_out": [
            {"item_id": item.id, "item_number": item.part_number}
            for _, item in request_items(db, source.id)
            if item.id not in item_ids
        ],
    }


def _production_baseline(db: Session, item_id: uuid.UUID) -> dict | None:
    released = db.scalar(
        select(Revision)
        .where(Revision.part_id == item_id, Revision.lifecycle_state == "RELEASED")
        .order_by(Revision.released_at.desc().nulls_last(), Revision.id)
        .limit(1)
    )
    if released is None:
        return None
    release = db.get(RevisionRelease, released.id)
    snapshot_id = release.snapshot_id if release else latest_content_snapshot_id(db, released.id)
    return {
        "revision_id": str(released.id),
        "revision_code": released.revision_code,
        "snapshot_id": str(snapshot_id) if snapshot_id else None,
    }


def _package_release_blocker(
    change: EngineeringChange, submission: EngineeringChangeSubmission | None,
) -> ReleaseBlocker | None:
    if change.status != "IN_REVIEW":
        return ReleaseBlocker("Submit the change before release", "package")
    if submission is None:
        return ReleaseBlocker("Return the change to draft and submit a package", "package")
    if submission.decision != "APPROVED":
        return ReleaseBlocker("The change package needs independent approval", "package")
    if any(not task["completed_at"] for task in change.tasks_json):
        return ReleaseBlocker("Complete all implementation tasks before release", "tasks")
    return None


def _detail(db: Session, change: EngineeringChange, principal: Principal, actor: User) -> dict:
    submission = _submission(db, change)
    owner = db.get(User, change.owner_id)
    submitted = submission.package_json["revisions"] if submission else {}
    package_review = None
    if submission:
        reviewer = db.get(User, submission.decided_by) if submission.decided_by else None
        package_review = {
            "submission_id": submission.id,
            "status": submission.decision or "PENDING",
            "submitted_at": submission.submitted_at,
            "decided_at": submission.decided_at,
            "decided_by_name": reviewer.display_name if reviewer else None,
            "note": submission.decision_note,
        }
    revisions = []
    targets = _read_targets(db, change.id, principal)
    can_release = principal.can("revision.review") or (
        _can_manage(change, principal, actor)
        and bool(targets)
        and all(can_release_revision(after, principal, actor.id) for _, _, after in targets)
    )
    release_blocker = None
    pinned_ids: set[str] = set()
    if can_release and change.status == "IN_REVIEW":
        release_blocker = _package_release_blocker(change, submission)
        if not targets:
            release_blocker = ReleaseBlocker("The change has no resulting revisions", "revisions")
    for target, before, after in targets:
        item = db.get(Item, target.item_id)
        if can_release and change.status == "IN_REVIEW" and release_blocker is None:
            try:
                _, after_evidence, _ = check_revision_release(
                    db, item, after, require_approval=True,
                    expected_snapshot_id=target.after_snapshot_id,
                    expected_evidence_hash=target.after_evidence_hash,
                    change_id=change.id,
                )
                pinned_ids.update(after_evidence["revisions"])
            except HTTPException as exc:
                release_blocker = ReleaseBlocker(
                    f"{item.part_number} · Revision {after.revision_code}: {exc.detail}",
                    "revisions",
                    after.id,
                )
        snapshot = (
            db.get(RevisionContentSnapshot, target.after_snapshot_id)
            if target.after_snapshot_id
            else None
        )
        evidence = submitted.get(str(target.item_id), {})
        parents = []
        for parent in evidence.get("released_parents", []):
            parent_revision = db.get(Revision, uuid.UUID(parent["revision_id"]))
            if parent_revision and can_read_revision(db, parent_revision, principal):
                parents.append(parent)
        revisions.append(
            {
                "item_id": target.item_id,
                "item_number": item.part_number,
                "item_name": item.name,
                "impact": target.impact,
                "baseline_override_reason": target.baseline_override_reason,
                "production_baseline": (
                    _production_baseline(db, target.item_id) if change.status == "DRAFT"
                    else evidence.get("production_baseline")
                ),
                "released_parents": parents,
                "impact_warnings": evidence.get("impact_warnings", []),
                "before_revision_id": target.before_revision_id,
                "before_revision_code": before.revision_code if before else None,
                "before_snapshot_id": target.before_snapshot_id,
                "after_revision_id": target.after_revision_id,
                "after_revision_code": after.revision_code,
                "after_snapshot_id": target.after_snapshot_id,
                "comparison_id": target.comparison_id,
                "validation": validation_evidence(db, snapshot) if snapshot else None,
                "approval_status": item_revision_response(after, db=db).approval_status,
                "snapshot_changed": target.after_snapshot_id is not None
                and latest_content_snapshot_id(db, after.id) != target.after_snapshot_id,
            }
        )
    return {
        **_summary(change),
        "owner_name": owner.display_name,
        "reason": change.reason,
        "effectivity_note": change.effectivity_note,
        "stock_disposition": change.stock_disposition,
        "verification_note": change.verification_note,
        "created_at": change.created_at,
        "submitted_at": change.submitted_at,
        "released_at": change.released_at,
        "closed_at": change.closed_at,
        "change_request": _source_request(
            db, change, principal, actor, {target.item_id for target, _, _ in targets}
        ),
        "package_review": package_review,
        "can_review_package": bool(
            change.status == "IN_REVIEW" and submission and submission.decision is None
            and _can_review_package(change, submission, principal, actor)
        ),
        "revisions": revisions,
        "tasks": [
            {
                **task,
                "can_complete": str(actor.id) == task["assignee_id"]
                or principal.can("system.administer"),
            }
            for task in change.tasks_json
        ],
        "can_manage": _can_manage(change, principal, actor),
        "can_release": can_release,
        "release_blocker": release_blocker.message if release_blocker else None,
        "release_blocker_source": (
            {"section": release_blocker.section, "revision_id": release_blocker.revision_id}
            if release_blocker
            else None
        ),
        # Known only when nothing blocks the release, which is still possible then.
        "release_warning": (
            release_warning(db, pinned_ids, {after.id for _, _, after in targets}, principal)
            if pinned_ids and release_blocker is None
            else None
        ),
    }


def _write_draft(
    db: Session, change: EngineeringChange, payload: ChangeDraft, principal: Principal, actor: User
) -> None:
    item_ids = {row.item_id for row in payload.revisions}
    if len(item_ids) != len(payload.revisions):
        raise HTTPException(status_code=422, detail="Choose one resulting revision per item")
    targets = []
    for entry in payload.revisions:
        after = readable_item_revision(db, entry.item_id, entry.after_revision_id, principal)
        if after.lifecycle_state != "WORKING":
            raise HTTPException(status_code=409, detail="Choose a working resulting revision")
        if entry.before_revision_id == entry.after_revision_id:
            raise HTTPException(
                status_code=422, detail="Before and resulting revisions must differ"
            )
        if entry.before_revision_id is not None:
            readable_item_revision(db, entry.item_id, entry.before_revision_id, principal)
        targets.append(EngineeringChangeRevision(change_id=change.id, **entry.model_dump()))

    prior_tasks = {task["id"]: task for task in change.tasks_json or []}
    tasks = []
    task_ids: set[str] = set()
    for task in payload.tasks:
        assignee = _participant(db, task.assignee_id)
        values = task.model_dump(mode="json")
        task_id = str(task.id or uuid.uuid4())
        if task_id in task_ids or (task.id is not None and task_id not in prior_tasks):
            raise HTTPException(status_code=422, detail="Invalid or duplicate task identity")
        task_ids.add(task_id)
        prior = prior_tasks.get(task_id, {})
        same_assignment = prior.get("title") == task.title and prior.get("assignee_id") == str(
            task.assignee_id
        )
        tasks.append(
            {
                **values,
                "id": task_id,
                "assignee_name": assignee.display_name,
                "completed_at": prior.get("completed_at") if same_assignment else None,
                "completed_by": prior.get("completed_by") if same_assignment else None,
            }
        )

    change.owner_id = _participant(db, payload.owner_id or change.owner_id or actor.id).id
    change.title = payload.title
    change.reason = payload.reason
    change.priority = payload.priority
    change.effective_on = payload.effective_on
    change.effectivity_note = payload.effectivity_note
    change.stock_disposition = payload.stock_disposition
    change.tasks_json = tasks
    change.updated_at = datetime.now(UTC)
    for previous in _targets(db, change.id):
        db.delete(previous)
    db.flush()
    db.add_all(targets)
    db.flush()


@router.get("/assignees")
def assignees(db: Db, principal: Actor) -> list[dict]:
    require_change_participant(principal)
    return [
        {"id": user.id, "display_name": user.display_name}
        for user in db.scalars(
            select(User)
            .where(
                User.is_active.is_(True),
                or_(
                    holds_permission_condition("item.author"),
                    holds_permission_condition("revision.review"),
                ),
            )
            .order_by(User.display_name, User.id)
        )
    ]


@router.get("")
def list_changes(
    db: Db,
    principal: Actor,
    status_filter: Annotated[ChangeStatus | None, Query(alias="status")] = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    require_change_reader(principal)
    # Leave out hidden changes before cutting the page, or a page could be short or empty.
    query = (
        select(EngineeringChange)
        .where(_readable_change_condition(db, principal))
        .order_by(EngineeringChange.updated_at.desc(), EngineeringChange.id)
    )
    if status_filter:
        query = query.where(EngineeringChange.status == status_filter)
    return [_summary(change) for change in db.scalars(query.limit(limit).offset(offset))]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_change(payload: ChangeDraft, request: Request, db: Db, principal: Actor) -> dict:
    require_change_participant(principal)
    actor = user_for_principal(db, principal)
    change = open_draft(db, request, payload, principal, actor)
    db.commit()
    return _detail(db, change, principal, actor)


def open_draft(
    db: Session, request: Request, payload: ChangeDraft, principal: Principal, actor: User
) -> EngineeringChange:
    """Create a draft change order. The caller checks the role and commits."""
    identifier = uuid.uuid4()
    change = EngineeringChange(
        id=identifier,
        number=f"ECO-{identifier.hex[:16].upper()}",
        title=payload.title,
        reason=payload.reason,
        priority=payload.priority,
        owner_id=actor.id,
        created_by=actor.id,
        tasks_json=[],
    )
    db.add(change)
    db.flush()
    _write_draft(db, change, payload, principal, actor)
    _event(db, request, change, actor, "created")
    return change


@router.get("/{change_id}")
def read_change(change_id: uuid.UUID, db: Db, principal: Actor) -> dict:
    require_change_reader(principal)
    return _detail(db, _load(db, change_id), principal, user_for_principal(db, principal))


@router.put("/{change_id}")
def update_change(
    change_id: uuid.UUID, payload: ChangeDraft, request: Request, db: Db, principal: Actor
) -> dict:
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    _require_manager(change, principal, actor)
    if change.status != "DRAFT":
        raise HTTPException(status_code=409, detail="Return the change to draft before editing it")
    _read_targets(db, change.id, principal)
    _write_draft(db, change, payload, principal, actor)
    _event(db, request, change, actor, "updated")
    db.commit()
    return _detail(db, change, principal, actor)


@router.post("/{change_id}/submit")
def submit_change(change_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> dict:
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    _require_manager(change, principal, actor)
    if change.status != "DRAFT":
        raise HTTPException(status_code=409, detail="Only a draft change can be submitted")
    targets = _read_targets(db, change.id, principal)
    if not targets:
        raise HTTPException(status_code=409, detail="Add a resulting revision before submission")
    revisions = {
        revision.id: revision
        for _, before, after in targets
        for revision in (before, after)
        if revision is not None
    }
    for revision_id in sorted(revisions):
        db.refresh(revisions[revision_id], with_for_update=True)
    submitted_revisions = {}
    for target, before, after in targets:
        item = db.get(Item, target.item_id)
        if (
            after.lifecycle_state != "WORKING"
            or after.state not in {"READY", "READY_WITH_WARNINGS"}
            or item.current_revision_id != after.id
        ):
            raise HTTPException(
                status_code=409, detail="Resulting revisions must be current, working and ready"
            )
        other = db.scalar(
            select(EngineeringChangeRevision.id)
            .join(EngineeringChange, EngineeringChange.id == EngineeringChangeRevision.change_id)
            .where(
                EngineeringChangeRevision.after_revision_id == after.id,
                EngineeringChange.status == "IN_REVIEW",
                EngineeringChange.id != change.id,
            )
            .limit(1)
        )
        if other is not None:
            raise HTTPException(status_code=409, detail="A revision is in another active change")
        requested_before_id = target.before_revision_id
        production = _production_baseline(db, target.item_id)
        released_parents = []
        impact_warnings = []
        if production is not None:
            production_id = uuid.UUID(production["revision_id"])
            if before is None:
                before = readable_item_revision(db, target.item_id, production_id, principal)
                target.before_revision_id = production_id
            if before.id != production_id and not target.baseline_override_reason:
                raise HTTPException(
                    status_code=422,
                    detail=f"Explain why {item.part_number} uses a different comparison baseline",
                )
            impact = where_used(production_id, db, principal, scope="released")
            parent_ids = [row.parent_revision.id for row in impact.items]
            parent_snapshots = (
                {
                    revision_id: str(snapshot_id)
                    for revision_id, snapshot_id in db.execute(
                        select(RevisionRelease.revision_id, RevisionRelease.snapshot_id).where(
                            RevisionRelease.revision_id.in_(parent_ids)
                        )
                    )
                }
                if parent_ids
                else {}
            )
            released_parents = [
                {
                    "item_id": str(row.parent_part.id),
                    "item_number": row.parent_part.part_number,
                    "revision_id": str(row.parent_revision.id),
                    "revision_code": row.parent_revision.revision_code,
                    "snapshot_id": parent_snapshots.get(row.parent_revision.id),
                    "total_quantity": row.total_quantity,
                }
                for row in impact.items
            ]
            impact_warnings = impact.warnings
        target.after_snapshot_id = latest_content_snapshot_id(db, after.id)
        target.before_snapshot_id = latest_content_snapshot_id(db, before.id) if before else None
        if production and str(target.before_revision_id) == production["revision_id"] and (
            str(target.before_snapshot_id) != production["snapshot_id"]
        ):
            raise HTTPException(
                status_code=409, detail=f"Released content for {item.part_number} is unavailable"
            )
        if target.after_snapshot_id is None or (before and target.before_snapshot_id is None):
            raise HTTPException(
                status_code=409, detail="Change revisions must have content snapshots"
            )
        snapshot = db.get(RevisionContentSnapshot, target.after_snapshot_id)
        target.after_evidence_hash = evidence_hash(capture_evidence(db, after, snapshot))
        if before is not None:
            comparison, _ = create_comparison(
                db,
                principal,
                target.item_id,
                before.id,
                after.id,
                [
                    "METADATA",
                    "PHYSICAL_PROPERTIES",
                    "FILES",
                    "GEOMETRY",
                    "FEATURES",
                    "BOM",
                    "DRAWING",
                ],
            )
            target.comparison_id = comparison.id
        submitted_revisions[str(target.item_id)] = {
            "production_baseline": production,
            "requested_before_revision_id": (
                str(requested_before_id) if requested_before_id else None
            ),
            "before_revision_id": str(before.id) if before else None,
            "before_snapshot_id": str(target.before_snapshot_id) if before else None,
            "after_revision_id": str(after.id),
            "after_snapshot_id": str(target.after_snapshot_id),
            "after_evidence_hash": target.after_evidence_hash,
            "comparison_id": str(target.comparison_id) if target.comparison_id else None,
            "baseline_override_reason": target.baseline_override_reason,
            "impact": target.impact,
            "released_parents": released_parents,
            "impact_warnings": impact_warnings,
        }

    change.status = "IN_REVIEW"
    change.submitted_at = change.updated_at = datetime.now(UTC)
    submission = EngineeringChangeSubmission(
        id=uuid.uuid4(),
        change_id=change.id,
        submitted_at=change.submitted_at,
        submitted_by=actor.id,
        package_json={
            "title": change.title,
            "reason": change.reason,
            "priority": change.priority,
            "owner_id": str(change.owner_id),
            "effective_on": change.effective_on.isoformat() if change.effective_on else None,
            "effectivity_note": change.effectivity_note,
            "stock_disposition": change.stock_disposition,
            "revisions": submitted_revisions,
            "tasks": [
                {key: task[key] for key in ("id", "title", "assignee_id", "due_on")}
                for task in change.tasks_json
            ],
        },
    )
    db.add(submission)
    _event(
        db,
        request,
        change,
        actor,
        "submitted",
        {
            "submission_id": str(submission.id),
            "package_hash": evidence_hash(submission.package_json),
            "revisions": [
                {
                    "before_snapshot_id": str(target.before_snapshot_id)
                    if target.before_snapshot_id
                    else None,
                    "after_snapshot_id": str(target.after_snapshot_id),
                    "comparison_id": str(target.comparison_id) if target.comparison_id else None,
                }
                for target, _, _ in targets
            ],
        },
    )
    db.commit()
    return _detail(db, change, principal, actor)


@router.post("/{change_id}/package-review")
def decide_package(
    change_id: uuid.UUID, payload: PackageDecision, request: Request, db: Db, principal: Actor,
) -> dict:
    require_change_participant(principal)
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    _read_targets(db, change.id, principal)
    submission = _submission(db, change)
    if change.status != "IN_REVIEW" or submission is None or submission.id != payload.submission_id:
        raise HTTPException(status_code=409, detail="This change package is no longer in review")
    if not _can_review_package(change, submission, principal, actor):
        raise HTTPException(
            status_code=403, detail="An independent reviewer must decide the package"
        )
    if submission.decision is not None:
        raise HTTPException(status_code=409, detail="This change package already has a decision")
    submission.decision = payload.decision
    submission.decision_note = payload.note
    submission.decided_by = actor.id
    submission.decided_at = change.updated_at = datetime.now(UTC)
    _event(db, request, change, actor, "package_decided", {
        "submission_id": str(submission.id),
        "decision": payload.decision,
        "note": payload.note,
        "package_hash": evidence_hash(submission.package_json),
    })
    db.commit()
    return _detail(db, change, principal, actor)


@router.post("/{change_id}/tasks/{task_id}/complete")
def complete_task(
    change_id: uuid.UUID, task_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> dict:
    require_change_participant(principal)
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    _read_targets(db, change.id, principal)
    if change.status not in {"DRAFT", "IN_REVIEW"}:
        raise HTTPException(status_code=409, detail="Implementation tasks are closed")
    task = next((row for row in change.tasks_json if row["id"] == str(task_id)), None)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task["assignee_id"] != str(actor.id) and not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Only the assignee can complete this task")
    if not task["completed_at"]:
        now = datetime.now(UTC)
        completed = {**task, "completed_at": now.isoformat(), "completed_by": str(actor.id)}
        change.tasks_json = [
            completed if row["id"] == str(task_id) else row for row in change.tasks_json
        ]
        change.updated_at = now
        _event(db, request, change, actor, "task_completed", {"task_id": str(task_id)})
        db.commit()
    return _detail(db, change, principal, actor)


@router.post("/{change_id}/release")
def release_change(change_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> dict:
    require_change_participant(principal)
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    if not principal.can("revision.review"):
        _require_manager(change, principal, actor)
    if change.status in {"RELEASED", "CLOSED"}:
        return _detail(db, change, principal, actor)
    submission = _submission(db, change)
    blocker = _package_release_blocker(change, submission)
    if blocker:
        raise HTTPException(status_code=409, detail=blocker.message)
    targets = _read_targets(db, change.id, principal)
    if not targets:
        raise HTTPException(status_code=409, detail="The change has no resulting revisions")
    for target, _, after in sorted(targets, key=lambda entry: entry[0].after_revision_id):
        release_revision(
            db,
            target.item_id,
            after.id,
            principal,
            actor.id,
            request.state.request_id,
            require_approval=True,
            expected_snapshot_id=target.after_snapshot_id,
            expected_evidence_hash=target.after_evidence_hash,
            change_id=change.id,
        )
    change.status = "RELEASED"
    change.released_at = change.updated_at = datetime.now(UTC)
    _event(db, request, change, actor, "released", {"submission_id": str(submission.id)})
    db.commit()
    return _detail(db, change, principal, actor)


@router.post("/{change_id}/close")
def close_change(
    change_id: uuid.UUID, payload: Verification, request: Request, db: Db, principal: Actor
) -> dict:
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    _require_manager(change, principal, actor)
    _read_targets(db, change.id, principal)
    if change.status != "RELEASED":
        raise HTTPException(status_code=409, detail="Release the change before closing it")
    change.status = "CLOSED"
    change.verification_note = payload.note
    change.closed_at = change.updated_at = datetime.now(UTC)
    _event(db, request, change, actor, "closed")
    db.commit()
    return _detail(db, change, principal, actor)


@router.post("/{change_id}/{action}")
def return_or_cancel_change(
    change_id: uuid.UUID,
    action: Literal["return-to-draft", "cancel"],
    request: Request,
    db: Db,
    principal: Actor,
) -> dict:
    change = _load(db, change_id, lock=True)
    actor = user_for_principal(db, principal)
    _require_manager(change, principal, actor)
    _read_targets(db, change.id, principal)
    valid_statuses = {"IN_REVIEW"} if action == "return-to-draft" else {"DRAFT", "IN_REVIEW"}
    if change.status not in valid_statuses:
        raise HTTPException(status_code=409, detail="This change can no longer be modified")
    submission = _submission(db, change)
    change.status = "DRAFT" if action == "return-to-draft" else "CANCELLED"
    change.updated_at = datetime.now(UTC)
    if change.status == "DRAFT":
        change.submitted_at = None
        for target in _targets(db, change.id):
            if submission:
                requested = submission.package_json["revisions"][str(target.item_id)][
                    "requested_before_revision_id"
                ]
                target.before_revision_id = uuid.UUID(requested) if requested else None
            target.before_snapshot_id = None
            target.after_snapshot_id = None
            target.comparison_id = None
            target.after_evidence_hash = None
    _event(
        db, request, change, actor,
        "returned_to_draft" if change.status == "DRAFT" else "cancelled",
        {"submission_id": str(submission.id)} if submission else None,
    )
    db.commit()
    return _detail(db, change, principal, actor)
