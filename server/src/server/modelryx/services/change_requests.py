"""Rules of change requests: who may read them, the approval stages, and who is told.

An administrator sets the stages (``change_request.stages`` in the application settings). They
are copied to a request when it is submitted, so a later change of the settings leaves requests
in review as they are. The stages run one after another. Who may decide is looked up when it is
needed, so a new member of a group can decide on a stage that already waits.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, exists, or_, select, true
from sqlalchemy.orm import Session

from modelryx.core.access import (
    can_access_item,
    is_administrator,
    item_reader_condition,
    item_scope_condition,
)
from modelryx.core.auth import Principal
from modelryx.core.roles import REVIEW, holds_permission_condition
from modelryx.models import (
    ApplicationSetting,
    ApprovalReviewerDelegation,
    ChangeRequest,
    ChangeRequestDecision,
    ChangeRequestItem,
    ChangeRequestStage,
    Item,
    User,
    UserGroup,
    UserNotification,
)
from modelryx.models.common import utcnow
from modelryx.services.notifications import (
    CHANGE_REQUEST_DECIDED,
    CHANGE_REQUEST_SUBMITTED,
    add_notification,
    queue_webhooks,
)

STAGES_KEY = "change_request.stages"
MAX_STAGES = 5


# --- stage settings -------------------------------------------------------------------


@dataclass(frozen=True)
class StageSetting:
    name: str
    group_id: uuid.UUID | None
    required_approvals: int

    def stored(self) -> dict:
        return {
            "name": self.name,
            "group_id": str(self.group_id) if self.group_id else None,
            "required_approvals": self.required_approvals,
        }


DEFAULT_STAGES = (StageSetting("Engineering review", None, 1),)


def read_stage_settings(db: Session) -> list[StageSetting]:
    row = db.get(ApplicationSetting, STAGES_KEY)
    if row is None:
        return list(DEFAULT_STAGES)
    return [
        StageSetting(
            entry["name"],
            uuid.UUID(entry["group_id"]) if entry["group_id"] else None,
            entry["required_approvals"],
        )
        for entry in json.loads(row.value)
    ]


def write_stage_settings(db: Session, stages: Sequence[StageSetting], actor_id: uuid.UUID) -> None:
    value = json.dumps([stage.stored() for stage in stages], ensure_ascii=False)
    row = db.get(ApplicationSetting, STAGES_KEY)
    if row is None:
        db.add(ApplicationSetting(key=STAGES_KEY, value=value, updated_by=actor_id))
    else:
        row.value = value
        row.updated_by = actor_id
        row.updated_at = utcnow()


# --- access ---------------------------------------------------------------------------


def readable_request_condition(
    db: Session, principal: Principal, user_id: uuid.UUID
) -> ColumnElement[bool]:
    """SQL: a request is read by everyone who can open all its items, once it was submitted.

    A draft that was never submitted belongs to its author.
    """
    if is_administrator(principal):
        return true()
    hidden_item = (
        exists()
        .where(
            ChangeRequestItem.request_id == ChangeRequest.id,
            Item.id == ChangeRequestItem.item_id,
            ~item_scope_condition(db, principal),
        )
        .correlate(ChangeRequest)
    )
    return and_(
        ~hidden_item,
        or_(ChangeRequest.round > 0, ChangeRequest.created_by == user_id),
    )


def request_items(db: Session, request_id: uuid.UUID) -> list[tuple[ChangeRequestItem, Item]]:
    return [
        (row, item)
        for row, item in db.execute(
            select(ChangeRequestItem, Item)
            .join(Item, Item.id == ChangeRequestItem.item_id)
            .where(ChangeRequestItem.request_id == request_id)
            .order_by(ChangeRequestItem.position)
        )
    ]


def can_read_request(
    db: Session, change_request: ChangeRequest, principal: Principal, user_id: uuid.UUID
) -> bool:
    if is_administrator(principal):
        return True
    if change_request.round == 0 and change_request.created_by != user_id:
        return False
    return all(
        can_access_item(db, item, principal) for _, item in request_items(db, change_request.id)
    )


# --- stages ---------------------------------------------------------------------------


def request_stages(
    db: Session, request_id: uuid.UUID, round_number: int | None = None
) -> list[ChangeRequestStage]:
    query = select(ChangeRequestStage).where(ChangeRequestStage.request_id == request_id)
    if round_number is not None:
        query = query.where(ChangeRequestStage.round == round_number)
    return list(db.scalars(query.order_by(ChangeRequestStage.round, ChangeRequestStage.position)))


def stage_decisions(
    db: Session, stage_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[ChangeRequestDecision, str]]]:
    found: dict[uuid.UUID, list[tuple[ChangeRequestDecision, str]]] = {}
    for row, name in db.execute(
        select(ChangeRequestDecision, User.display_name)
        .join(User, User.id == ChangeRequestDecision.decided_by)
        .where(ChangeRequestDecision.stage_id.in_(list(stage_ids)))
        .order_by(ChangeRequestDecision.decided_at, ChangeRequestDecision.id)
    ):
        found.setdefault(row.stage_id, []).append((row, name))
    return found


def stage_reviewers(
    db: Session, group_id: uuid.UUID | None, items: Iterable[Item], requested_by: uuid.UUID
) -> list[User]:
    """People who may decide on a stage: independent reviewers who can open every item.

    With a group these are its reviewers, also of its subgroups, and those who stand in for them.
    """
    from modelryx.api.organization import eligible_reviewer_ids

    conditions = [
        User.is_active.is_(True),
        User.id != requested_by,
        holds_permission_condition(REVIEW),
        *(item_reader_condition(db, item) for item in items),
    ]
    if group_id is not None:
        group = db.get(UserGroup, group_id)
        members = (
            set(eligible_reviewer_ids(db, group))
            if group is not None and group.is_active
            else set()
        )
        now = utcnow()
        delegates = db.scalars(
            select(ApprovalReviewerDelegation.delegate_id).where(
                ApprovalReviewerDelegation.grantor_id.in_(members),
                ApprovalReviewerDelegation.is_active.is_(True),
                ApprovalReviewerDelegation.starts_at <= now,
                ApprovalReviewerDelegation.ends_at > now,
            )
        )
        conditions.append(User.id.in_(members | set(delegates)))
    return list(db.scalars(select(User).where(*conditions).order_by(User.display_name, User.id)))


def start_review(
    db: Session, change_request: ChangeRequest, actor: User, now: datetime
) -> list[ChangeRequestStage]:
    """Copy the stages from the settings and open the first. Nothing may block a later stage."""
    items = [item for _, item in request_items(db, change_request.id)]
    settings = read_stage_settings(db)
    change_request.round += 1
    stages = []
    for position, setting in enumerate(settings, 1):
        available = len(stage_reviewers(db, setting.group_id, items, change_request.created_by))
        if available < setting.required_approvals:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"The stage {setting.name} needs {setting.required_approvals} "
                    f"reviewer{'s' if setting.required_approvals > 1 else ''} other than the "
                    f"requester who can open every item, and there "
                    f"{'is' if available == 1 else 'are'} {available or 'none'}. Ask an "
                    "administrator to add a reviewer or to change the stages"
                ),
            )
        stages.append(
            ChangeRequestStage(
                id=uuid.uuid4(),
                request_id=change_request.id,
                round=change_request.round,
                position=position,
                name=setting.name,
                group_id=setting.group_id,
                required_approvals=setting.required_approvals,
                status="WAITING",
            )
        )
    db.add_all(stages)
    change_request.status = "IN_REVIEW"
    change_request.submitted_at = change_request.updated_at = now
    change_request.decided_at = None
    db.flush()
    _open_stage(db, change_request, stages[0], len(stages), items, now)
    _webhook(
        db,
        CHANGE_REQUEST_SUBMITTED,
        change_request,
        items,
        f"{actor.display_name} submitted this change request.",
        submitted_by=actor.display_name,
    )
    return stages


def close_open_stages(db: Session, change_request: ChangeRequest, now: datetime) -> None:
    """End the stages of this submission that have no result."""
    for stage in request_stages(db, change_request.id, change_request.round):
        if stage.status in {"WAITING", "PENDING"}:
            stage.status = "WITHDRAWN"
            stage.finished_at = now


def record_decision(
    db: Session,
    change_request: ChangeRequest,
    stage: ChangeRequestStage,
    actor: User,
    decision: str,
    note: str,
    now: datetime,
) -> None:
    """Save one decision, and close the stage or the request if that settles it.

    The caller holds the lock on the request, so two last decisions cannot pass each other.
    """
    items = [item for _, item in request_items(db, change_request.id)]
    stages = request_stages(db, change_request.id, change_request.round)
    db.add(
        ChangeRequestDecision(
            stage_id=stage.id, decision=decision, note=note, decided_by=actor.id, decided_at=now
        )
    )
    db.flush()
    change_request.updated_at = now
    if decision == "REJECTED":
        stage.status = "REJECTED"
        stage.finished_at = now
        close_open_stages(db, change_request, now)
        _decide(db, change_request, "REJECTED", stage, actor, items, now)
        return
    approvals = sum(
        row.decision == "APPROVED" for row, _ in stage_decisions(db, [stage.id]).get(stage.id, [])
    )
    if approvals < stage.required_approvals:
        return
    stage.status = "APPROVED"
    stage.finished_at = now
    # The next stage opens only after this one has left the PENDING state in the database.
    db.flush()
    following = next((row for row in stages if row.status == "WAITING"), None)
    if following is None:
        _decide(db, change_request, "APPROVED", stage, actor, items, now)
        return
    _open_stage(db, change_request, following, len(stages), items, now)
    _notify(
        db,
        [change_request.created_by],
        change_request,
        kind="CHANGE_REQUEST_STAGE_APPROVED",
        key=f"change-request-stage-approved:{stage.id}",
        title=f"Stage approved: {_label(change_request)}",
        message=f"{stage.name} is approved. {following.name} is next.",
    )


# --- notifications --------------------------------------------------------------------


def _label(change_request: ChangeRequest) -> str:
    return f"{change_request.number} {change_request.title}"


def _open_stage(
    db: Session,
    change_request: ChangeRequest,
    stage: ChangeRequestStage,
    stage_count: int,
    items: list[Item],
    now: datetime,
) -> None:
    stage.status = "PENDING"
    stage.started_at = now
    db.flush()
    where = f"Stage {stage.position} of {stage_count}, {stage.name}," if stage_count > 1 else "It"
    _notify(
        db,
        [user.id for user in stage_reviewers(db, stage.group_id, items, change_request.created_by)],
        change_request,
        kind="CHANGE_REQUEST_TO_DECIDE",
        key=f"change-request-stage:{stage.id}",
        title=f"Change request to decide: {_label(change_request)}",
        message=f"{where} waits for your decision.",
        stage_id=str(stage.id),
    )


def _decide(
    db: Session,
    change_request: ChangeRequest,
    decision: str,
    stage: ChangeRequestStage,
    actor: User,
    items: list[Item],
    now: datetime,
) -> None:
    change_request.status = decision
    change_request.decided_at = now
    approved = decision == "APPROVED"
    message = (
        "Every stage is approved. A change order can be made from it."
        if approved
        else f"{actor.display_name} rejected it in the stage {stage.name}. Read the note there."
    )
    _notify(
        db,
        [change_request.created_by],
        change_request,
        kind=f"CHANGE_REQUEST_{decision}",
        key=f"change-request-decided:{stage.id}",
        title=f"Change request {decision.lower()}: {_label(change_request)}",
        message=message,
    )
    _webhook(db, CHANGE_REQUEST_DECIDED, change_request, items, message, decision=decision)


def _notify(
    db: Session,
    people: Iterable[uuid.UUID],
    change_request: ChangeRequest,
    *,
    kind: str,
    key: str,
    title: str,
    message: str,
    **details: str,
) -> None:
    for user_id in people:
        add_notification(
            db,
            UserNotification(
                user_id=user_id,
                kind=kind,
                dedupe_key=f"{key}:{user_id}",
                title=title[:255],
                message=message,
                entity_type="change_request",
                entity_id=change_request.id,
                details_json={"change_request_id": str(change_request.id), **details},
            ),
        )


def _webhook(
    db: Session,
    event: str,
    change_request: ChangeRequest,
    items: list[Item],
    message: str,
    **details: str,
) -> None:
    queue_webhooks(
        db,
        event,
        f"Change request {details.get('decision', 'submitted').lower()}: {_label(change_request)}",
        message,
        {
            "change_request": {
                "id": str(change_request.id),
                "number": change_request.number,
                "title": change_request.title,
                "priority": change_request.priority,
                "status": change_request.status,
            },
            "items": [
                {"id": str(item.id), "number": item.part_number, "name": item.name}
                for item in items
            ],
            **details,
        },
    )
