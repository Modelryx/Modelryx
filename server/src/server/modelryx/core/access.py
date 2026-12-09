"""Central read-authorization policy.

Every router, search path, AI tool and download that decides whether a
principal may read an item or revision goes through this module, so the rule
lives in one place.

Today's rule:

* An administrator can read everything.
* Anyone else can read revisions in a readable state (READY or
  READY_WITH_WARNINGS); drafts and other unfinished revisions are visible only
  to the item's creator.
* On top of the revision-state rule, an item must be inside the principal's
  access scope: its project must be open or the principal must be a member
  (``can_access_item`` / ``item_scope_condition``). The Python check and the
  SQL predicate must agree; tests assert that.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, or_, select, true
from sqlalchemy.orm import Session

from modelryx.core.audit import user_for_principal
from modelryx.core.auth import Principal
from modelryx.models import GENERAL_PROJECT_ID, Item, Project, ProjectMember, Revision

READABLE_REVISION_STATES = frozenset({"READY", "READY_WITH_WARNINGS"})
_READABLE_STATES_SQL = ("READY", "READY_WITH_WARNINGS")


def is_administrator(principal: Principal) -> bool:
    return principal.role == "administrator"


def is_readable_state(state: str | None) -> bool:
    return state in READABLE_REVISION_STATES


def readable_state_condition(state_column=Revision.state) -> ColumnElement[bool]:
    return state_column.in_(_READABLE_STATES_SQL)


def _user_id(db: Session, principal: Principal) -> uuid.UUID:
    return user_for_principal(db, principal).id


# --- item scope -------------------------------------------------------------


def accessible_project_ids_query(user_id: uuid.UUID):
    """Projects a non-administrator can read: open projects and their memberships."""
    return select(Project.id).where(
        or_(
            Project.is_open.is_(True),
            Project.id.in_(
                select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)
            ),
        )
    )


def can_access_project(db: Session, project: Project, principal: Principal) -> bool:
    if is_administrator(principal) or project.is_open:
        return True
    return (
        db.get(ProjectMember, {"project_id": project.id, "user_id": _user_id(db, principal)})
        is not None
    )


def accessible_project_ids(
    db: Session, principal: Principal, project_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Subset of ``project_ids`` the principal can read, in one query."""
    ids = set(project_ids)
    if not ids:
        return set()
    query = select(Project.id).where(Project.id.in_(ids))
    if not is_administrator(principal):
        query = query.where(Project.id.in_(accessible_project_ids_query(_user_id(db, principal))))
    return set(db.scalars(query))


def can_access_item(db: Session, item: Item, principal: Principal) -> bool:
    """Whether ``item`` is inside the principal's access scope (its project).

    The scope is independent of revision state: it answers "may this person
    see this item at all".
    """
    if is_administrator(principal):
        return True
    project = db.get(Project, item.project_id)
    return project is not None and can_access_project(db, project, principal)


def item_scope_condition_for_user(
    user_id: uuid.UUID, administrator: bool, item_entity=Item
) -> ColumnElement[bool]:
    if administrator:
        return true()
    return item_entity.project_id.in_(accessible_project_ids_query(user_id))


def item_scope_condition(
    db: Session, principal: Principal, item_entity=Item
) -> ColumnElement[bool]:
    """SQL form of :func:`can_access_item` for list and search queries."""
    if is_administrator(principal):
        return true()
    return item_scope_condition_for_user(_user_id(db, principal), False, item_entity)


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


def readable_item_ids(
    db: Session, principal: Principal, item_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID]:
    """Subset of ``item_ids`` inside the principal's scope."""
    ids = set(item_ids)
    if not ids:
        return set()
    return set(
        db.scalars(select(Item.id).where(Item.id.in_(ids), item_scope_condition(db, principal)))
    )


def require_project_access(
    db: Session, project_id: uuid.UUID | None, principal: Principal
) -> Project:
    """Resolve the project a new or moved item goes into.

    ``None`` means the default General project. A project the principal cannot
    read is reported as missing so its existence is not disclosed.
    """
    project = db.get(Project, project_id or GENERAL_PROJECT_ID)
    if project is None or not can_access_project(db, project, principal):
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def require_readable_revision(
    db: Session, revision_id: uuid.UUID, principal: Principal
) -> Revision:
    """Load a revision the principal may read, or answer 404 without disclosing it."""
    revision = db.get(Revision, revision_id)
    if revision is None or not can_read_revision(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    return revision
