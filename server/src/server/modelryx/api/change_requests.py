"""Change requests: anybody asks for a change, reviewers approve it in stages."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.api.engineering_changes import (
    ChangeDraft,
    RevisionTarget,
    can_read_changes,
    open_draft,
    require_change_participant,
)
from modelryx.api.items import get_item_or_404, readable_item_revision
from modelryx.core.access import (
    READABLE_REVISION_STATES,
    can_read_revision,
    is_administrator,
    is_library_entry,
)
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.models import (
    ApplicationSetting,
    ChangeRequest,
    ChangeRequestItem,
    ChangeRequestStage,
    EngineeringChange,
    Item,
    Revision,
    User,
    UserGroup,
)
from modelryx.services.ai import AiGateway
from modelryx.services.change_request_impact import (
    can_read_summary,
    fingerprint,
    request_impact,
    request_text,
    write_summary,
)
from modelryx.services.change_requests import (
    MAX_STAGES,
    STAGES_KEY,
    StageSetting,
    can_read_request,
    close_open_stages,
    read_stage_settings,
    readable_request_condition,
    record_decision,
    request_items,
    request_stages,
    stage_decisions,
    stage_reviewers,
    start_review,
    write_stage_settings,
)

router = APIRouter(prefix="/api/v1", tags=["change-requests"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]

MAX_ITEMS = 20
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
StageName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
# Both texts go into the reason of the change order, which holds 4,000 characters.
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1900)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
RequestStatus = Literal["DRAFT", "IN_REVIEW", "APPROVED", "REJECTED", "CANCELLED"]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequestedItem(Payload):
    item_id: uuid.UUID
    # Without one, the released revision is used, or the current one if none is released.
    revision_id: uuid.UUID | None = None
    note: Note | None = None


class RequestDraft(Payload):
    title: Title
    reason: Text
    proposed_change: Text
    priority: Literal["LOW", "NORMAL", "HIGH", "URGENT"] = "NORMAL"
    items: list[RequestedItem] = Field(min_length=1, max_length=MAX_ITEMS)


class StageDecision(Payload):
    stage_id: uuid.UUID
    decision: Literal["APPROVED", "REJECTED"]
    note: Note


class StagePayload(Payload):
    name: StageName
    group_id: uuid.UUID | None = None
    required_approvals: int = Field(default=1, ge=1, le=5)


class StagesPayload(Payload):
    stages: list[StagePayload] = Field(min_length=1, max_length=MAX_STAGES)


def _load(
    db: Session, request_id: uuid.UUID, principal: Principal, actor: User, *, lock: bool = False
) -> ChangeRequest:
    # With a lock, read it again: somebody can have changed it since this session saw it.
    row = db.get(ChangeRequest, request_id, with_for_update=lock, populate_existing=lock)
    if row is None or not can_read_request(db, row, principal, actor.id):
        raise HTTPException(status_code=404, detail="Change request not found")
    return row


def _owns(row: ChangeRequest, principal: Principal, actor: User) -> bool:
    return row.created_by == actor.id or is_administrator(principal)


def _require_owner(row: ChangeRequest, principal: Principal, actor: User) -> None:
    if not _owns(row, principal, actor):
        raise HTTPException(status_code=403, detail="Only the requester can do this")


def _event(
    db: Session, request: Request, row: ChangeRequest, actor: User, action: str, **details
) -> None:
    record_audit(
        db,
        actor_id=actor.id,
        action=f"change_request.{action}",
        entity_type="change_request",
        entity_id=row.id,
        request_id=request.state.request_id,
        details={"number": row.number, "status": row.status, **details},
    )


def _order(db: Session, row: ChangeRequest) -> EngineeringChange | None:
    """The change order made from the request, unless it was cancelled."""
    order = db.get(EngineeringChange, row.change_id) if row.change_id else None
    return order if order is not None and order.status != "CANCELLED" else None


def _group_names(db: Session, group_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    return dict(
        db.execute(select(UserGroup.id, UserGroup.name).where(UserGroup.id.in_(group_ids))).all()
    )


def _stage_list(
    db: Session, row: ChangeRequest, stages: list[ChangeRequestStage], items: list[Item]
) -> list[dict]:
    names = _group_names(db, {stage.group_id for stage in stages if stage.group_id})
    decisions = stage_decisions(db, [stage.id for stage in stages])
    result = []
    for stage in stages:
        made = decisions.get(stage.id, [])
        people = {decision.decided_by for decision, _ in made}
        waiting = (
            [
                user.display_name
                for user in stage_reviewers(db, stage.group_id, items, row.created_by)
                if user.id not in people
            ]
            if stage.status == "PENDING"
            else []
        )
        result.append(
            {
                "id": stage.id,
                "round": stage.round,
                "position": stage.position,
                "name": stage.name,
                "group_name": names.get(stage.group_id),
                "required_approvals": stage.required_approvals,
                "status": stage.status,
                "started_at": stage.started_at,
                "finished_at": stage.finished_at,
                "waiting_for": waiting,
                "decisions": [
                    {
                        "decision": decision.decision,
                        "note": decision.note,
                        "decided_by_name": name,
                        "decided_at": decision.decided_at,
                    }
                    for decision, name in made
                ],
            }
        )
    return result


def _planned_stages(db: Session, row: ChangeRequest, items: list[Item]) -> list[dict]:
    """The stages that a submission would get now, with the people who could decide."""
    settings = read_stage_settings(db)
    names = _group_names(db, {stage.group_id for stage in settings if stage.group_id})
    return [
        {
            "name": stage.name,
            "group_name": names.get(stage.group_id),
            "required_approvals": stage.required_approvals,
            "reviewers": [
                user.display_name
                for user in stage_reviewers(db, stage.group_id, items, row.created_by)
            ],
        }
        for stage in settings
    ]


def _open_stage_for(
    db: Session, row: ChangeRequest, principal: Principal, actor: User, items: list[Item]
) -> ChangeRequestStage | None:
    """The stage that ``actor`` can decide on now."""
    if row.status != "IN_REVIEW" or not principal.can("revision.review"):
        return None
    stage = next(
        (value for value in request_stages(db, row.id, row.round) if value.status == "PENDING"),
        None,
    )
    if stage is None or any(
        decision.decided_by == actor.id
        for decision, _ in stage_decisions(db, [stage.id]).get(stage.id, [])
    ):
        return None
    reviewers = stage_reviewers(db, stage.group_id, items, row.created_by)
    return stage if any(user.id == actor.id for user in reviewers) else None


def _summary(row: ChangeRequest, created_by_name: str) -> dict:
    return {
        "id": row.id,
        "number": row.number,
        "title": row.title,
        "priority": row.priority,
        "status": row.status,
        "created_by": row.created_by,
        "created_by_name": created_by_name,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _detail(db: Session, row: ChangeRequest, principal: Principal, actor: User) -> dict:
    pairs = request_items(db, row.id)
    items = [item for _, item in pairs]
    owner = _owns(row, principal, actor)
    stages = _stage_list(db, row, request_stages(db, row.id), items)
    decidable = _open_stage_for(db, row, principal, actor, items)
    order = _order(db, row)
    listed = []
    for entry, item in pairs:
        revision = db.get(Revision, entry.revision_id) if entry.revision_id else None
        if revision is not None and not can_read_revision(db, revision, principal, item):
            revision = None
        listed.append(
            {
                "item_id": item.id,
                "item_number": item.part_number,
                "item_name": item.name,
                "revision_id": revision.id if revision else None,
                "revision_code": revision.revision_code if revision else None,
                "lifecycle_state": revision.lifecycle_state if revision else None,
                "note": entry.note,
            }
        )
    return {
        **_summary(row, db.get_one(User, row.created_by).display_name),
        "reason": row.reason,
        "proposed_change": row.proposed_change,
        "round": row.round,
        "submitted_at": row.submitted_at,
        "decided_at": row.decided_at,
        "items": listed,
        "stages": [stage for stage in stages if stage["round"] == row.round],
        "earlier_stages": [stage for stage in stages if stage["round"] < row.round],
        "planned_stages": _planned_stages(db, row, items) if row.status == "DRAFT" else [],
        "decide_stage_id": decidable.id if decidable else None,
        "change_order": (
            {"id": order.id, "number": order.number, "status": order.status}
            if order is not None and can_read_changes(principal)
            else None
        ),
        "can_edit": owner and row.status == "DRAFT",
        "can_return_to_draft": owner and row.status in {"IN_REVIEW", "REJECTED"},
        "can_cancel": owner and _can_cancel(db, row),
        "can_delete": owner and row.status == "DRAFT" and row.round == 0,
        "can_make_order": row.status == "APPROVED"
        and order is None
        and (principal.can("item.author") or principal.can("revision.review")),
    }


def _can_cancel(db: Session, row: ChangeRequest) -> bool:
    if row.round == 0 or row.status == "CANCELLED":
        return False
    return _order(db, row) is None


def _default_revision(db: Session, item: Item, principal: Principal) -> Revision | None:
    released = db.scalar(
        select(Revision)
        .where(Revision.part_id == item.id, Revision.lifecycle_state == "RELEASED")
        .order_by(Revision.released_at.desc().nulls_last(), Revision.id)
        .limit(1)
    )
    current = db.get(Revision, item.current_revision_id) if item.current_revision_id else None
    for revision in (released, current):
        if revision is not None and can_read_revision(db, revision, principal, item):
            return revision
    return None


def _write_draft(
    db: Session, row: ChangeRequest, payload: RequestDraft, principal: Principal
) -> None:
    if len({entry.item_id for entry in payload.items}) != len(payload.items):
        raise HTTPException(status_code=422, detail="Add each item once")
    entries = []
    for position, entry in enumerate(payload.items):
        item = get_item_or_404(db, entry.item_id, principal)
        # The reviewers must be able to open it too, and they never see somebody else's drafts.
        ready = db.scalar(
            select(Revision.id)
            .where(Revision.part_id == item.id, Revision.state.in_(READABLE_REVISION_STATES))
            .limit(1)
        )
        if ready is None and not is_library_entry(db, item):
            raise HTTPException(
                status_code=409,
                detail=f"{item.part_number} is not ready yet. Wait until its files are processed",
            )
        revision = (
            readable_item_revision(db, item.id, entry.revision_id, principal)
            if entry.revision_id
            else _default_revision(db, item, principal)
        )
        entries.append(
            ChangeRequestItem(
                request_id=row.id,
                item_id=item.id,
                position=position,
                revision_id=revision.id if revision else None,
                note=entry.note,
            )
        )
    row.title = payload.title
    row.reason = payload.reason
    row.proposed_change = payload.proposed_change
    row.priority = payload.priority
    row.updated_at = datetime.now(UTC)
    # It described the old text and items.
    row.summary_json = None
    for previous, _ in request_items(db, row.id):
        db.delete(previous)
    db.flush()
    db.add_all(entries)
    db.flush()


# --- requests -------------------------------------------------------------------------


@router.get("/change-requests")
def list_requests(
    db: Db,
    principal: Actor,
    view: Literal["all", "mine", "to_decide"] = "all",
    status_filter: Annotated[RequestStatus | None, Query(alias="status")] = None,
    item_id: uuid.UUID | None = None,
    q: Annotated[str, Query(max_length=200)] = "",
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    actor = user_for_principal(db, principal)
    query = select(ChangeRequest).where(readable_request_condition(db, principal, actor.id))
    if view == "mine":
        query = query.where(ChangeRequest.created_by == actor.id)
    if view == "to_decide":
        query = query.where(ChangeRequest.id.in_(requests_to_decide(db, principal, actor)))
    if status_filter:
        query = query.where(ChangeRequest.status == status_filter)
    if item_id:
        query = query.where(
            ChangeRequest.id.in_(
                select(ChangeRequestItem.request_id).where(ChangeRequestItem.item_id == item_id)
            )
        )
    if text := q.strip():
        number = text.upper().removeprefix("CR-")
        by_title = ChangeRequest.title.icontains(text, autoescape=True)
        # The column holds a 32-bit number.
        query = query.where(
            by_title | (ChangeRequest.sequence == int(number))
            if number.isascii() and number.isdigit() and int(number) < 2**31
            else by_title
        )
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.execute(
        query.join(User, User.id == ChangeRequest.created_by)
        .add_columns(User.display_name)
        .order_by(ChangeRequest.updated_at.desc(), ChangeRequest.id)
        .limit(limit)
        .offset(offset)
    ).all()
    ids = [row.id for row, _ in rows]
    items: dict[uuid.UUID, list[str]] = {}
    for request_id, number in db.execute(
        select(ChangeRequestItem.request_id, Item.part_number)
        .join(Item, Item.id == ChangeRequestItem.item_id)
        .where(ChangeRequestItem.request_id.in_(ids))
        .order_by(ChangeRequestItem.position)
    ):
        items.setdefault(request_id, []).append(number)
    open_stages = dict(
        db.execute(
            select(ChangeRequestStage.request_id, ChangeRequestStage.name).where(
                ChangeRequestStage.request_id.in_(ids), ChangeRequestStage.status == "PENDING"
            )
        ).all()
    )
    return {
        "total": total,
        "requests": [
            {
                **_summary(row, name),
                "item_numbers": items.get(row.id, []),
                "stage_name": open_stages.get(row.id),
            }
            for row, name in rows
        ],
    }


def requests_to_decide(db: Session, principal: Principal, actor: User) -> list[uuid.UUID]:
    """Requests in review whose open stage waits for ``actor``."""
    if not principal.can("revision.review"):
        return []
    rows = db.scalars(
        select(ChangeRequest).where(
            ChangeRequest.status == "IN_REVIEW",
            ChangeRequest.created_by != actor.id,
            readable_request_condition(db, principal, actor.id),
        )
    )
    # The people of a stage are looked up once for all requests, without the items: the
    # condition above already says that ``actor`` can open those.
    in_group: dict[uuid.UUID | None, bool] = {}
    found = []
    for row in rows:
        stage = next(
            (value for value in request_stages(db, row.id, row.round) if value.status == "PENDING"),
            None,
        )
        if stage is None:
            continue
        if stage.group_id not in in_group:
            in_group[stage.group_id] = any(
                user.id == actor.id
                for user in stage_reviewers(db, stage.group_id, [], uuid.UUID(int=0))
            )
        if in_group[stage.group_id] and not any(
            decision.decided_by == actor.id
            for decision, _ in stage_decisions(db, [stage.id]).get(stage.id, [])
        ):
            found.append(row.id)
    return found


@router.post("/change-requests", status_code=status.HTTP_201_CREATED)
def create_request(payload: RequestDraft, request: Request, db: Db, principal: Actor) -> dict:
    actor = user_for_principal(db, principal)
    row = ChangeRequest(
        title=payload.title,
        reason=payload.reason,
        proposed_change=payload.proposed_change,
        priority=payload.priority,
        created_by=actor.id,
    )
    db.add(row)
    db.flush()
    _write_draft(db, row, payload, principal)
    _event(db, request, row, actor, "created")
    db.commit()
    return _detail(db, row, principal, actor)


@router.get("/change-requests/{request_id}")
def read_request(request_id: uuid.UUID, db: Db, principal: Actor) -> dict:
    actor = user_for_principal(db, principal)
    return _detail(db, _load(db, request_id, principal, actor), principal, actor)


@router.put("/change-requests/{request_id}")
def update_request(
    request_id: uuid.UUID, payload: RequestDraft, request: Request, db: Db, principal: Actor
) -> dict:
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor, lock=True)
    _require_owner(row, principal, actor)
    if row.status != "DRAFT":
        raise HTTPException(status_code=409, detail="Only a draft can be changed")
    _write_draft(db, row, payload, principal)
    _event(db, request, row, actor, "updated")
    db.commit()
    return _detail(db, row, principal, actor)


@router.delete("/change-requests/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_request(request_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> Response:
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor, lock=True)
    _require_owner(row, principal, actor)
    if row.status != "DRAFT" or row.round > 0:
        raise HTTPException(
            status_code=409, detail="A request that was submitted once is kept. Cancel it instead"
        )
    _event(db, request, row, actor, "deleted", title=row.title)
    db.delete(row)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/change-requests/{request_id}/submit")
def submit_request(request_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> dict:
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor, lock=True)
    _require_owner(row, principal, actor)
    if row.status != "DRAFT":
        raise HTTPException(status_code=409, detail="Only a draft can be submitted")
    stages = start_review(db, row, actor, datetime.now(UTC))
    _event(
        db,
        request,
        row,
        actor,
        "submitted",
        round=row.round,
        text=request_text(row),
        items=[str(item.id) for _, item in request_items(db, row.id)],
        stages=[stage.name for stage in stages],
    )
    db.commit()
    return _detail(db, row, principal, actor)


@router.post("/change-requests/{request_id}/decision")
def decide_request(
    request_id: uuid.UUID, payload: StageDecision, request: Request, db: Db, principal: Actor
) -> dict:
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor, lock=True)
    items = [item for _, item in request_items(db, row.id)]
    current = next(
        (value for value in request_stages(db, row.id, row.round) if value.status == "PENDING"),
        None,
    )
    if row.status != "IN_REVIEW" or current is None or current.id != payload.stage_id:
        raise HTTPException(status_code=409, detail="This stage no longer waits for a decision")
    stage = _open_stage_for(db, row, principal, actor, items)
    if stage is None:
        raise HTTPException(
            status_code=403,
            detail="Only another reviewer of this stage can decide, and only once",
        )
    record_decision(db, row, stage, actor, payload.decision, payload.note, datetime.now(UTC))
    _event(
        db,
        request,
        row,
        actor,
        "stage_decided",
        round=row.round,
        stage=stage.name,
        decision=payload.decision,
        note=payload.note,
    )
    db.commit()
    return _detail(db, row, principal, actor)


@router.post("/change-requests/{request_id}/change-order", status_code=status.HTTP_201_CREATED)
def make_change_order(request_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> dict:
    """Open a draft change order. Items with a working revision are added to it at once."""
    require_change_participant(principal)
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor, lock=True)
    if row.status != "APPROVED":
        raise HTTPException(status_code=409, detail="The request needs the approval of every stage")
    if _order(db, row) is not None:
        raise HTTPException(status_code=409, detail="The request has a change order already")
    targets = []
    for entry, item in request_items(db, row.id):
        revision = db.get(Revision, item.current_revision_id) if item.current_revision_id else None
        if (
            revision is not None
            and revision.lifecycle_state == "WORKING"
            and can_read_revision(db, revision, principal, item)
        ):
            targets.append(
                RevisionTarget(
                    item_id=item.id,
                    after_revision_id=revision.id,
                    impact=entry.note or row.proposed_change,
                )
            )
    order = open_draft(
        db,
        request,
        ChangeDraft(
            title=row.title,
            reason=f"{row.reason}\n\nProposed change: {row.proposed_change}\n\nFrom {row.number}.",
            priority=row.priority,
            revisions=targets,
        ),
        principal,
        actor,
    )
    row.change_id = order.id
    row.updated_at = datetime.now(UTC)
    _event(db, request, row, actor, "order_created", change_order=order.number)
    db.commit()
    return {"id": order.id, "number": order.number}


# --- impact ---------------------------------------------------------------------------


@router.get("/change-requests/{request_id}/impact")
def read_impact(request_id: uuid.UUID, db: Db, principal: Actor, settings: Config) -> dict:
    """What is affected, from the records that the caller can open, and the saved AI summary."""
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor)
    impact = request_impact(db, principal, actor.id, row)
    saved = row.summary_json
    readable = saved is not None and can_read_summary(db, principal, actor.id, saved["sources"])
    return {
        **impact.data(),
        "ai_available": AiGateway(settings).chat_enabled,
        "summary": _summary_response(saved, impact.facts()) if readable else None,
        # Say that there is one, or people would wonder why others talk about it.
        "summary_hidden": saved is not None and not readable,
    }


def _summary_response(saved: dict, facts: list[str]) -> dict:
    return {
        **{key: saved[key] for key in ("overview", "effects", "checks", "left_out")},
        "written_at": saved["written_at"],
        "written_for": saved["written_for"],
        "outdated": saved["facts_hash"] != fingerprint(facts),
    }


@router.post("/change-requests/{request_id}/impact-summary")
def make_summary(
    request_id: uuid.UUID, request: Request, db: Db, principal: Actor, settings: Config
) -> dict:
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor)
    if not (
        _owns(row, principal, actor)
        or principal.can("item.author")
        or principal.can("revision.review")
    ):
        raise HTTPException(
            status_code=403, detail="Only the requester, designers and reviewers can do this"
        )
    gateway = AiGateway(settings)
    if not gateway.chat_enabled:
        raise HTTPException(status_code=503, detail="No AI model is set up on this server")
    impact = request_impact(db, principal, actor.id, row)
    text, facts, sources = request_text(row), impact.facts(), impact.sources()
    actor_id, actor_name = actor.id, actor.display_name
    # The model can take a while: do not hold a database connection for it.
    db.commit()
    summary = write_summary(gateway, text, facts)
    actor = db.get_one(User, actor_id)
    row = _load(db, request_id, principal, actor, lock=True)
    if request_text(row) != text:
        raise HTTPException(
            status_code=409, detail="The request changed while the summary was written. Try again"
        )
    row.summary_json = {
        **summary,
        "sources": sources,
        "facts_hash": fingerprint(facts),
        "written_at": datetime.now(UTC).isoformat(),
        "written_for": actor_name,
    }
    _event(db, request, row, actor, "summary_written", left_out=summary["left_out"])
    saved = row.summary_json
    db.commit()
    return _summary_response(saved, facts)


@router.post("/change-requests/{request_id}/{action}")
def return_or_cancel_request(
    request_id: uuid.UUID,
    action: Literal["return-to-draft", "cancel"],
    request: Request,
    db: Db,
    principal: Actor,
) -> dict:
    actor = user_for_principal(db, principal)
    row = _load(db, request_id, principal, actor, lock=True)
    _require_owner(row, principal, actor)
    allowed = (
        row.status in {"IN_REVIEW", "REJECTED"}
        if action == "return-to-draft"
        else _can_cancel(db, row)
    )
    if not allowed:
        raise HTTPException(status_code=409, detail="This is not possible for the request now")
    now = datetime.now(UTC)
    if row.status == "IN_REVIEW":
        close_open_stages(db, row, now)
    row.status = "DRAFT" if action == "return-to-draft" else "CANCELLED"
    row.updated_at = now
    _event(
        db,
        request,
        row,
        actor,
        "returned_to_draft" if action == "return-to-draft" else "cancelled",
    )
    db.commit()
    return _detail(db, row, principal, actor)


# --- stage settings -------------------------------------------------------------------


def _settings_response(db: Session) -> dict:
    row = db.get(ApplicationSetting, STAGES_KEY)
    return {
        "stages": [stage.stored() for stage in read_stage_settings(db)],
        "is_default": row is None,
    }


@router.get("/admin/change-request-stages")
def read_stages(db: Db, principal: Actor) -> dict:
    require_admin(principal)
    return _settings_response(db)


@router.put("/admin/change-request-stages")
def update_stages(payload: StagesPayload, request: Request, db: Db, principal: Actor) -> dict:
    require_admin(principal)
    actor = user_for_principal(db, principal)
    if len({stage.name.casefold() for stage in payload.stages}) != len(payload.stages):
        raise HTTPException(status_code=422, detail="Give each stage its own name")
    for stage in payload.stages:
        if stage.group_id is None:
            continue
        group = db.get(UserGroup, stage.group_id)
        if group is None or not group.is_active:
            raise HTTPException(
                status_code=422, detail=f"The group of the stage {stage.name} is not active"
            )
    stages = [
        StageSetting(stage.name, stage.group_id, stage.required_approvals)
        for stage in payload.stages
    ]
    write_stage_settings(db, stages, actor.id)
    record_audit(
        db,
        actor_id=actor.id,
        action="change_request.stages_updated",
        entity_type="application_settings",
        entity_id=uuid.uuid5(uuid.NAMESPACE_URL, STAGES_KEY),
        request_id=request.state.request_id,
        details={"stages": [stage.stored() for stage in stages]},
    )
    db.commit()
    return _settings_response(db)
