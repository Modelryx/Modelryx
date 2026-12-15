"""Projects: restricting who can read an item.

Administrators create projects and manage their members. Everyone else sees the
projects they belong to, which are the projects they can upload into.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.api.items import get_item_or_404
from modelryx.core.access import (
    can_access_project,
    can_make_general,
    is_administrator,
    item_project_ids,
    item_projects,
    member_project_ids,
)
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.models import (
    Item,
    ItemDuplicateLink,
    ItemProject,
    Project,
    ProjectGroup,
    ProjectMember,
    User,
    UserGroup,
)
from modelryx.models.schemas import (
    DuplicateLinkItem,
    DuplicateLinkResponse,
    ItemProjectsResponse,
    ItemProjectsUpdate,
    ProjectCreate,
    ProjectGroupAdd,
    ProjectGroupResponse,
    ProjectMemberAdd,
    ProjectMemberResponse,
    ProjectResponse,
    ProjectSummary,
    ProjectUpdate,
)

router = APIRouter(prefix="/api/v1", tags=["projects"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]


def require_admin(principal: Principal) -> None:
    if not is_administrator(principal):
        raise HTTPException(status_code=403, detail="Administrator role required")


def _project_or_404(db: Session, project_id: uuid.UUID, principal: Principal) -> Project:
    project = db.get(Project, project_id)
    if project is None or not can_access_project(db, project, principal):
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _responses(db: Session, projects: list[Project], principal: Principal) -> list[ProjectResponse]:
    ids = [project.id for project in projects]
    member_counts = dict(
        db.execute(
            select(ProjectMember.project_id, func.count())
            .where(ProjectMember.project_id.in_(ids))
            .group_by(ProjectMember.project_id)
        ).all()
    )
    item_counts = (
        dict(
            db.execute(
                select(ItemProject.project_id, func.count())
                .where(ItemProject.project_id.in_(ids))
                .group_by(ItemProject.project_id)
            ).all()
        )
        if is_administrator(principal)
        else {}
    )
    group_counts = dict(
        db.execute(
            select(ProjectGroup.project_id, func.count())
            .where(ProjectGroup.project_id.in_(ids))
            .group_by(ProjectGroup.project_id)
        ).all()
    )
    memberships = member_project_ids(db, user_for_principal(db, principal).id)
    return [
        ProjectResponse(
            id=project.id,
            key=project.key,
            name=project.name,
            description=project.description,
            member_count=member_counts.get(project.id, 0),
            group_count=group_counts.get(project.id, 0),
            item_count=item_counts.get(project.id, 0) if is_administrator(principal) else None,
            is_member=project.id in memberships,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )
        for project in projects
    ]


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects(db: Db, principal: Actor) -> list[ProjectResponse]:
    query = select(Project).order_by(Project.key)
    if not is_administrator(principal):
        query = query.where(
            Project.id.in_(member_project_ids(db, user_for_principal(db, principal).id))
        )
    return _responses(db, list(db.scalars(query)), principal)


@router.get("/projects/{project_id}", response_model=ProjectResponse)
def read_project(project_id: uuid.UUID, db: Db, principal: Actor) -> ProjectResponse:
    return _responses(db, [_project_or_404(db, project_id, principal)], principal)[0]


@router.post("/projects", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreate, request: Request, db: Db, principal: Actor
) -> ProjectResponse:
    require_admin(principal)
    user = user_for_principal(db, principal)
    key = payload.key.upper()
    if db.scalar(select(Project.id).where(func.upper(Project.key) == key)) is not None:
        raise HTTPException(status_code=409, detail="Project key already exists")
    project = Project(
        key=key,
        name=payload.name,
        description=payload.description,
        created_by=user.id,
    )
    db.add(project)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Project key already exists") from exc
    record_audit(
        db,
        actor_id=user.id,
        action="project.created",
        entity_type="project",
        entity_id=project.id,
        request_id=request.state.request_id,
        details={"key": project.key},
    )
    db.commit()
    db.refresh(project)
    return _responses(db, [project], principal)[0]


@router.patch("/projects/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: uuid.UUID, payload: ProjectUpdate, request: Request, db: Db, principal: Actor
) -> ProjectResponse:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    changes = payload.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise HTTPException(status_code=422, detail="Project name is required")
    for field, value in changes.items():
        setattr(project, field, value)
    user = user_for_principal(db, principal)
    record_audit(
        db,
        actor_id=user.id,
        action="project.updated",
        entity_type="project",
        entity_id=project.id,
        request_id=request.state.request_id,
        details={"changes": sorted(changes)},
    )
    db.commit()
    db.refresh(project)
    return _responses(db, [project], principal)[0]


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> Response:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    if (
        db.scalar(select(ItemProject.item_id).where(ItemProject.project_id == project.id).limit(1))
        is not None
    ):
        raise HTTPException(
            status_code=409,
            detail="Remove this project from every item before deleting it",
        )
    user = user_for_principal(db, principal)
    record_audit(
        db,
        actor_id=user.id,
        action="project.deleted",
        entity_type="project",
        entity_id=project.id,
        request_id=request.state.request_id,
        details={"key": project.key},
    )
    db.delete(project)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/projects/{project_id}/members", response_model=list[ProjectMemberResponse])
def list_project_members(
    project_id: uuid.UUID, db: Db, principal: Actor
) -> list[ProjectMemberResponse]:
    project = _project_or_404(db, project_id, principal)
    rows = db.execute(
        select(ProjectMember, User)
        .join(User, User.id == ProjectMember.user_id)
        .where(ProjectMember.project_id == project.id)
        .order_by(User.display_name)
    ).all()
    return [
        ProjectMemberResponse(
            user_id=user.id,
            username=user.external_subject,
            display_name=user.display_name,
            added_at=member.added_at,
        )
        for member, user in rows
    ]


@router.post(
    "/projects/{project_id}/members",
    response_model=ProjectMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_project_member(
    project_id: uuid.UUID, payload: ProjectMemberAdd, request: Request, db: Db, principal: Actor
) -> ProjectMemberResponse:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    member_user = db.get(User, payload.user_id)
    if member_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    actor = user_for_principal(db, principal)
    member = db.get(ProjectMember, {"project_id": project.id, "user_id": member_user.id})
    if member is None:
        member = ProjectMember(project_id=project.id, user_id=member_user.id, added_by=actor.id)
        db.add(member)
        db.flush()
        record_audit(
            db,
            actor_id=actor.id,
            action="project.member_added",
            entity_type="project",
            entity_id=project.id,
            request_id=request.state.request_id,
            details={"user_id": str(member_user.id)},
        )
        db.commit()
        db.refresh(member)
    return ProjectMemberResponse(
        user_id=member_user.id,
        username=member_user.external_subject,
        display_name=member_user.display_name,
        added_at=member.added_at,
    )


@router.delete("/projects/{project_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_project_member(
    project_id: uuid.UUID, user_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> Response:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    member = db.get(ProjectMember, {"project_id": project.id, "user_id": user_id})
    if member is None:
        raise HTTPException(status_code=404, detail="Project member not found")
    actor = user_for_principal(db, principal)
    db.delete(member)
    record_audit(
        db,
        actor_id=actor.id,
        action="project.member_removed",
        entity_type="project",
        entity_id=project.id,
        request_id=request.state.request_id,
        details={"user_id": str(user_id)},
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/projects/{project_id}/groups", response_model=list[ProjectGroupResponse])
def list_project_groups(
    project_id: uuid.UUID, db: Db, principal: Actor
) -> list[ProjectGroupResponse]:
    project = _project_or_404(db, project_id, principal)
    rows = db.execute(
        select(ProjectGroup, UserGroup)
        .join(UserGroup, UserGroup.id == ProjectGroup.group_id)
        .where(ProjectGroup.project_id == project.id)
        .order_by(UserGroup.name)
    ).all()
    return [
        ProjectGroupResponse(
            group_id=group.id, name=group.name, is_active=group.is_active, added_at=link.added_at
        )
        for link, group in rows
    ]


@router.post(
    "/projects/{project_id}/groups",
    response_model=ProjectGroupResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_project_group(
    project_id: uuid.UUID, payload: ProjectGroupAdd, request: Request, db: Db, principal: Actor
) -> ProjectGroupResponse:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    group = db.get(UserGroup, payload.group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    actor = user_for_principal(db, principal)
    link = db.get(ProjectGroup, {"project_id": project.id, "group_id": group.id})
    if link is None:
        link = ProjectGroup(project_id=project.id, group_id=group.id, added_by=actor.id)
        db.add(link)
        db.flush()
        record_audit(
            db,
            actor_id=actor.id,
            action="project.group_added",
            entity_type="project",
            entity_id=project.id,
            request_id=request.state.request_id,
            details={"group_id": str(group.id), "group_name": group.name},
        )
        db.commit()
        db.refresh(link)
    return ProjectGroupResponse(
        group_id=group.id, name=group.name, is_active=group.is_active, added_at=link.added_at
    )


@router.delete("/projects/{project_id}/groups/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_project_group(
    project_id: uuid.UUID, group_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> Response:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    link = db.get(ProjectGroup, {"project_id": project.id, "group_id": group_id})
    if link is None:
        raise HTTPException(status_code=404, detail="Project group not found")
    actor = user_for_principal(db, principal)
    db.delete(link)
    record_audit(
        db,
        actor_id=actor.id,
        action="project.group_removed",
        entity_type="project",
        entity_id=project.id,
        request_id=request.state.request_id,
        details={"group_id": str(group_id)},
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _item_projects_response(db: Session, item_id: uuid.UUID) -> ItemProjectsResponse:
    projects = item_projects(db, item_id)
    return ItemProjectsResponse(
        item_id=item_id,
        is_general=not projects,
        projects=[ProjectSummary(id=p.id, key=p.key, name=p.name) for p in projects],
    )


@router.get("/items/{item_id}/projects", response_model=ItemProjectsResponse)
def read_item_projects(item_id: uuid.UUID, db: Db, principal: Actor) -> ItemProjectsResponse:
    get_item_or_404(db, item_id, principal)
    return _item_projects_response(db, item_id)


@router.put("/items/{item_id}/projects", response_model=ItemProjectsResponse)
def set_item_projects(
    item_id: uuid.UUID, payload: ItemProjectsUpdate, request: Request, db: Db, principal: Actor
) -> ItemProjectsResponse:
    """Replace the projects an item is restricted to; an empty list makes it General.

    Administrators can set any list. The item's creator, or a member of every
    project the item is currently restricted to, can set a list made only of
    projects they belong to.
    """
    item = get_item_or_404(db, item_id, principal)
    actor = user_for_principal(db, principal)
    target = list(dict.fromkeys(payload.project_ids))
    if not can_make_general(db, item, principal):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only an administrator, the item's creator or a member of all its projects "
                "can change its projects"
            ),
        )
    projects = {
        project.id: project for project in db.scalars(select(Project).where(Project.id.in_(target)))
    }
    if len(projects) != len(target) or not all(
        can_access_project(db, projects[project_id], principal) for project_id in target
    ):
        raise HTTPException(status_code=404, detail="Project not found")
    previous = item_project_ids(db, item.id)
    if set(previous) != set(target):
        for row in db.scalars(select(ItemProject).where(ItemProject.item_id == item.id)):
            if row.project_id not in target:
                db.delete(row)
        for project_id in target:
            if project_id not in previous:
                db.add(ItemProject(item_id=item.id, project_id=project_id, added_by=actor.id))
        record_audit(
            db,
            actor_id=actor.id,
            action="item.projects_changed",
            entity_type="item",
            entity_id=item.id,
            request_id=request.state.request_id,
            details={
                "from": [str(value) for value in previous],
                "to": [projects[value].key for value in target],
            },
        )
        db.commit()
    return _item_projects_response(db, item.id)


def _duplicate_link_item(db: Session, item: Item) -> DuplicateLinkItem:
    creator = db.get(User, item.created_by) if item.created_by else None
    return DuplicateLinkItem(
        id=item.id,
        item_number=item.part_number,
        name=item.name,
        created_by_name=creator.display_name if creator else None,
        projects=[
            ProjectSummary(id=p.id, key=p.key, name=p.name) for p in item_projects(db, item.id)
        ],
    )


@router.get("/admin/duplicate-links", response_model=list[DuplicateLinkResponse])
def list_duplicate_links(db: Db, principal: Actor) -> list[DuplicateLinkResponse]:
    """Items checked in from a file identical to an item their creator could not read.

    Administrators only: the link reveals that both items exist.
    """
    require_admin(principal)
    rows = db.scalars(select(ItemDuplicateLink).order_by(ItemDuplicateLink.created_at.desc()))
    responses = []
    for link in rows:
        item = db.get(Item, link.item_id)
        original = db.get(Item, link.duplicate_of_item_id)
        if item is None or original is None:
            continue
        responses.append(
            DuplicateLinkResponse(
                item=_duplicate_link_item(db, item),
                duplicate_of=_duplicate_link_item(db, original),
                sha256=link.sha256,
                created_at=link.created_at,
            )
        )
    return responses


@router.delete(
    "/admin/duplicate-links/{item_id}/{duplicate_of_item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def dismiss_duplicate_link(
    item_id: uuid.UUID,
    duplicate_of_item_id: uuid.UUID,
    request: Request,
    db: Db,
    principal: Actor,
) -> Response:
    """Dismiss a link once the items were merged or reviewed as intentionally separate."""
    require_admin(principal)
    link = db.get(ItemDuplicateLink, (item_id, duplicate_of_item_id))
    if link is None:
        raise HTTPException(status_code=404, detail="Duplicate link not found")
    db.delete(link)
    record_audit(
        db,
        actor_id=user_for_principal(db, principal).id,
        action="item.duplicate_link_dismissed",
        entity_type="item",
        entity_id=item_id,
        request_id=request.state.request_id,
        details={"duplicate_of_item_id": str(duplicate_of_item_id)},
    )
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
