"""Saved 3D views of a revision's preview. See docs/architecture/model-views.md."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.api.previews import preview_artifact
from modelryx.core.access import require_readable_revision
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.models import ModelView, RevisionContentSnapshot, User
from modelryx.services.artifact_content import artifact_files_for_snapshot
from modelryx.services.model_view_state import ModelViewStateV1, StorableText

router = APIRouter(prefix="/api/v1", tags=["model-views"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]

# What a caller can choose. Copies in an approval request have the scope REVIEW.
Scope = Literal["PERSONAL", "SHARED"]
Name = Annotated[StorableText, Field(min_length=1, max_length=100)]
Description = Annotated[StorableText, Field(max_length=2_000)]
MAX_PERSONAL = 100
MAX_SHARED = 200


class ModelViewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: Name
    description: Description | None = None
    scope: Scope = "PERSONAL"
    snapshot_id: uuid.UUID
    state: ModelViewStateV1


class ModelViewPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: Name | None = None
    description: Description | None = None
    scope: Scope | None = None
    snapshot_id: uuid.UUID | None = None
    state: ModelViewStateV1 | None = None

    @model_validator(mode="after")
    def state_belongs_to_a_version(self):
        if (self.state is None) != (self.snapshot_id is None):
            raise ValueError("Send the state together with the version it was made on")
        return self


class ModelViewSummary(BaseModel):
    id: uuid.UUID
    revision_id: uuid.UUID
    snapshot_id: uuid.UUID
    version_number: int
    name: str
    description: str | None
    scope: str
    owner_id: uuid.UUID
    owner_name: str
    can_edit: bool
    can_delete: bool
    # False after the preview was generated again: measured points may no longer fit.
    same_preview: bool
    created_at: datetime
    updated_at: datetime


class ModelViewDetail(ModelViewSummary):
    state: dict


class ModelViewList(BaseModel):
    views: list[ModelViewSummary]
    can_share: bool


def can_share(principal: Principal) -> bool:
    return principal.can("item.author") or principal.can("revision.review")


def require_share(principal: Principal) -> None:
    if not can_share(principal):
        raise HTTPException(status_code=403, detail="Designer or reviewer role required to share")


def summary_fields(
    row: ModelView,
    *,
    owner_name: str,
    version_number: int,
    preview_sha256: str | None,
    user_id: uuid.UUID,
    principal: Principal,
) -> dict:
    # The copy in an approval request stays as it was submitted, also for its owner.
    owned = row.owner_id == user_id and row.scope != "REVIEW"
    return {
        "id": row.id,
        "revision_id": row.revision_id,
        "snapshot_id": row.snapshot_id,
        "version_number": version_number,
        "name": row.name,
        "description": row.description,
        "scope": row.scope,
        "owner_id": row.owner_id,
        "owner_name": owner_name,
        "can_edit": owned,
        "can_delete": owned or (row.scope == "SHARED" and principal.can("system.administer")),
        "same_preview": row.preview_sha256 == preview_sha256,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def current_preview_sha(
    db: Session, revision_id: uuid.UUID, snapshot_id: uuid.UUID
) -> str | None:
    files = artifact_files_for_snapshot(db, revision_id, snapshot_id)
    return next(
        (
            file.sha256
            for file in files
            if file.kind == "GLB" and file.original_filename == "model.glb"
        ),
        None,
    )


def detail(db: Session, row: ModelView, user: User, principal: Principal) -> ModelViewDetail:
    return ModelViewDetail(
        **summary_fields(
            row,
            owner_name=db.get_one(User, row.owner_id).display_name,
            version_number=db.get_one(RevisionContentSnapshot, row.snapshot_id).sequence,
            preview_sha256=current_preview_sha(db, row.revision_id, row.snapshot_id),
            user_id=user.id,
            principal=principal,
        ),
        state=row.state_json,
    )


def visible_view(
    db: Session, view_id: uuid.UUID, user: User, principal: Principal
) -> ModelView:
    """A view of a readable revision, unless it is someone else's personal one.

    Anything else is not disclosed.
    """
    row = db.get(ModelView, view_id)
    if row is None or (row.scope == "PERSONAL" and row.owner_id != user.id):
        raise HTTPException(status_code=404, detail="View not found")
    try:
        require_readable_revision(db, row.revision_id, principal)
    except HTTPException:
        raise HTTPException(status_code=404, detail="View not found") from None
    return row


def require_changeable(row: ModelView) -> None:
    if row.scope == "REVIEW":
        raise HTTPException(
            status_code=409, detail="A view in an approval request cannot be changed or deleted"
        )


def require_room(db: Session, revision_id: uuid.UUID, owner_id: uuid.UUID, scope: str) -> None:
    conditions = [ModelView.revision_id == revision_id, ModelView.scope == scope]
    if scope == "PERSONAL":
        conditions.append(ModelView.owner_id == owner_id)
    count = db.scalar(select(func.count()).select_from(ModelView).where(*conditions)) or 0
    if count >= (MAX_SHARED if scope == "SHARED" else MAX_PERSONAL):
        raise HTTPException(
            status_code=409,
            detail=f"This revision already has {count} of these views. Delete some first.",
        )


def flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="A view with this name already exists"
        ) from error


@router.get("/revisions/{revision_id}/model-views", response_model=ModelViewList)
def list_model_views(revision_id: uuid.UUID, db: Db, principal: Actor) -> ModelViewList:
    require_readable_revision(db, revision_id, principal)
    user = user_for_principal(db, principal)
    rows = db.execute(
        select(ModelView, User.display_name, RevisionContentSnapshot.sequence)
        .join(User, User.id == ModelView.owner_id)
        .join(RevisionContentSnapshot, RevisionContentSnapshot.id == ModelView.snapshot_id)
        .where(
            ModelView.revision_id == revision_id,
            or_(ModelView.scope != "PERSONAL", ModelView.owner_id == user.id),
        )
        # Shared views first, then the copies in approval requests.
        .order_by(ModelView.scope.desc(), func.lower(ModelView.name), ModelView.id)
    ).all()
    previews = {
        snapshot_id: current_preview_sha(db, revision_id, snapshot_id)
        for snapshot_id in {row.snapshot_id for row, _, _ in rows}
    }
    return ModelViewList(
        views=[
            ModelViewSummary(
                **summary_fields(
                    row,
                    owner_name=owner_name,
                    version_number=sequence,
                    preview_sha256=previews[row.snapshot_id],
                    user_id=user.id,
                    principal=principal,
                )
            )
            for row, owner_name, sequence in rows
        ],
        can_share=can_share(principal),
    )


@router.post(
    "/revisions/{revision_id}/model-views",
    response_model=ModelViewDetail,
    status_code=status.HTTP_201_CREATED,
)
def create_model_view(
    revision_id: uuid.UUID, payload: ModelViewCreate, request: Request, db: Db, principal: Actor
) -> ModelViewDetail:
    require_readable_revision(db, revision_id, principal)
    user = user_for_principal(db, principal)
    if payload.scope == "SHARED":
        require_share(principal)
    preview = preview_artifact(db, revision_id, "GLB", payload.snapshot_id)
    require_room(db, revision_id, user.id, payload.scope)
    row = ModelView(
        revision_id=revision_id,
        snapshot_id=payload.snapshot_id,
        preview_sha256=preview.sha256,
        owner_id=user.id,
        scope=payload.scope,
        name=payload.name,
        description=payload.description or None,
        state_json=payload.state.stored(),
    )
    db.add(row)
    flush(db)
    if row.scope == "SHARED":
        record_audit(
            db,
            actor_id=user.id,
            action="model_view.shared",
            entity_type="model_view",
            entity_id=row.id,
            request_id=request.state.request_id,
            details={"revision_id": str(revision_id), "name": row.name},
        )
    db.commit()
    return detail(db, row, user, principal)


@router.get("/model-views/{view_id}", response_model=ModelViewDetail)
def read_model_view(view_id: uuid.UUID, db: Db, principal: Actor) -> ModelViewDetail:
    user = user_for_principal(db, principal)
    return detail(db, visible_view(db, view_id, user, principal), user, principal)


@router.patch("/model-views/{view_id}", response_model=ModelViewDetail)
def update_model_view(
    view_id: uuid.UUID, payload: ModelViewPatch, request: Request, db: Db, principal: Actor
) -> ModelViewDetail:
    user = user_for_principal(db, principal)
    row = visible_view(db, view_id, user, principal)
    require_changeable(row)
    if row.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Only the owner can change this view")
    # Look things up before changing the row: a query would write the change too early.
    preview = (
        preview_artifact(db, row.revision_id, "GLB", payload.snapshot_id)
        if payload.snapshot_id is not None
        else None
    )
    was = row.scope
    if payload.scope is not None and payload.scope != was:
        if payload.scope == "SHARED":
            require_share(principal)
        require_room(db, row.revision_id, user.id, payload.scope)
        row.scope = payload.scope
    if payload.name is not None:
        row.name = payload.name
    if "description" in payload.model_fields_set:
        row.description = payload.description or None
    if payload.state is not None and payload.snapshot_id is not None and preview is not None:
        row.snapshot_id = payload.snapshot_id
        row.preview_sha256 = preview.sha256
        row.state_json = payload.state.stored()
    if "SHARED" in (was, row.scope) and payload.model_fields_set:
        action = "updated" if was == row.scope else "shared" if was == "PERSONAL" else "unshared"
        record_audit(
            db,
            actor_id=user.id,
            action=f"model_view.{action}",
            entity_type="model_view",
            entity_id=row.id,
            request_id=request.state.request_id,
            details={
                "revision_id": str(row.revision_id),
                "name": row.name,
                "changed": sorted(payload.model_fields_set),
            },
        )
    flush(db)
    db.commit()
    return detail(db, row, user, principal)


@router.delete("/model-views/{view_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_model_view(view_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> None:
    user = user_for_principal(db, principal)
    row = visible_view(db, view_id, user, principal)
    require_changeable(row)
    if row.owner_id != user.id and not principal.can("system.administer"):
        raise HTTPException(status_code=403, detail="Only the owner can delete this view")
    if row.scope == "SHARED":
        record_audit(
            db,
            actor_id=user.id,
            action="model_view.deleted",
            entity_type="model_view",
            entity_id=row.id,
            request_id=request.state.request_id,
            details={
                "revision_id": str(row.revision_id),
                "name": row.name,
                "owner_id": str(row.owner_id),
            },
        )
    db.delete(row)
    db.commit()
