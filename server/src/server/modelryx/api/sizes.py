"""The sizes of a part with a configuration table, and Items made from them."""

import tempfile
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.items import readable_item_revision
from modelryx.api.parts import require_engineer
from modelryx.api.staging import StagingCreateRequest, StagingFileRequest, open_staging
from modelryx.cad.part_drafts import file_stem
from modelryx.core.access import can_access_item, item_projects, member_project_ids
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.models import Item, Revision, StagingFile, StagingSession
from modelryx.services.item_numbers import allocate_item_number
from modelryx.services.size_family import (
    MAX_NAME,
    UPLOAD_KEY,
    family_item,
    items_of_sizes,
    package_file,
    read_entry,
    size_family,
)
from modelryx.services.staging_workflow import (
    process_staging_workflow,
    set_workflow,
    workflow_data,
)
from modelryx.services.storage import content_disposition, get_storage

router = APIRouter(prefix="/api/v1/items/{item_id}/revisions/{revision_id}/sizes", tags=["sizes"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]
# An Item is made within seconds. An older attempt belongs to a process that stopped.
ATTEMPT = timedelta(minutes=5)
MEDIA = {"step": "model/step", "source": "application/octet-stream"}


class SizeItem(BaseModel):
    id: uuid.UUID
    item_number: str
    name: str
    revision_id: uuid.UUID | None


class Size(BaseModel):
    name: str
    active: bool
    error: str | None
    parameters: dict[str, str]
    overall_mm: list[float | None] | None
    volume_mm3: float | None
    mass_kg: float | None
    material: str | None
    files: list[Literal["step", "source"]]
    # True without ``item`` when the Item of this size is in a project of other people.
    has_item: bool
    item: SizeItem | None


class SizesResponse(BaseModel):
    total: int
    parameters: list[str]
    not_saved: str | None
    can_create: bool
    sizes: list[Size]


class SizeItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: str = Field(min_length=1, max_length=MAX_NAME)


def _family(revision: Revision) -> dict:
    family = size_family(revision)
    if family is None:
        raise HTTPException(status_code=404, detail="This revision has no list of sizes")
    return family


def _size(revision: Revision, name: str) -> dict:
    found = next((size for size in _family(revision)["sizes"] if size["name"] == name), None)
    if found is None:
        raise HTTPException(status_code=404, detail=f"This revision has no size {name}")
    return found


@router.get("", response_model=SizesResponse)
def list_sizes(
    item_id: uuid.UUID, revision_id: uuid.UUID, db: Db, principal: Actor
) -> SizesResponse:
    revision = readable_item_revision(db, item_id, revision_id, principal)
    family = _family(revision)
    linked = items_of_sizes(db, family_item(db, db.get(Item, item_id)))
    sizes = []
    for size in family["sizes"]:
        item = linked.get(size["name"])
        sizes.append(
            Size(
                **{key: value for key, value in size.items() if key != "files"},
                files=sorted(size["files"], reverse=True),
                active=size["name"] == family["active"],
                has_item=item is not None,
                item=SizeItem(
                    id=item.id,
                    item_number=item.part_number,
                    name=item.name,
                    revision_id=item.current_revision_id,
                )
                if item is not None and can_access_item(db, item, principal)
                else None,
            )
        )
    return SizesResponse(
        total=family["total"],
        parameters=family["parameters"],
        not_saved=family["not_saved"],
        can_create=principal.can("item.author"),
        sizes=sizes,
    )


@router.get("/files/{role}")
def download_size(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    role: Literal["step", "source"],
    size: str,
    db: Db,
    principal: Actor,
    settings: Config,
) -> StreamingResponse:
    revision = readable_item_revision(db, item_id, revision_id, principal)
    record = _size(revision, size)["files"].get(role)
    package = package_file(db, revision.id)
    storage = get_storage(settings)
    if record is None or package is None or not storage.exists(package.storage_key):
        raise HTTPException(status_code=404, detail="This size has no such file")
    item = db.get(Item, item_id)
    suffix = PurePosixPath(record["path"]).suffix
    storage_key = package.storage_key

    def content() -> Iterator[bytes]:
        with storage.local_file(storage_key) as path:
            yield from read_entry(path, record["path"])

    return StreamingResponse(
        content(),
        media_type=MEDIA[role],
        headers={
            "Content-Disposition": content_disposition(
                f"{file_stem(f'{item.part_number} {size}')}{suffix}", "attachment"
            ),
            "Content-Length": str(record["byte_size"]),
            "Cache-Control": "private, no-store",
        },
    )


def _project_for(db: Session, item: Item, principal: Principal, user_id: uuid.UUID):
    """The new Item is as restricted as the one it comes from."""
    projects = item_projects(db, item.id)
    if not projects:
        return None
    if principal.can("system.administer"):
        return projects[0].id
    members = member_project_ids(db, user_id)
    return next(project.id for project in projects if project.id in members)


def _attempt_running(db: Session, root_id: uuid.UUID, size: str) -> bool:
    return (
        db.scalar(
            select(StagingSession.id)
            .where(
                StagingSession.result_json[UPLOAD_KEY]["item_id"].astext == str(root_id),
                StagingSession.result_json[UPLOAD_KEY]["size"].astext == size,
                StagingSession.status.notin_(["CANCELLED", "COMPLETED"]),
                StagingSession.updated_at > datetime.now(UTC) - ATTEMPT,
            )
            .limit(1)
        )
        is not None
    )


@router.post("/items", response_model=SizeItem, status_code=status.HTTP_201_CREATED)
def create_size_item(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    payload: SizeItemRequest,
    request: Request,
    db: Db,
    principal: Actor,
    settings: Config,
) -> SizeItem:
    """Make an Item of one size, with its own native file, number and revision A.

    It goes through the normal check-in, so the same rules and checks apply. The files and the
    preview of the new Item come from the CAD worker afterwards, like those of any other Item.
    """
    require_engineer(principal)
    revision = readable_item_revision(db, item_id, revision_id, principal)
    size = _size(revision, payload.size)
    record = size["files"].get("source")
    package = package_file(db, revision.id)
    if record is None or package is None:
        reason = size["error"] or _family(revision)["not_saved"] or "It has no CAD file."
        raise HTTPException(
            status_code=409, detail=f"No Item can be made of size {payload.size}: {reason}"
        )
    item = db.get(Item, item_id)
    root = family_item(db, item)
    # Two people asking for the same size at the same time get one Item.
    db.scalar(select(Item.id).where(Item.id == root.id).with_for_update())
    existing = items_of_sizes(db, root).get(payload.size)
    if existing is not None:
        number = existing.part_number if can_access_item(db, existing, principal) else "an Item"
        raise HTTPException(status_code=409, detail=f"Size {payload.size} is already {number}")
    if _attempt_running(db, root.id, payload.size):
        raise HTTPException(
            status_code=409, detail=f"An Item of size {payload.size} is being made already"
        )
    user = user_for_principal(db, principal)
    suffix = PurePosixPath(record["path"]).suffix
    source_name = f"{file_stem(f'{root.name} {payload.size}')}{suffix}"
    try:
        number, _template = allocate_item_number(db, "PART")
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    staging = open_staging(
        db,
        StagingCreateRequest(
            client_staging_id=uuid.uuid4(),
            files=[
                StagingFileRequest(
                    logical_path=source_name,
                    filename=source_name,
                    byte_size=record["byte_size"],
                    sha256=record["sha256"],
                )
            ],
        ),
        user,
        principal,
        request.state.request_id,
    )
    staged_file = db.scalar(select(StagingFile).where(StagingFile.staging_id == staging.id))
    name = f"{root.name} {payload.size}"[:255].strip()
    staging.proposal_json = {
        "operation": "CREATE_ITEM",
        "destination": None,
        "project_id": _json_id(_project_for(db, item, principal, user.id)),
        "item": {
            "item_number": number,
            "name": name,
            "item_type": "PART",
            "description": f"Size {payload.size} of {root.part_number}",
            "category": item.category,
        },
        "revision": {
            "revision_code": "A",
            "description": None,
            "cad_system": revision.cad_system,
            "native_format": revision.native_format,
        },
        "artifacts": [
            {
                "client_artifact_id": str(uuid.uuid4()),
                "artifact_type": "CAD_MODEL",
                "name": source_name,
                "classification": "AUTHORITATIVE",
                "relation_type": "SPECIFICATION",
                "is_primary": True,
                "files": [
                    {
                        "staged_file_id": str(staged_file.id),
                        "reference_name": "MODEL",
                        "role": "PRIMARY",
                    }
                ],
            }
        ],
        "identity_decisions": [],
        "bom": [],
    }
    staging.result_json = {UPLOAD_KEY: {"item_id": str(root.id), "size": payload.size}}
    set_workflow(
        staging,
        state="RUNNING",
        stage="VALIDATION",
        progress_percent=70,
        commit_id=uuid.uuid4(),
        attempts=1,
    )
    storage = get_storage(settings)
    staging_id, storage_key = staging.id, staged_file.storage_key
    try:
        with (
            storage.local_file(package.storage_key) as path,
            tempfile.TemporaryDirectory(prefix="modelryx-size-") as directory,
        ):
            native = Path(directory) / "native"
            with native.open("wb") as target:
                for chunk in read_entry(path, record["path"]):
                    target.write(chunk)
            storage.put_file(storage_key, native, move=True)
        if storage.sha256(storage_key) != record["sha256"]:
            raise HTTPException(
                status_code=409, detail="The file of this size is damaged; generate it again"
            )
        staged_file.state = "VERIFIED"
        db.commit()
    except Exception:
        db.rollback()
        storage.delete(storage_key)
        raise
    try:
        process_staging_workflow(db, staging_id, settings)
        detail = None
    except HTTPException as exc:
        db.rollback()
        detail = str(exc.detail)
    except Exception:
        db.rollback()
        _cancel(db, staging_id)
        raise
    staging = db.get(StagingSession, staging_id, populate_existing=True)
    if staging.status != "COMPLETED":
        detail = detail or workflow_data(staging).get("error_detail")
        _cancel(db, staging_id)
        raise HTTPException(
            status_code=409, detail=f"No Item was made of size {payload.size}. {detail}"
        )
    created = db.get(Item, uuid.UUID(staging.result_json["item_id"]))
    record_audit(
        db,
        actor_id=user.id,
        action="item.created_from_size",
        entity_type="item",
        entity_id=created.id,
        request_id=request.state.request_id,
        details={"size": payload.size, "source_item_id": str(root.id)},
    )
    db.commit()
    return SizeItem(
        id=created.id,
        item_number=created.part_number,
        name=created.name,
        revision_id=created.current_revision_id,
    )


def _json_id(value: uuid.UUID | None) -> str | None:
    return str(value) if value is not None else None


def _cancel(db: Session, staging_id: uuid.UUID) -> None:
    """An attempt that failed must not wait among the person's uploads, or be tried again.

    The person sees the reason at once, so there is no notification about it either.
    """
    staging = db.get(StagingSession, staging_id, with_for_update=True, populate_existing=True)
    if staging is not None and staging.status != "COMPLETED":
        staging.status = "CANCELLED"
        current = workflow_data(staging)
        set_workflow(
            staging,
            state="FAILED",
            stage=current["stage"],
            progress_percent=current["progress_percent"],
            commit_id=uuid.UUID(current["commit_id"]),
            error_detail=current.get("error_detail"),
        )
        db.commit()
