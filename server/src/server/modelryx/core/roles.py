"""Roles come from organization memberships; permissions come from roles.

A user's roles are the union of the roles they hold in active groups, plus ``reader``, which
every signed-in user has. Roles do not imply each other: an administrator manages the
system and can see everything, but approving still needs the reviewer role and authoring
still needs the designer role. Every authorization check asks for a *permission*, never for
a role name, so the mapping lives only in :data:`ROLE_PERMISSIONS`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.orm import Session

from modelryx.models import ROLE_CATALOG, GroupMember, GroupRole, User, UserGroup

ADMINISTER = "system.administer"
AUTHOR = "item.author"
REVIEW = "revision.review"

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "reader": frozenset(),
    # Create and change items, check in, run CAD and previews, propose AI actions, and
    # release revisions they created.
    "designer": frozenset({AUTHOR}),
    # Decide approvals, review change packages, release any revision, delegate reviews.
    "reviewer": frozenset({REVIEW}),
    # Manage users, the organization, projects and settings; read and override everything.
    "administrator": frozenset({ADMINISTER}),
}
PERMISSIONS = frozenset().union(*ROLE_PERMISSIONS.values())
# Roles that grant each permission, for SQL eligibility queries.
ROLES_WITH: dict[str, tuple[str, ...]] = {
    permission: tuple(role for role in ROLE_CATALOG if permission in ROLE_PERMISSIONS[role])
    for permission in PERMISSIONS
}


def normalize_roles(values: Iterable[str]) -> frozenset[str]:
    roles = frozenset(values) | {"reader"}
    if not roles <= set(ROLE_CATALOG):
        raise ValueError("Unknown role")
    return roles


def permissions_for(roles: Iterable[str]) -> frozenset[str]:
    return frozenset().union(*(ROLE_PERMISSIONS.get(role, frozenset()) for role in roles))


def roles_for_user(user: User) -> frozenset[str]:
    return normalize_roles(
        membership.role for membership in user.memberships if membership.group.is_active
    )


def user_has_permission(user: User, permission: str) -> bool:
    if permission not in PERMISSIONS:
        raise ValueError(f"Unknown permission {permission!r}")
    return permission in permissions_for(roles_for_user(user))


def holds_permission_condition(permission: str, user_id_column=User.id) -> ColumnElement[bool]:
    """SQL: the user in ``user_id_column`` holds ``permission`` through an active group."""
    roles = ROLES_WITH[permission]
    return exists().where(
        GroupMember.user_id == user_id_column,
        GroupMember.role.in_(roles),
        GroupMember.group_id == UserGroup.id,
        UserGroup.is_active.is_(True),
    )


def group_subtree_ids(db: Session, root_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """``root_ids`` and every group below them."""
    found = set(root_ids)
    frontier = set(found)
    while frontier:
        children = set(db.scalars(select(UserGroup.id).where(UserGroup.parent_id.in_(frontier))))
        frontier = children - found
        found |= frontier
    return found


def group_ancestor_ids(db: Session, group_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """``group_ids`` and every group above them."""
    found: set[uuid.UUID] = set()
    frontier = set(group_ids)
    while frontier:
        found |= frontier
        parents = set(
            db.scalars(
                select(UserGroup.parent_id).where(
                    UserGroup.id.in_(frontier), UserGroup.parent_id.is_not(None)
                )
            )
        )
        frontier = parents - found
    return found


def default_group_id(user: User) -> uuid.UUID | None:
    for membership in user.memberships:
        if membership.is_default and membership.group.is_active:
            return membership.group_id
    return None


SYSTEM_GROUP_NAME = "System Administration"


def legacy_role(roles: Iterable[str]) -> str:
    """Deprecated single-role label kept in responses for the retiring front-end UI.

    It is display-only: no authorization check may use it.
    """
    values = set(roles)
    for role, label in (
        ("administrator", "administrator"),
        ("reviewer", "reviewer"),
        ("designer", "engineer"),
    ):
        if role in values:
            return label
    return "reader"


def ensure_system_group(db: Session, created_by: uuid.UUID) -> UserGroup:
    """The root group whose administrator members administer the system."""
    group = db.scalar(select(UserGroup).where(UserGroup.name == SYSTEM_GROUP_NAME))
    if group is None:
        group = UserGroup(name=SYSTEM_GROUP_NAME, created_by=created_by, is_active=True)
        db.add(group)
        db.flush()
    if db.get(GroupRole, {"group_id": group.id, "role": "administrator"}) is None:
        db.add(GroupRole(group_id=group.id, role="administrator"))
        db.flush()
    return group


def ensure_group(
    db: Session, name: str, roles: Iterable[str], created_by: uuid.UUID
) -> UserGroup:
    """The named root group, created if missing, offering at least ``roles``."""
    if name == SYSTEM_GROUP_NAME:
        group = ensure_system_group(db, created_by)
    else:
        group = db.scalar(select(UserGroup).where(UserGroup.name == name))
        if group is None:
            group = UserGroup(name=name, created_by=created_by, is_active=True)
            db.add(group)
            db.flush()
    for role in set(roles):
        if db.get(GroupRole, {"group_id": group.id, "role": role}) is None:
            db.add(GroupRole(group_id=group.id, role=role))
    db.flush()
    return group


def grant_roles(db: Session, user: User, group: UserGroup, roles: Iterable[str]) -> None:
    """Give ``user`` each of ``roles`` in ``group`` (the group must offer them)."""
    held = {(value.group_id, value.role) for value in user.memberships}
    has_default = any(value.is_default for value in user.memberships)
    for role in sorted(set(roles)):
        if (group.id, role) not in held:
            user.memberships.append(
                GroupMember(
                    group_id=group.id, role=role, is_default=not has_default, group=group
                )
            )
            has_default = True
    db.flush()
