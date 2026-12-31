"""Central read-authorization policy.

Every router, search path, AI tool and download that decides whether a
principal may read an item or revision goes through this module, so the rule
lives in one place.

The rule:

* An administrator can read everything.
* Item scope: an item with no restricting projects is General and readable by
  every signed-in user. An item restricted to one or more projects is readable
  only by members of at least one of them (``can_access_item`` /
  ``item_scope_condition``; the Python check and SQL predicate must agree).
* Imported items: an item imported from a list, or into the standard part library, has no
  revision until somebody adds its CAD file. Until then everyone who can access the item can
  read it (``is_library_entry`` / ``library_entry_condition``). Those from a list are also in
  the Library (``imported_item_condition``).
* Revision state: revisions in a readable state (READY or READY_WITH_WARNINGS)
  are readable by anyone who can read the item; drafts and other unfinished
  revisions only by the item's creator.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Select, and_, exists, or_, select, true
from sqlalchemy.orm import Session, aliased

from modelryx.core.audit import user_for_principal
from modelryx.core.auth import Principal
from modelryx.core.roles import ADMINISTER, group_subtree_ids, holds_permission_condition
from modelryx.models import (
    GroupMember,
    Item,
    ItemClassification,
    ItemProject,
    Project,
    ProjectGroup,
    ProjectMember,
    Revision,
    User,
    UserGroup,
)

READABLE_REVISION_STATES = frozenset({"READY", "READY_WITH_WARNINGS"})
_READABLE_STATES_SQL = ("READY", "READY_WITH_WARNINGS")
REUSE_ACCESS_CHOICES = ("NONE", "ADD_PROJECT", "MAKE_GENERAL")


def is_administrator(principal: Principal) -> bool:
    return principal.can("system.administer")


def is_readable_state(state: str | None) -> bool:
    return state in READABLE_REVISION_STATES


def readable_state_condition(state_column=Revision.state) -> ColumnElement[bool]:
    return state_column.in_(_READABLE_STATES_SQL)


def _user_id(db: Session, principal: Principal) -> uuid.UUID:
    return user_for_principal(db, principal).id


# --- projects ---------------------------------------------------------------


def member_project_ids_query(user_id: uuid.UUID) -> Select:
    """SQL: projects the user belongs to.

    A user belongs to a project directly, or through a project group: membership in that
    group or any group below it in the organization tree counts.
    """
    user_groups = (
        select(UserGroup.id, UserGroup.parent_id)
        .join(GroupMember, GroupMember.group_id == UserGroup.id)
        .where(GroupMember.user_id == user_id, UserGroup.is_active.is_(True))
        .cte(name="user_group_ancestors", recursive=True)
    )
    user_groups = user_groups.union(
        select(UserGroup.id, UserGroup.parent_id).join(
            user_groups, UserGroup.id == user_groups.c.parent_id
        )
    )
    direct = select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)
    via_group = select(ProjectGroup.project_id).where(
        ProjectGroup.group_id.in_(select(user_groups.c.id))
    )
    return direct.union(via_group)


def member_project_ids(db: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    return set(db.scalars(member_project_ids_query(user_id)))


def is_project_member(db: Session, project_id: uuid.UUID, principal: Principal) -> bool:
    return project_id in member_project_ids(db, _user_id(db, principal))


def can_access_project(db: Session, project: Project, principal: Principal) -> bool:
    """Administrators see every project; everyone else sees the projects they belong to."""
    return is_administrator(principal) or is_project_member(db, project.id, principal)


def item_project_ids(db: Session, item_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(ItemProject.project_id)
            .where(ItemProject.item_id == item_id)
            .order_by(ItemProject.added_at, ItemProject.project_id)
        )
    )


def item_projects(db: Session, item_id: uuid.UUID) -> list[Project]:
    return list(
        db.scalars(
            select(Project)
            .join(ItemProject, ItemProject.project_id == Project.id)
            .where(ItemProject.item_id == item_id)
            .order_by(Project.key)
        )
    )


# --- item scope -------------------------------------------------------------


def can_access_item(db: Session, item: Item, principal: Principal) -> bool:
    """Whether ``item`` is inside the principal's access scope.

    The scope is independent of revision state: it answers "may this person
    see this item at all".
    """
    if is_administrator(principal):
        return True
    restricting = set(item_project_ids(db, item.id))
    if not restricting:
        return True
    return bool(restricting & member_project_ids(db, _user_id(db, principal)))


def item_scope_condition_for_user(
    user_id: uuid.UUID, administrator: bool, item_entity=Item
) -> ColumnElement[bool]:
    if administrator:
        return true()
    restricted = exists().where(ItemProject.item_id == item_entity.id)
    member = exists().where(
        ItemProject.item_id == item_entity.id,
        ItemProject.project_id.in_(member_project_ids_query(user_id)),
    )
    return or_(~restricted, member)


def item_scope_condition(
    db: Session, principal: Principal, item_entity=Item
) -> ColumnElement[bool]:
    """SQL form of :func:`can_access_item` for list and search queries."""
    if is_administrator(principal):
        return true()
    return item_scope_condition_for_user(_user_id(db, principal), False, item_entity)


def item_reader_condition(
    db: Session, item: Item, user_id_column=User.id
) -> ColumnElement[bool]:
    """SQL: the user in ``user_id_column`` may access ``item``.

    The reverse of :func:`can_access_item`, for choosing people instead of items.
    """
    projects = item_project_ids(db, item.id)
    if not projects:
        return true()
    groups = group_subtree_ids(
        db, db.scalars(select(ProjectGroup.group_id).where(ProjectGroup.project_id.in_(projects)))
    )
    return or_(
        holds_permission_condition(ADMINISTER, user_id_column),
        exists().where(
            ProjectMember.user_id == user_id_column, ProjectMember.project_id.in_(projects)
        ),
        exists().where(
            GroupMember.user_id == user_id_column,
            GroupMember.group_id.in_(groups),
            GroupMember.group_id == UserGroup.id,
            UserGroup.is_active.is_(True),
        ),
    )


def readable_item_ids(
    db: Session, principal: Principal, item_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Subset of ``item_ids`` inside the principal's scope, in one query."""
    ids = set(item_ids)
    if not ids:
        return set()
    return set(
        db.scalars(select(Item.id).where(Item.id.in_(ids), item_scope_condition(db, principal)))
    )


def imported_item_condition(item_entity=Item) -> ColumnElement[bool]:
    """SQL: imported from a list of items, and still without a CAD file."""
    return and_(item_entity.current_revision_id.is_(None), item_entity.imported.is_(True))


def library_entry_condition() -> ColumnElement[bool]:
    """SQL form of :func:`is_library_entry`; combine it with the item scope."""
    # An alias, since the query often joins the classification itself.
    entry = aliased(ItemClassification)
    return and_(
        Item.current_revision_id.is_(None),
        or_(
            Item.imported.is_(True),
            exists().where(entry.item_id == Item.id, entry.library_entry.is_(True)),
        ),
    )


def is_library_entry(db: Session, item: Item) -> bool:
    """Whether ``item`` was imported and still has no CAD file."""
    if item.current_revision_id is not None:
        return False
    if item.imported:
        return True
    row = db.get(ItemClassification, item.id)
    return row is not None and row.library_entry


# --- revisions --------------------------------------------------------------


def can_see_unreleased(db: Session, item: Item, principal: Principal) -> bool:
    """Whether the principal may see revisions of ``item`` that are not ready."""
    if not can_access_item(db, item, principal):
        return False
    return is_administrator(principal) or item.created_by == _user_id(db, principal)


def can_read_revision(
    db: Session, revision: Revision, principal: Principal, item: Item | None = None
) -> bool:
    if item is None or item.id != revision.part_id:
        item = db.get(Item, revision.part_id)
    if item is None or not can_access_item(db, item, principal):
        return False
    if is_readable_state(revision.state) or is_administrator(principal):
        return True
    return item.created_by == _user_id(db, principal)


def can_follow_revision(db: Session, revision: Revision, principal: Principal) -> bool:
    """:func:`can_read_revision`, and authors may see the files of their own revision before it
    is ready, also on an item that someone else created."""
    if can_read_revision(db, revision, principal):
        return True
    item = db.get(Item, revision.part_id)
    return (
        item is not None
        and revision.created_by == _user_id(db, principal)
        and can_access_item(db, item, principal)
    )


def readable_revision_condition(
    db: Session,
    principal: Principal,
    *,
    state_column=Revision.state,
    item_entity=Item,
    include_unreleased: bool = True,
) -> ColumnElement[bool]:
    """SQL predicate matching :func:`can_read_revision` for a joined item/revision row.

    With ``include_unreleased=False`` only ready revisions in scope match, which
    is what list views use when the caller did not ask for incomplete items.
    """
    ready = readable_state_condition(state_column)
    if include_unreleased and not is_administrator(principal):
        ready = or_(ready, item_entity.created_by == _user_id(db, principal))
    elif include_unreleased:
        ready = true()
    return and_(ready, item_scope_condition(db, principal, item_entity))


def require_readable_revision(
    db: Session, revision_id: uuid.UUID, principal: Principal
) -> Revision:
    """Load a revision the principal may read, or answer 404 without disclosing it."""
    revision = db.get(Revision, revision_id)
    if revision is None or not can_read_revision(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    return revision


# --- assigning projects -----------------------------------------------------


def require_member_project(
    db: Session, project_id: uuid.UUID | None, principal: Principal
) -> Project | None:
    """Resolve the project an item is restricted to, or ``None`` for General.

    Only administrators and members of a project can restrict an item to it;
    any other project is reported as missing.
    """
    if project_id is None:
        return None
    project = db.get(Project, project_id)
    if project is None or not can_access_project(db, project, principal):
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def can_make_general(db: Session, item: Item, principal: Principal) -> bool:
    """Administrators, the item's creator, or a member of every project the item
    is restricted to may clear its restrictions."""
    if is_administrator(principal):
        return True
    user_id = _user_id(db, principal)
    if item.created_by == user_id:
        return True
    restricting = set(item_project_ids(db, item.id))
    return bool(restricting) and restricting <= member_project_ids(db, user_id)


def _as_project_ids(upload_projects) -> set[uuid.UUID]:
    if upload_projects is None:
        return set()
    if isinstance(upload_projects, uuid.UUID):
        return {upload_projects}
    return set(upload_projects)


def reuse_needs_choice(db: Session, item: Item, upload_projects) -> bool:
    """Reusing ``item`` from an upload in ``upload_projects`` (none = General).

    No change is needed when the item is General or shares a project with the
    upload. Otherwise the uploader must choose to add the upload's project to the
    item or make the item General.
    """
    restricting = set(item_project_ids(db, item.id))
    if not restricting:
        return False
    return not (restricting & _as_project_ids(upload_projects))


def apply_reuse_access(
    db: Session,
    item: Item,
    upload_projects,
    access: str,
    principal: Principal,
    actor_id: uuid.UUID | None,
    *,
    dry_run: bool = False,
) -> str | None:
    """Validate and apply the uploader's choice when reusing an existing item.

    ``upload_projects`` is the upload's project id, a list of ids, or None for
    General. Returns the change (``"ADD_PROJECT"`` or ``"MAKE_GENERAL"``) or
    ``None`` when nothing changes. Raises 409 when a choice is needed but missing
    or not allowed. With ``dry_run`` it only validates.
    """
    if not can_access_item(db, item, principal):
        # Only readable items are offered for reuse; an identical file from a project
        # the uploader cannot read must be checked in as a new, independent item.
        raise HTTPException(status_code=404, detail="A selected duplicate is not available")
    if not reuse_needs_choice(db, item, upload_projects):
        return None
    upload_ids = _as_project_ids(upload_projects)
    label = item.part_number
    if access == "ADD_PROJECT":
        if not upload_ids:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{label} is restricted to other projects. Choose a project for this upload "
                    "to add it to, or make the item General."
                ),
            )
        for project_id in upload_ids:
            require_member_project(db, project_id, principal)
        if not dry_run:
            existing = set(item_project_ids(db, item.id))
            for project_id in sorted(upload_ids - existing, key=str):
                db.add(ItemProject(item_id=item.id, project_id=project_id, added_by=actor_id))
            db.flush()
        return "ADD_PROJECT"
    if access == "MAKE_GENERAL":
        if not can_make_general(db, item, principal):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Only an administrator, the creator of {label} or a member of all its "
                    "projects can make it General. Add this upload's project instead."
                ),
            )
        if not dry_run:
            for row in db.scalars(select(ItemProject).where(ItemProject.item_id == item.id)):
                db.delete(row)
            db.flush()
        return "MAKE_GENERAL"
    raise HTTPException(
        status_code=409,
        detail=(
            f"{label} is restricted to other projects. Choose whether to add this upload's "
            "project to it or make it General."
        ),
    )


def reuse_restriction(db: Session, item: Item, principal: Principal) -> dict:
    """What an uploader is shown about an exact duplicate's projects.

    Only items that the uploader can read are offered. They see the project keys so they
    can choose to add their upload's project or, when allowed, make the item General.
    """
    projects = item_projects(db, item.id)
    return {
        "restricted_projects": [
            {"id": str(project.id), "key": project.key, "name": project.name}
            for project in projects
        ],
        "can_make_general": bool(projects) and can_make_general(db, item, principal),
    }
