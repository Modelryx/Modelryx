from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.core.audit import user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.services.ai_capacity import CapacityPolicy, capacity_status, update_policy

router = APIRouter(prefix="/api/v1/ai/capacity", tags=["ai-capacity"])
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]
Db = Annotated[Session, Depends(get_db)]


@router.get("")
def status(principal: Actor, settings: Config):
    require_admin(principal)
    try:
        return capacity_status(settings)
    except SQLAlchemyError:
        raise HTTPException(
            503, "AI capacity storage is unavailable", headers={"Retry-After": "5"}
        ) from None


@router.put("")
def configure(payload: CapacityPolicy, db: Db, principal: Actor, settings: Config):
    require_admin(principal)
    user = user_for_principal(db, principal)
    try:
        update_policy(settings, payload, user.id)
        return capacity_status(settings)
    except SQLAlchemyError:
        raise HTTPException(
            503, "AI capacity storage is unavailable", headers={"Retry-After": "5"}
        ) from None
