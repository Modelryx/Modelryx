"""Organization management: the group tree, the roles each group offers, and memberships.

A membership gives a user one role in one group. A user's roles are the union of their
memberships in active groups. System administrators manage the whole organization; a group
administrator (a member flagged ``is_group_admin``) manages the memberships of that group and
the groups below it.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.core.roles import (
    SYSTEM_GROUP_NAME,
    group_ancestor_ids,
    group_subtree_ids,
    holds_permission_condition,
)
from modelryx.models import (
    GroupMember,
    GroupRole,
    ProjectGroup,
    RevisionApprovalRequest,
    User,
    UserGroup,
)

router = APIRouter(prefix="/api/v1", tags=["organization"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]

Role = Literal["reader", "designer", "reviewer", "administrator"]


class GroupCreate(BaseModel, extra="forbid"):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    parent_id: uuid.UUID | None = None
    roles: list[Role] = Field(default_factory=list, max_length=4)


class GroupUpdate(BaseModel, extra="forbid"):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    parent_id: uuid.UUID | None = None
    is_active: bool | None = None
    roles: list[Role] | None = Field(default=None, max_length=4)


class MembershipCreate(BaseModel, extra="forbid"):
    user_id: uuid.UUID
    role: Role
    is_group_admin: bool = False
    is_default: bool = False


class MembershipUpdate(BaseModel, extra="forbid"):
    is_group_admin: bool | None = None
    is_default: bool | None = None


class MembershipResponse(BaseModel):
    group_id: uuid.UUID
    group_name: str
    user_id: uuid.UUID
    username: str
    display_name: str
    user_is_active: bool
    role: Role
    is_group_admin: bool
    is_default: bool
    added_at: datetime


class GroupResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    parent_id: uuid.UUID | None
    is_active: bool
    is_system: bool
    roles: list[Role]
    members: list[MembershipResponse]
    can_manage_members: bool
    created_by: uuid.UUID
    created_at: datetime


class ApprovalGroupOption(BaseModel):
    """A group a revision can be routed to for approval."""

    id: uuid.UUID
    name: str
    path: str
    eligible_member_count: int


# --- helpers -----------------------------------------------------------------


def require_admin(principal: Principal) -> None:
    if not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Administrator role required")


def administered_group_ids(db: Session, principal: Principal) -> set[uuid.UUID]:
    """Groups whose memberships the principal may manage."""
    if principal.can("system.administer"):
        return set(db.scalars(select(UserGroup.id)))
    actor = user_for_principal(db, principal)
    roots = {
        membership.group_id
        for membership in actor.memberships
        if membership.is_group_admin and membership.group.is_active
    }
    return group_subtree_ids(db, roots) if roots else set()


def group_or_404(db: Session, group_id: uuid.UUID, *, lock: bool = False) -> UserGroup:
    query = select(UserGroup).where(UserGroup.id == group_id)
    group = db.scalar(query.with_for_update() if lock else query)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def group_path(groups: dict[uuid.UUID, UserGroup], group: UserGroup) -> str:
    names = [group.name]
    seen = {group.id}
    parent_id = group.parent_id
    while parent_id is not None and parent_id in groups and parent_id not in seen:
        seen.add(parent_id)
        names.append(groups[parent_id].name)
        parent_id = groups[parent_id].parent_id
    return " / ".join(reversed(names))


ACCESS_CHANGE_LOCK = 724196203


def lock_access_changes(db: Session) -> None:
    """Serialize changes that can remove administrator access."""
    db.execute(select(func.pg_advisory_xact_lock(ACCESS_CHANGE_LOCK)))


def ensure_administrator_remains(db: Session) -> None:
    """Refuse a change that leaves nobody able to administer the system."""
    db.flush()
    remaining = db.scalar(
        select(func.count())
        .select_from(User)
        .where(User.is_active.is_(True), holds_permission_condition("system.administer"))
    )
    if not remaining:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="At least one active administrator must remain in an active group",
        )


def membership_response(membership: GroupMember, user: User) -> MembershipResponse:
    return MembershipResponse(
        group_id=membership.group_id,
        group_name=membership.group.name,
        user_id=user.id,
        username=user.external_subject,
        display_name=user.display_name,
        user_is_active=user.is_active,
        role=membership.role,
        is_group_admin=membership.is_group_admin,
        is_default=membership.is_default,
        added_at=membership.added_at,
    )


def group_responses(
    db: Session, groups: list[UserGroup], managed: set[uuid.UUID]
) -> list[GroupResponse]:
    ids = [group.id for group in groups]
    roles: dict[uuid.UUID, list[str]] = {}
    for group_id, role in db.execute(
        select(GroupRole.group_id, GroupRole.role).where(GroupRole.group_id.in_(ids))
    ):
        roles.setdefault(group_id, []).append(role)
    members: dict[uuid.UUID, list[MembershipResponse]] = {}
    for membership, user in db.execute(
        select(GroupMember, User)
        .join(User, User.id == GroupMember.user_id)
        .where(GroupMember.group_id.in_(ids))
        .order_by(User.display_name, GroupMember.role)
    ):
        members.setdefault(membership.group_id, []).append(membership_response(membership, user))
    return [
        GroupResponse(
            id=group.id,
            name=group.name,
            description=group.description,
            parent_id=group.parent_id,
            is_active=group.is_active,
            is_system=group.name == SYSTEM_GROUP_NAME,
            roles=sorted(roles.get(group.id, []), key=_role_order),
            members=members.get(group.id, []),
            can_manage_members=group.id in managed,
            created_by=group.created_by,
            created_at=group.created_at,
        )
        for group in groups
    ]


def _role_order(role: str) -> int:
    return ("reader", "designer", "reviewer", "administrator").index(role)


def _set_parent(db: Session, group: UserGroup, parent_id: uuid.UUID | None) -> None:
    if parent_id is not None:
        parent = group_or_404(db, parent_id)
        if group.id is not None and parent.id in group_subtree_ids(db, [group.id]):
            raise HTTPException(
                status_code=422, detail="A group cannot be moved below itself or its subgroups"
            )
    group.parent_id = parent_id


def _set_roles(db: Session, group: UserGroup, roles: list[str]) -> None:
    wanted = set(roles)
    current = set(db.scalars(select(GroupRole.role).where(GroupRole.group_id == group.id)))
    removed = current - wanted
    if removed and db.scalar(
        select(exists().where(GroupMember.group_id == group.id, GroupMember.role.in_(removed)))
    ):
        raise HTTPException(
            status_code=409,
            detail="Remove the members holding a role before removing the role from the group",
        )
    for role in removed:
        db.delete(db.get(GroupRole, {"group_id": group.id, "role": role}))
    for role in wanted - current:
        db.add(GroupRole(group_id=group.id, role=role))


def _audit(db: Session, request: Request, actor: User, action: str, group: UserGroup, **details):
    record_audit(
        db,
        actor_id=actor.id,
        action=action,
        entity_type="user_group",
        entity_id=group.id,
        request_id=request.state.request_id,
        details={"name": group.name, **details},
    )


# --- approval routing --------------------------------------------------------


@router.get("/approval-groups", response_model=list[ApprovalGroupOption])
def list_approval_group_options(db: Db, principal: Actor) -> list[ApprovalGroupOption]:
    """Active groups with the number of reviewers in each group and its subgroups."""
    del principal
    groups = {group.id: group for group in db.scalars(select(UserGroup))}
    reviewers: dict[uuid.UUID, set[uuid.UUID]] = {}
    for group_id, user_id in db.execute(
        select(GroupMember.group_id, GroupMember.user_id)
        .join(User, User.id == GroupMember.user_id)
        .where(
            GroupMember.role == "reviewer",
            User.is_active.is_(True),
        )
    ):
        reviewers.setdefault(group_id, set()).add(user_id)
    options = []
    for group in groups.values():
        if not group.is_active:
            continue
        subtree = active_subtree(groups, group.id)
        eligible = set().union(*(reviewers.get(value, set()) for value in subtree))
        options.append(
            ApprovalGroupOption(
                id=group.id,
                name=group.name,
                path=group_path(groups, group),
                eligible_member_count=len(eligible),
            )
        )
    return sorted(options, key=lambda option: option.path.lower())


def active_subtree(groups: dict[uuid.UUID, UserGroup], root_id: uuid.UUID) -> set[uuid.UUID]:
    """``root_id`` and its active descendants; an inactive group hides its subtree."""
    found = {root_id}
    frontier = [root_id]
    while frontier:
        current = frontier.pop()
        for group in groups.values():
            if group.parent_id == current and group.is_active and group.id not in found:
                found.add(group.id)
                frontier.append(group.id)
    return found


def eligible_reviewer_ids(db: Session, group: UserGroup) -> list[uuid.UUID]:
    """Active users holding the reviewer role in ``group`` or its active subgroups."""
    groups = {value.id: value for value in db.scalars(select(UserGroup))}
    subtree = active_subtree(groups, group.id)
    return list(
        db.scalars(
            select(GroupMember.user_id)
            .join(User, User.id == GroupMember.user_id)
            .where(
                GroupMember.group_id.in_(subtree),
                GroupMember.role == "reviewer",
                User.is_active.is_(True),
            )
            .distinct()
        )
    )


# --- groups ------------------------------------------------------------------


@router.get("/admin/groups", response_model=list[GroupResponse])
def list_groups(db: Db, principal: Actor) -> list[GroupResponse]:
    managed = administered_group_ids(db, principal)
    if not principal.can("system.administer") and not managed:
        raise HTTPException(status_code=403, detail="Administrator or group administrator required")
    query = select(UserGroup).order_by(UserGroup.name)
    if not principal.can("system.administer"):
        query = query.where(UserGroup.id.in_(group_ancestor_ids(db, managed)))
    return group_responses(db, list(db.scalars(query)), managed)


@router.post("/admin/groups", response_model=GroupResponse, status_code=status.HTTP_201_CREATED)
def create_group(payload: GroupCreate, request: Request, db: Db, principal: Actor) -> GroupResponse:
    require_admin(principal)
    actor = user_for_principal(db, principal)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Group name cannot be blank")
    group = UserGroup(
        name=name,
        description=(payload.description or "").strip() or None,
        created_by=actor.id,
        is_active=True,
    )
    _set_parent(db, group, payload.parent_id)
    db.add(group)
    try:
        db.flush()
        _set_roles(db, group, payload.roles)
        _audit(db, request, actor, "group.created", group, roles=sorted(payload.roles))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Group name already exists") from exc
    db.refresh(group)
    return group_responses(db, [group], administered_group_ids(db, principal))[0]


@router.patch("/admin/groups/{group_id}", response_model=GroupResponse)
def update_group(
    group_id: uuid.UUID, payload: GroupUpdate, request: Request, db: Db, principal: Actor
) -> GroupResponse:
    lock_access_changes(db)
    require_admin(principal)
    group = group_or_404(db, group_id, lock=True)
    actor = user_for_principal(db, principal)
    changed = set(payload.model_fields_set)
    if payload.name is not None:
        if group.name == SYSTEM_GROUP_NAME and payload.name.strip() != SYSTEM_GROUP_NAME:
            raise HTTPException(status_code=422, detail="The system group cannot be renamed")
        group.name = payload.name.strip()
        if not group.name:
            raise HTTPException(status_code=422, detail="Group name cannot be blank")
    if "description" in changed:
        group.description = (payload.description or "").strip() or None
    if "parent_id" in changed:
        _set_parent(db, group, payload.parent_id)
    if payload.is_active is not None:
        group.is_active = payload.is_active
    try:
        if payload.roles is not None:
            _set_roles(db, group, payload.roles)
        ensure_administrator_remains(db)
        _audit(db, request, actor, "group.updated", group, fields=sorted(changed))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Group name already exists") from exc
    db.refresh(group)
    return group_responses(db, [group], administered_group_ids(db, principal))[0]


@router.delete("/admin/groups/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_group(group_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> Response:
    lock_access_changes(db)
    require_admin(principal)
    group = group_or_404(db, group_id, lock=True)
    if group.name == SYSTEM_GROUP_NAME:
        raise HTTPException(status_code=409, detail="The system group cannot be deleted")
    if db.scalar(select(exists().where(UserGroup.parent_id == group.id))):
        raise HTTPException(status_code=409, detail="Move or delete the subgroups first")
    if db.scalar(select(exists().where(RevisionApprovalRequest.reviewer_group_id == group.id))):
        raise HTTPException(
            status_code=409,
            detail="Approval history refers to this group; deactivate it instead",
        )
    actor = user_for_principal(db, principal)
    db.execute(ProjectGroup.__table__.delete().where(ProjectGroup.group_id == group.id))
    db.execute(GroupMember.__table__.delete().where(GroupMember.group_id == group.id))
    db.execute(GroupRole.__table__.delete().where(GroupRole.group_id == group.id))
    _audit(db, request, actor, "group.deleted", group)
    db.delete(group)
    ensure_administrator_remains(db)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- memberships -------------------------------------------------------------


def _require_member_manager(db: Session, principal: Principal, group: UserGroup) -> None:
    if group.id not in administered_group_ids(db, principal):
        raise HTTPException(status_code=403, detail="Administrator or group administrator required")


def _set_default(db: Session, membership: GroupMember) -> None:
    db.execute(
        GroupMember.__table__.update()
        .where(GroupMember.user_id == membership.user_id, GroupMember.is_default.is_(True))
        .values(is_default=False)
    )
    membership.is_default = True


@router.post(
    "/admin/groups/{group_id}/members",
    response_model=MembershipResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_member(
    group_id: uuid.UUID, payload: MembershipCreate, request: Request, db: Db, principal: Actor
) -> MembershipResponse:
    group = group_or_404(db, group_id)
    _require_member_manager(db, principal, group)
    if payload.role == "administrator" and not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Only administrators grant administrator")
    if db.get(GroupRole, {"group_id": group.id, "role": payload.role}) is None:
        raise HTTPException(status_code=422, detail="The group does not offer that role")
    user = db.get(User, payload.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    key = {"group_id": group.id, "user_id": user.id, "role": payload.role}
    if db.get(GroupMember, key) is not None:
        raise HTTPException(status_code=409, detail="The user already holds that role here")
    actor = user_for_principal(db, principal)
    first = not db.scalar(select(exists().where(GroupMember.user_id == user.id)))
    membership = GroupMember(**key, is_group_admin=payload.is_group_admin, group=group)
    db.add(membership)
    if payload.is_default or first:
        _set_default(db, membership)
    db.flush()
    _audit(
        db,
        request,
        actor,
        "group.member_added",
        group,
        user_id=str(user.id),
        role=payload.role,
        is_group_admin=payload.is_group_admin,
    )
    db.commit()
    db.refresh(membership)
    return membership_response(membership, user)


@router.patch(
    "/admin/groups/{group_id}/members/{user_id}/{role}", response_model=MembershipResponse
)
def update_member(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    role: Role,
    payload: MembershipUpdate,
    request: Request,
    db: Db,
    principal: Actor,
) -> MembershipResponse:
    group = group_or_404(db, group_id)
    _require_member_manager(db, principal, group)
    membership = db.get(GroupMember, {"group_id": group.id, "user_id": user_id, "role": role})
    if membership is None:
        raise HTTPException(status_code=404, detail="Membership not found")
    actor = user_for_principal(db, principal)
    if payload.is_group_admin is not None:
        membership.is_group_admin = payload.is_group_admin
    if payload.is_default:
        _set_default(db, membership)
    elif payload.is_default is False:
        membership.is_default = False
    db.flush()
    _audit(
        db,
        request,
        actor,
        "group.member_updated",
        group,
        user_id=str(user_id),
        role=role,
        fields=sorted(payload.model_fields_set),
    )
    db.commit()
    db.refresh(membership)
    return membership_response(membership, db.get(User, user_id))


@router.delete(
    "/admin/groups/{group_id}/members/{user_id}/{role}", status_code=status.HTTP_204_NO_CONTENT
)
def remove_member(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    role: Role,
    request: Request,
    db: Db,
    principal: Actor,
) -> Response:
    lock_access_changes(db)
    group = group_or_404(db, group_id)
    _require_member_manager(db, principal, group)
    if role == "administrator" and not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Only administrators remove administrator")
    membership = db.get(GroupMember, {"group_id": group.id, "user_id": user_id, "role": role})
    if membership is None:
        raise HTTPException(status_code=404, detail="Membership not found")
    actor = user_for_principal(db, principal)
    if role == "administrator" and user_id == actor.id:
        raise HTTPException(
            status_code=409, detail="You cannot remove your own administrator access"
        )
    was_default = membership.is_default
    db.delete(membership)
    db.flush()
    if was_default:
        replacement = db.scalar(
            select(GroupMember)
            .where(GroupMember.user_id == user_id)
            .order_by(GroupMember.added_at)
            .limit(1)
        )
        if replacement is not None:
            replacement.is_default = True
    ensure_administrator_remains(db)
    _audit(db, request, actor, "group.member_removed", group, user_id=str(user_id), role=role)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
