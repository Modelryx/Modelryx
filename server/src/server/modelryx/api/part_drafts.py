"""New parts from a form: build one, look at it, and take it to the check-in page."""

import json
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from modelryx_worker_sdk.part_form import FormError, read_form
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.cad import Actor, Config, Db, _require_cad_editor, require_cad_editing
from modelryx.api.staging import (
    RESUMABLE_STAGING_STATUSES,
    StagingCreateRequest,
    StagingFileRequest,
    open_staging,
    record_staging_metadata,
)
from modelryx.cad.part_drafts import (
    MAX_OPEN_DRAFTS,
    create_part_draft,
    file_key,
    offering_worker,
    open_draft_count,
    remove_files,
)
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal
from modelryx.models import AIActionProposal, PartDraft, StagingFile, StagingSession
from modelryx.services.staging_workflow import workflow_data
from modelryx.services.storage import get_storage

router = APIRouter(
    prefix="/api/v1/part-drafts",
    tags=["part-drafts"],
    dependencies=[Depends(require_cad_editing)],
    include_in_schema=False,
)
MAX_FORM_BYTES = 64 * 1024
FILES = {
    "source": "application/octet-stream",
    "model": "model/gltf-binary",
    "preview": "application/json",
    "metadata": "application/json",
    "step": "model/step",
}


class PartDraftCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    form: dict[str, Any]
    worker_id: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def name_is_readable(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or not value.isprintable():
            raise ValueError("The name must have letters or digits that can be shown")
        return value

    @field_validator("form")
    @classmethod
    def form_is_small(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value)) > MAX_FORM_BYTES:
            raise ValueError("The form is too large")
        return value


class PartDraftFile(BaseModel):
    url: str
    byte_size: int


class PartDraftSize(BaseModel):
    label: str
    value: str
    # Not in the description that the person gave.
    assumed: bool


class PartDraftResponse(BaseModel):
    id: uuid.UUID
    name: str
    file_name: str
    status: Literal["QUEUED", "RUNNING", "READY", "FAILED", "DISCARDED", "CHECKED_IN"]
    form: dict[str, Any]
    # The form in words, one row for each size.
    sizes: list[PartDraftSize]
    # What the person asked for that the form has no place for.
    left_out: list[str]
    # Why it failed, or what it is waiting for.
    detail: str | None
    measured: dict[str, Any]
    files: dict[str, PartDraftFile]
    staging_id: uuid.UUID | None
    # Whether the check-in can be opened, for the first time or again.
    can_check_in: bool
    # The Item that the check-in made.
    item_id: uuid.UUID | None
    created_at: datetime
    expires_at: datetime


class PartDraftCheckInResponse(BaseModel):
    draft_id: uuid.UUID
    staging_id: uuid.UUID


def _sizes(db: Session, draft: PartDraft) -> tuple[list[dict[str, Any]], list[str]]:
    """What the person confirmed, or the form in the same words if it did not come from a chat."""
    from modelryx.assistant.part_forms import describe

    # A part that was made in Ask Modelryx has the ID of its proposal.
    proposal = db.get(AIActionProposal, draft.id)
    if proposal is not None and proposal.tool_name == "create_part":
        preview = proposal.preview_json
        return preview.get("sizes", []), preview.get("left_out", [])
    return describe(read_form(draft.form_json), []), []


def _check_in_state(db: Session, draft: PartDraft) -> tuple[bool, str | None]:
    """Whether the check-in can be opened, and the Item that it made."""
    if draft.status != "CHECKED_IN":
        return draft.status == "READY", None
    staging = db.get(StagingSession, draft.staging_id) if draft.staging_id else None
    if staging is None or staging.status == "CANCELLED":
        return True, None
    submitted = workflow_data(staging).get("state") in {"QUEUED", "RUNNING"}
    return (
        staging.status in RESUMABLE_STAGING_STATUSES and not submitted,
        (staging.result_json or {}).get("item_id"),
    )


def _response(db: Session, draft: PartDraft) -> PartDraftResponse:
    result = draft.result_json or {}
    sizes, left_out = _sizes(db, draft)
    can_check_in, item_id = _check_in_state(db, draft)
    return PartDraftResponse(
        id=draft.id,
        name=draft.name,
        file_name=draft.file_name,
        status=draft.status,
        form=draft.form_json,
        sizes=sizes,
        left_out=left_out,
        detail=draft.error_detail,
        measured=result.get("measured", {}),
        files={
            name: PartDraftFile(
                url=f"/api/v1/part-drafts/{draft.id}/files/{name}", byte_size=file["byte_size"]
            )
            for name, file in result.get("files", {}).items()
        },
        staging_id=draft.staging_id,
        can_check_in=can_check_in,
        item_id=item_id,
        created_at=draft.created_at,
        expires_at=draft.expires_at,
    )


def _owned(
    db: Session, draft_id: uuid.UUID, principal: Principal, *, lock: bool = False
) -> PartDraft:
    _require_cad_editor(principal)
    statement = select(PartDraft).where(PartDraft.id == draft_id)
    draft = db.scalar(statement.with_for_update() if lock else statement)
    user = user_for_principal(db, principal)
    if draft is None or (not principal.can("system.administer") and draft.owner_id != user.id):
        raise HTTPException(status_code=404, detail="Part draft not found")
    return draft


@router.post("", response_model=PartDraftResponse, status_code=status.HTTP_201_CREATED)
def create_draft(
    payload: PartDraftCreateRequest, request: Request, db: Db, principal: Actor, settings: Config
) -> PartDraftResponse:
    _require_cad_editor(principal)
    user = user_for_principal(db, principal)
    if open_draft_count(db, user.id) >= MAX_OPEN_DRAFTS:
        raise HTTPException(
            status_code=409,
            detail=f"You already have {MAX_OPEN_DRAFTS} new parts that are being built",
        )
    try:
        worker = offering_worker(db, settings, payload.worker_id)
        draft = create_part_draft(
            db,
            settings,
            owner_id=user.id,
            name=payload.name,
            form=payload.form,
            worker=worker,
            request_id=request.state.request_id,
        )
    except FormError as exc:
        raise HTTPException(
            status_code=422,
            detail={"message": "The form of the part is not right", "problems": exc.problems},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return _response(db, draft)


@router.get("", response_model=list[PartDraftResponse])
def list_drafts(db: Db, principal: Actor) -> list[PartDraftResponse]:
    """Your own new parts, newest first, without the discarded ones."""
    _require_cad_editor(principal)
    user = user_for_principal(db, principal)
    drafts = db.scalars(
        select(PartDraft)
        .where(PartDraft.owner_id == user.id, PartDraft.status != "DISCARDED")
        .order_by(PartDraft.created_at.desc(), PartDraft.id)
        .limit(50)
    )
    return [_response(db, draft) for draft in drafts]


@router.get("/{draft_id}", response_model=PartDraftResponse)
def get_draft(draft_id: uuid.UUID, db: Db, principal: Actor) -> PartDraftResponse:
    return _response(db, _owned(db, draft_id, principal))


@router.get("/{draft_id}/files/{name}")
def get_draft_file(
    draft_id: uuid.UUID, name: str, db: Db, principal: Actor, settings: Config
) -> Response:
    draft = _owned(db, draft_id, principal)
    key = file_key(draft, name) if name in FILES else None
    if key is None:
        raise HTTPException(status_code=404, detail="The part draft has no such file")
    stem, _, extension = draft.file_name.rpartition(".")
    names = {"source": f"{stem}.{extension}", "model": f"{stem}.glb", "step": f"{stem}.step"}
    try:
        return get_storage(settings).file_response(
            key,
            media_type=FILES[name],
            filename=names.get(name, f"{name}.json"),
            headers={"Cache-Control": "private, no-store"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="The part draft has no such file") from exc


@router.post("/{draft_id}/discard", response_model=PartDraftResponse)
def discard_draft(
    draft_id: uuid.UUID, request: Request, db: Db, principal: Actor, settings: Config
) -> PartDraftResponse:
    """Stop building the part, or throw the result away."""
    draft = _owned(db, draft_id, principal, lock=True)
    if draft.status == "CHECKED_IN":
        raise HTTPException(status_code=409, detail="This part was already taken to the check-in")
    if draft.status != "DISCARDED":
        # A general worker that is building it sees this within a second and stops.
        draft.status = "DISCARDED"
        draft.result_json = {}
        draft.lease_expires_at = None
        draft.finished_at = datetime.now(draft.created_at.tzinfo)
        record_audit(
            db,
            actor_id=user_for_principal(db, principal).id,
            action="part_draft.discarded",
            entity_type="part_draft",
            entity_id=draft.id,
            request_id=request.state.request_id,
        )
        db.commit()
        remove_files(get_storage(settings), draft.id)
    return _response(db, draft)


@router.post("/{draft_id}/check-in", response_model=PartDraftCheckInResponse)
def check_in_draft(
    draft_id: uuid.UUID, request: Request, db: Db, principal: Actor, settings: Config
) -> PartDraftCheckInResponse:
    """Open the finished part as an upload on the check-in page, with its duplicate check.

    The person gives it a number and a project there. Asking again returns the same upload.
    """
    draft = _owned(db, draft_id, principal, lock=True)
    if draft.status == "CHECKED_IN":
        staging = db.get(StagingSession, draft.staging_id) if draft.staging_id else None
        if staging is not None and staging.status != "CANCELLED":
            return PartDraftCheckInResponse(draft_id=draft.id, staging_id=staging.id)
    elif draft.status != "READY":
        raise HTTPException(status_code=409, detail="The part is not ready to check in")
    user = user_for_principal(db, principal)
    storage = get_storage(settings)
    source = draft.result_json["files"]["source"]
    key, metadata_key = file_key(draft, "source"), file_key(draft, "metadata")
    if not storage.exists(key) or storage.sha256(key) != source["sha256"]:
        raise HTTPException(
            status_code=409, detail="The file of the part is damaged; make it again"
        )
    staging = open_staging(
        db,
        StagingCreateRequest(
            client_staging_id=uuid.uuid4(),
            files=[
                StagingFileRequest(
                    logical_path=draft.file_name,
                    filename=draft.file_name,
                    byte_size=source["byte_size"],
                    sha256=source["sha256"],
                )
            ],
        ),
        user,
        principal,
        request.state.request_id,
    )
    staged_file = db.scalar(select(StagingFile).where(StagingFile.staging_id == staging.id))
    storage_key = staged_file.storage_key
    try:
        storage.copy(key, storage_key)
        staged_file.state = "VERIFIED"
        # Its geometry is known, so parts that look the same are found before the check-in.
        record_staging_metadata(
            db,
            settings,
            staging,
            json.loads(storage.read_bytes(metadata_key)),
            principal,
            request.state.request_id,
        )
        draft.status = "CHECKED_IN"
        draft.staging_id = staging.id
        record_audit(
            db,
            actor_id=user.id,
            action="part_draft.checked_in",
            entity_type="part_draft",
            entity_id=draft.id,
            request_id=request.state.request_id,
            details={"staging_id": str(staging.id)},
        )
        response = PartDraftCheckInResponse(draft_id=draft.id, staging_id=staging.id)
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(storage_key)
        raise
    return response
