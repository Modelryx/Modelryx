"""Projects: the scope that controls who can read an item.

Administrators create projects and manage their members. Everyone can list the
projects they can read, which is what item creation offers as choices.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.api.items import get_item_or_404, item_response
from modelryx.core.access import (
    accessible_project_ids_query,
    can_access_project,
    is_administrator,
    require_project_access,
)
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.models import GENERAL_PROJECT_ID, Item, Project, ProjectMember, User
from modelryx.models.schemas import (
    ItemProjectChange,
    ItemResponse,
    ProjectCreate,
    ProjectMemberAdd,
    ProjectMemberResponse,
    ProjectResponse,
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
                select(Item.project_id, func.count())
                .where(Item.project_id.in_(ids))
                .group_by(Item.project_id)
            ).all()
        )
        if is_administrator(principal)
        else {}
    )
    user_id = user_for_principal(db, principal).id
    memberships = set(
        db.scalars(
            select(ProjectMember.project_id).where(
                ProjectMember.project_id.in_(ids), ProjectMember.user_id == user_id
            )
        )
    )
    return [
        ProjectResponse(
            id=project.id,
            key=project.key,
            name=project.name,
            description=project.description,
            is_open=project.is_open,
            is_default=project.id == GENERAL_PROJECT_ID,
            member_count=member_counts.get(project.id, 0),
            item_count=item_counts.get(project.id, 0) if is_administrator(principal) else None,
            is_member=project.id in memberships,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )
        for project in projects
    ]


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects(db: Db, principal: Actor) -> list[ProjectResponse]:
    query = select(Project).order_by(Project.id != GENERAL_PROJECT_ID, Project.key)
    if not is_administrator(principal):
        query = query.where(
            Project.id.in_(accessible_project_ids_query(user_for_principal(db, principal).id))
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
        is_open=payload.is_open,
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
        details={"key": project.key, "is_open": project.is_open},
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
    if "is_open" in changes and changes["is_open"] is None:
        raise HTTPException(status_code=422, detail="is_open must be true or false")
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
        details={"changes": sorted(changes), "is_open": project.is_open},
    )
    db.commit()
    db.refresh(project)
    return _responses(db, [project], principal)[0]


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> Response:
    require_admin(principal)
    project = _project_or_404(db, project_id, principal)
    if project.id == GENERAL_PROJECT_ID:
        raise HTTPException(status_code=409, detail="The General project cannot be deleted")
    if db.scalar(select(Item.id).where(Item.project_id == project.id).limit(1)) is not None:
        raise HTTPException(
            status_code=409, detail="Move every item out of the project before deleting it"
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


@router.put("/items/{item_id}/project", response_model=ItemResponse)
def move_item_to_project(
    item_id: uuid.UUID, payload: ItemProjectChange, request: Request, db: Db, principal: Actor
) -> ItemResponse:
    """Move an item to another project.

    Administrators can move any item. The item's creator can move it between
    projects they can read. Everyone else is refused.
    """
    item = get_item_or_404(db, item_id, principal)
    actor = user_for_principal(db, principal)
    if not is_administrator(principal) and item.created_by != actor.id:
        raise HTTPException(
            status_code=403, detail="Only the item's creator or an administrator can move it"
        )
    target = require_project_access(db, payload.project_id, principal)
    previous = item.project_id
    if previous != target.id:
        item.project_id = target.id
        record_audit(
            db,
            actor_id=actor.id,
            action="item.project_changed",
            entity_type="item",
            entity_id=item.id,
            request_id=request.state.request_id,
            details={"from_project_id": str(previous), "to_project": target.key},
        )
        db.commit()
        db.refresh(item)
    return item_response(item)
