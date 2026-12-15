import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.knowledge.generation_lock import exclusive_generation_lock
from modelryx.knowledge.generations import (
    GENERATION_TYPE,
    activate_generation,
    active_generation,
    build_generation,
    create_generation,
    get_generation,
)
from modelryx.models import KnowledgeSource

router = APIRouter(prefix="/api/v1/ai/index-generations", tags=["ai-index-generations"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]


class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, max_length=255)
    space_version: str | None = Field(default=None, min_length=1, max_length=100)
    # AI-09: a generation can use another vector size than the current one, for example
    # when moving to a model with fewer dimensions.
    dimensions: int | None = Field(default=None, ge=16, le=4000)


def response(row):
    metadata = row.metadata_json
    return {
        "id": row.id,
        "state": metadata["state"],
        "revisions": len(metadata["manifest"]),
        "built_revisions": len(metadata["built"]),
        "errors": metadata["errors"],
        "embedding_model": metadata["config"]["model"],
        "embedding_space": metadata["config"]["space"],
        "space_version": metadata["config"]["version"],
        "embedding_provider": metadata["config"].get("provider", "openai_compatible"),
        "dimensions": metadata["config"].get("dimensions", 1536),
        "created_at": row.created_at,
    }


def audit(db, principal, request, row, action):
    user = user_for_principal(db, principal)
    record_audit(
        db,
        actor_id=user.id,
        action=action,
        entity_type="index_generation",
        entity_id=row.id,
        request_id=request.state.request_id,
        details={"state": row.metadata_json["state"]},
    )
    return user.id


@router.post("", status_code=201)
def create(
    payload: GenerationRequest, request: Request, db: Db, principal: Actor, settings: Config
):
    require_admin(principal)
    row = create_generation(
        db,
        settings,
        model=payload.model,
        version=payload.space_version,
        dimensions=payload.dimensions,
    )
    audit(db, principal, request, row, "ai.index_generation.created")
    db.commit()
    return response(row)


@router.get("")
def listing(
    db: Db,
    principal: Actor,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    require_admin(principal)
    active = active_generation(db)
    rows = db.scalars(
        select(KnowledgeSource)
        .where(KnowledgeSource.source_object_type == GENERATION_TYPE)
        .order_by(KnowledgeSource.created_at.desc(), KnowledgeSource.id)
        .offset(offset)
        .limit(limit)
    )
    return {
        "active_generation_id": active.id if active else None,
        "generations": [response(row) for row in rows],
    }


@router.get("/{generation_id}")
def read(generation_id: uuid.UUID, db: Db, principal: Actor):
    require_admin(principal)
    return response(get_generation(db, generation_id))


@router.post("/{generation_id}/build")
def build(
    generation_id: uuid.UUID,
    request: Request,
    db: Db,
    principal: Actor,
    settings: Config,
    limit: Annotated[int, Query(ge=1, le=10)] = 1,
):
    require_admin(principal)
    row = build_generation(db, generation_id, settings, limit=limit)
    audit(db, principal, request, row, "ai.index_generation.built")
    db.commit()
    return response(row)


@router.post("/{generation_id}/activate")
def activate(
    generation_id: uuid.UUID, request: Request, db: Db, principal: Actor, settings: Config
):
    require_admin(principal)
    user = user_for_principal(db, principal)
    row = activate_generation(db, generation_id, settings, user.id)
    audit(db, principal, request, row, "ai.index_generation.activated")
    db.commit()
    return response(row)


@router.delete("/{generation_id}", status_code=204)
def remove(generation_id: uuid.UUID, request: Request, db: Db, principal: Actor):
    require_admin(principal)
    exclusive_generation_lock(db)
    row = get_generation(db, generation_id, lock=True)
    active = active_generation(db)
    if active and active.id == row.id:
        raise HTTPException(409, "Activate a different generation before deleting this one")
    audit(db, principal, request, row, "ai.index_generation.deleted")
    db.delete(row)
    db.commit()
    return Response(status_code=204)
