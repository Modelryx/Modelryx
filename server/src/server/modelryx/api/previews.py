import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import uuid
import zipfile
from collections import OrderedDict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import read_item_bom
from modelryx.api.items import readable_item_revision, revision_worker_capabilities
from modelryx.core.access import (
    can_access_item,
    item_scope_condition,
    require_readable_revision,
)
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.metadata.reading import drawing_sheets, stored_part_metadata
from modelryx.models import (
    Artifact,
    ArtifactFile,
    Part,
    ProcessingJob,
    Revision,
    RevisionContentSnapshot,
)
from modelryx.models.schemas import ProcessingFileStatus, ProcessingJobResponse
from modelryx.services.artifact_content import (
    artifact_files_for_snapshot,
    current_artifact_files,
    has_published_derived_content,
    latest_content_snapshot_id,
)
from modelryx.services.glb_thumbnail import THUMBNAIL_NAME, render_glb_thumbnail, up_axis
from modelryx.services.model_annotations import as_written
from modelryx.services.preview_links import link_preview
from modelryx.services.processing import PMI_FILENAME
from modelryx.services.storage import StorageProvider, get_storage, work_root

router = APIRouter(prefix="/api/v1", tags=["processing"])
logger = logging.getLogger("modelryx.preview")
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]


def _can_control_processing(db: Session, revision: Revision, principal: Principal) -> bool:
    if principal.can("system.administer"):
        return True
    item = db.get(Part, revision.part_id)
    user = user_for_principal(db, principal)
    return item is not None and item.created_by == user.id


def _can_see_processing(db: Session, revision: Revision | None, principal: Principal) -> bool:
    """Jobs name the item and its files. Whoever can open the item may watch them, also while the
    revision is not ready."""
    item = db.get(Part, revision.part_id) if revision is not None else None
    return item is not None and can_access_item(db, item, principal)


def _require_processing_control(db: Session, revision: Revision, principal: Principal) -> None:
    if not _can_see_processing(db, revision, principal):
        raise HTTPException(status_code=404, detail="Processing job not found")
    if not _can_control_processing(db, revision, principal):
        raise HTTPException(
            status_code=403,
            detail="Only the item creator or an administrator can control processing",
        )


def _native_processing_type(
    filename: str, cad_system: str, db: Session | None = None
) -> str | None:
    from modelryx.services.cad_routing import processing_type_for_source
    from modelryx.services.external_workers import AmbiguousWorkerError

    try:
        return processing_type_for_source(filename, cad_system, db)
    except AmbiguousWorkerError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _processing_fix_suggestion(job: ProcessingJob) -> str | None:
    if job.state != "FAILED":
        return None
    errors = (job.diagnostics_json or {}).get("errors") or []
    if errors and isinstance(errors[0], dict):
        suggestion = errors[0].get("fix_suggestion")
        if isinstance(suggestion, str) and suggestion.strip():
            return suggestion
    stage = job.stage.upper()
    if "QUEUED" in stage:
        return (
            "Confirm that the required CAD worker is running and connected, then retry the stage."
        )
    if "INSPECT" in stage:
        return (
            "Open the source in its CAD application, resolve missing references or "
            "repair the document, save it, and retry."
        )
    if "CONVERT" in stage:
        return (
            "Confirm the model contains supported geometry and that the "
            "geometry-conversion worker is available, then retry."
        )
    if "VALIDAT" in stage:
        return (
            "Review the worker diagnostic, correct invalid geometry or metadata in "
            "the source document, and retry."
        )
    if "PUBLISH" in stage:
        return "Verify Modelryx storage is writable and has free space, then retry the stage."
    return (
        "Review the error below, correct the source or worker configuration, and retry the stage."
    )


def _job_response_with_files(
    db: Session, job: ProcessingJob, *, can_control: bool
) -> ProcessingJobResponse:
    from modelryx.services.cad_routing import can_cancel_processing

    status = {
        "PENDING": "QUEUE",
        "RUNNING": "PROCESSING",
        "SUCCEEDED": "FINISH",
        "FAILED": "ERROR",
    }.get(job.state, "PROCESSING")
    if job.state == "SUCCEEDED" and (job.diagnostics_json or {}).get("warnings"):
        status = "WARNING"
    suggestion = _processing_fix_suggestion(job)
    file_diagnostics = (job.diagnostics_json or {}).get("files") or {}
    revision = db.get(Revision, job.revision_id)
    item = db.get(Part, revision.part_id) if revision is not None else None
    files = []
    if job.snapshot_id is not None:
        files = artifact_files_for_snapshot(
            db,
            job.revision_id,
            job.snapshot_id,
            artifact_types={"CAD_MODEL", "CAD_ASSEMBLY", "STEP"},
        )
    return ProcessingJobResponse.model_validate(job).model_copy(
        update={
            "can_control": can_control,
            "can_cancel": can_control and can_cancel_processing(job),
            "fix_suggestion": suggestion,
            "files": [
                ProcessingFileStatus(
                    id=value.id,
                    logical_path=value.reference_name or value.original_filename,
                    filename=value.original_filename,
                    byte_size=value.byte_size,
                    role=value.role,
                    status=file_diagnostics.get(str(value.id), {}).get("status", status),
                    stage=file_diagnostics.get(str(value.id), {}).get("stage"),
                    message=file_diagnostics.get(str(value.id), {}).get(
                        "message", job.error_detail if job.state == "FAILED" else None
                    ),
                    fix_suggestion=file_diagnostics.get(str(value.id), {}).get(
                        "fix_suggestion", suggestion
                    ),
                )
                for value in files
            ],
            "item_number": item.part_number if item is not None else None,
            "item_name": item.name if item is not None else None,
        }
    )


@router.get("/processing-jobs", response_model=list[ProcessingJobResponse])
def list_processing_jobs(
    db: Db,
    principal: Actor,
    state: Annotated[Literal["all", "ongoing", "finished"], Query()] = "ongoing",
    owner_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[ProcessingJobResponse]:
    """List processing work for the global Stages page, scoped to the current owner."""
    user = user_for_principal(db, principal)
    conditions = [item_scope_condition(db, principal, Part)]
    if not principal.can("system.administer"):
        conditions.append(Part.created_by == user.id)
    elif owner_id is not None:
        conditions.append(Part.created_by == owner_id)
    if state == "ongoing":
        conditions.append(ProcessingJob.state.in_(["PENDING", "RUNNING"]))
    elif state == "finished":
        conditions.append(ProcessingJob.state.in_(["SUCCEEDED", "FAILED"]))
    rows = db.execute(
        select(ProcessingJob, Revision)
        .join(Revision, Revision.id == ProcessingJob.revision_id)
        .join(Part, Part.id == Revision.part_id)
        .where(*conditions)
        .order_by(ProcessingJob.available_at.desc(), ProcessingJob.id.desc())
        .limit(limit)
    ).all()
    return [
        _job_response_with_files(
            db,
            job,
            can_control=_can_control_processing(db, revision, principal),
        )
        for job, revision in rows
    ]


@router.get("/processing-jobs/{job_id}", response_model=ProcessingJobResponse)
def read_processing_job(job_id: uuid.UUID, db: Db, principal: Actor) -> ProcessingJobResponse:
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Processing job not found")
    revision = db.get(Revision, job.revision_id)
    if not _can_see_processing(db, revision, principal):
        raise HTTPException(status_code=404, detail="Processing job not found")
    return _job_response_with_files(
        db, job, can_control=_can_control_processing(db, revision, principal)
    )


@router.get(
    "/revisions/{revision_id}/processing-jobs",
    response_model=list[ProcessingJobResponse],
)
def revision_processing_jobs(
    revision_id: uuid.UUID, db: Db, principal: Actor
) -> list[ProcessingJobResponse]:
    revision = db.get(Revision, revision_id)
    if not _can_see_processing(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    can_control = _can_control_processing(db, revision, principal)
    jobs = list(
        db.scalars(
            select(ProcessingJob)
            .where(ProcessingJob.revision_id == revision_id)
            .order_by(ProcessingJob.available_at.desc())
        )
    )
    return [_job_response_with_files(db, job, can_control=can_control) for job in jobs]


@router.post(
    "/revisions/{revision_id}/preview/reprocess",
    response_model=ProcessingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def reprocess_revision_preview(
    revision_id: uuid.UUID,
    request: Request,
    db: Db,
    principal: Actor,
    model_state: Annotated[str | None, Body(embed=True, max_length=128)] = None,
) -> ProcessingJob:
    revision = db.get(Revision, revision_id, with_for_update=True)
    if not _can_see_processing(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    if not principal.can("item.author"):
        raise HTTPException(
            status_code=403, detail="Designer role required to generate metadata and preview"
        )
    if revision.lifecycle_state != "WORKING":
        raise HTTPException(status_code=409, detail="Generate new previews on a working revision")
    readable_item_revision(db, revision.part_id, revision.id, principal)
    worker_configured, _ = revision_worker_capabilities(db, revision)
    if not worker_configured:
        raise HTTPException(status_code=409, detail="No matching CAD worker is configured")
    snapshot_id = latest_content_snapshot_id(db, revision.id)
    if snapshot_id is None:
        raise HTTPException(status_code=409, detail="Revision has no published content snapshot")
    candidates = [
        (file, processing_type)
        for file in current_artifact_files(db, revision.id)
        if (
            processing_type := _native_processing_type(
                file.original_filename, revision.cad_system, db
            )
        )
    ]
    native, processing_type = next(
        (candidate for candidate in candidates if candidate[0].role == "PRIMARY"),
        candidates[0] if candidates else (None, None),
    )
    if native is None or processing_type is None:
        raise HTTPException(
            status_code=409,
            detail="Revision has no supported native CAD source to regenerate",
        )
    if model_state is not None:
        from modelryx.services.external_workers import matching_workers, supports_model_state

        model_state = model_state.strip()
        if not model_state or not model_state.isprintable():
            raise HTTPException(status_code=422, detail="Enter a valid model state name")
        workers = matching_workers(db, native.original_filename, revision.cad_system)
        if not any(supports_model_state(native.original_filename, w) for w in workers):
            raise HTTPException(
                status_code=422,
                detail="The registered worker cannot select a model state for this source",
            )
    active = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.revision_id == revision.id,
            ProcessingJob.snapshot_id == snapshot_id,
            ProcessingJob.type == processing_type,
            ProcessingJob.state.in_(["PENDING", "RUNNING"]),
        )
    )
    if active is not None:
        if (active.diagnostics_json or {}).get("requested_model_state") != model_state:
            raise HTTPException(
                status_code=409, detail="A job for a different model state is already running"
            )
        return active
    job = ProcessingJob(
        revision_id=revision.id,
        snapshot_id=snapshot_id,
        type=processing_type,
        idempotency_key=f"regenerate:{processing_type.lower()}:{snapshot_id}:{uuid.uuid4()}",
        diagnostics_json=(
            {"requested_model_state": model_state} if model_state is not None else None
        ),
    )
    db.add(job)
    user = user_for_principal(db, principal)
    db.flush()
    record_audit(
        db,
        actor_id=user.id,
        action="preview.regeneration_requested",
        entity_type="revision",
        entity_id=revision.id,
        request_id=request.state.request_id,
        details={
            "job_id": str(job.id),
            "processing_type": processing_type,
            "model_state": model_state,
        },
    )
    db.commit()
    db.refresh(job)
    return job


@router.post(
    "/processing-jobs/{job_id}/retry",
    response_model=ProcessingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_processing_job(
    job_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> ProcessingJobResponse:
    previous = db.get(ProcessingJob, job_id)
    if previous is None:
        raise HTTPException(status_code=404, detail="Processing job not found")
    if previous.type == "CAD_SESSION_EXECUTE":
        raise HTTPException(status_code=409, detail="Controlled CAD editing is disabled")
    revision = db.get(Revision, previous.revision_id, with_for_update=True)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    _require_processing_control(db, revision, principal)
    if revision.lifecycle_state != "WORKING":
        raise HTTPException(status_code=409, detail="Retry processing on a working revision")
    if previous.state != "FAILED":
        raise HTTPException(status_code=409, detail="Only failed processing jobs can be retried")
    if previous.snapshot_id != latest_content_snapshot_id(db, revision.id):
        raise HTTPException(
            status_code=409,
            detail=(
                "This job belongs to an earlier content version. Refresh the revision "
                "and generate metadata and preview for the current content instead."
            ),
        )
    active = db.scalar(
        select(ProcessingJob).where(
            ProcessingJob.revision_id == previous.revision_id,
            ProcessingJob.snapshot_id == previous.snapshot_id,
            ProcessingJob.type == previous.type,
            ProcessingJob.state.in_(["PENDING", "RUNNING"]),
        )
    )
    model_state = (previous.diagnostics_json or {}).get("requested_model_state")
    if active is not None:
        if (active.diagnostics_json or {}).get("requested_model_state") != model_state:
            raise HTTPException(
                status_code=409, detail="A job for a different model state is already running"
            )
        return _job_response_with_files(db, active, can_control=True)
    job = ProcessingJob(
        revision_id=previous.revision_id,
        snapshot_id=previous.snapshot_id,
        type=previous.type,
        idempotency_key=f"retry:{previous.type.lower()}:{previous.id}:{uuid.uuid4()}",
        diagnostics_json=(
            {"requested_model_state": model_state} if model_state is not None else None
        ),
    )
    if revision.state not in {"READY", "READY_WITH_WARNINGS"}:
        revision.state = (
            "READY_WITH_WARNINGS"
            if has_published_derived_content(db, revision.id)
            else "PROCESSING"
        )
    db.add(job)
    actor = user_for_principal(db, principal)
    db.flush()
    record_audit(
        db,
        actor_id=actor.id,
        action="processing.retry_requested",
        entity_type="revision",
        entity_id=revision.id,
        request_id=request.state.request_id,
        details={"job_id": str(job.id), "previous_job_id": str(previous.id)},
    )
    db.commit()
    db.refresh(job)
    return _job_response_with_files(db, job, can_control=True)


@router.post(
    "/processing-jobs/{job_id}/cancel",
    response_model=ProcessingJobResponse,
)
def cancel_processing_job(
    job_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> ProcessingJobResponse:
    job = db.scalar(select(ProcessingJob).where(ProcessingJob.id == job_id).with_for_update())
    if job is None:
        raise HTTPException(status_code=404, detail="Processing job not found")
    revision = db.get(Revision, job.revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    _require_processing_control(db, revision, principal)
    if job.state == "RUNNING":
        from modelryx.services.cad_routing import CANCELLABLE_JOB_TYPES

        if job.type not in CANCELLABLE_JOB_TYPES:
            raise HTTPException(
                status_code=409,
                detail="This processing job does not support safe in-flight cancellation",
            )
        if job.stage in {"PUBLISHING", "COMPLETED"}:
            raise HTTPException(
                status_code=409,
                detail="Processing can no longer be cancelled because publication has begun",
            )
        diagnostics = dict(job.diagnostics_json or {})
        if (diagnostics.get("cancellation") or {}).get("requested") is not True:
            actor = user_for_principal(db, principal)
            diagnostics["cancellation"] = {
                "requested": True,
                "requested_at": datetime.now(UTC).isoformat(),
                "requested_by": str(actor.id),
            }
            job.diagnostics_json = diagnostics
            job.stage = "CANCELLING"
            record_audit(
                db,
                actor_id=actor.id,
                action="processing.cancellation_requested",
                entity_type="revision",
                entity_id=revision.id,
                request_id=request.state.request_id,
                details={"job_id": str(job.id), "processing_type": job.type},
            )
            db.commit()
            db.refresh(job)
        return _job_response_with_files(db, job, can_control=True)
    if job.state != "PENDING":
        raise HTTPException(
            status_code=409,
            detail="Only pending or safely cancellable jobs can be cancelled",
        )
    job.state = "FAILED"
    job.stage = "CANCELLED"
    job.error_detail = "Cancelled by the item creator or an administrator"
    job.finished_at = datetime.now(UTC)
    if job.type == "CAD_SESSION_EXECUTE":
        from modelryx.cad.execution import fail_cad_execution

        fail_cad_execution(db, job, cancelled=True)
    else:
        revision.state = "READY_WITH_WARNINGS"
    actor = user_for_principal(db, principal)
    record_audit(
        db,
        actor_id=actor.id,
        action="processing.cancelled",
        entity_type="revision",
        entity_id=revision.id,
        request_id=request.state.request_id,
        details={"job_id": str(job.id), "processing_type": job.type},
    )
    db.commit()
    db.refresh(job)
    return _job_response_with_files(db, job, can_control=True)


@router.get("/revisions/{revision_id}/preview", response_class=FileResponse)
def revision_preview(
    revision_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: Db,
    principal: Actor,
    settings: Config,
) -> Response:
    require_readable_revision(db, revision_id, principal)
    revision = db.get(Revision, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    artifacts = current_artifact_files(
        db,
        revision.id,
        artifact_types={"GLB", "METADATA"},
    )
    glb = next((item for item in artifacts if item.original_filename == "model.glb"), None)
    metadata = next(
        (item for item in artifacts if item.original_filename == "model-preview.json"), None
    )
    if glb is None or metadata is None:
        job = db.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.revision_id == revision_id,
                ProcessingJob.snapshot_id == latest_content_snapshot_id(db, revision.id),
            )
            .order_by(ProcessingJob.started_at.desc().nullslast())
        )
        detail = "Preview processing has not completed"
        if job is not None and job.state == "FAILED":
            detail = "Preview generation failed"
        raise HTTPException(status_code=409, detail=detail)

    storage = get_storage(settings)
    if not storage.exists(glb.storage_key) or not storage.exists(metadata.storage_key):
        raise HTTPException(status_code=409, detail="Preview artifacts are unavailable")

    preview_directory = work_root(settings) / "previews"
    preview_directory.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(suffix=".pfg", dir=preview_directory)
    os.close(handle)
    Path(temporary_name).unlink(missing_ok=True)
    manifest = {
        "format": "Modelryx Graphics",
        "version": 1,
        "units": "m",
        "model": "model.glb",
        "modelPreview": "model-preview.json",
        "source": {"system": revision.cad_system, "revisionId": str(revision.id)},
    }
    with zipfile.ZipFile(temporary_name, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("manifest.json", json.dumps(manifest, indent=2))
        with storage.local_file(glb.storage_key) as glb_path:
            package.write(glb_path, "model.glb")
        with storage.local_file(metadata.storage_key) as metadata_path:
            package.write(metadata_path, "model-preview.json")
    background_tasks.add_task(Path(temporary_name).unlink, missing_ok=True)
    return FileResponse(
        temporary_name,
        media_type="application/vnd.modelryx.graphics+zip",
        filename=f"revision-{revision.revision_code}.pfg",
    )


def preview_files(
    db: Session, revision_id: uuid.UUID, snapshot_id: uuid.UUID | None = None
) -> list[ArtifactFile]:
    revision = db.get(Revision, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    if snapshot_id is None:
        return current_artifact_files(db, revision_id)
    snapshot = db.get(RevisionContentSnapshot, snapshot_id)
    if snapshot is None or snapshot.revision_id != revision_id:
        raise HTTPException(status_code=404, detail="Revision version not found")
    return artifact_files_for_snapshot(db, revision_id, snapshot_id)


def preview_artifact(
    db: Session,
    revision_id: uuid.UUID,
    kind: str,
    snapshot_id: uuid.UUID | None = None,
) -> ArtifactFile:
    revision = db.get(Revision, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    expected_name = {
        "GLB": "model.glb",
        "PDF": "drawing.pdf",
    }.get(kind, "model-preview.json")
    artifact = next(
        (
            item
            for item in preview_files(db, revision.id, snapshot_id)
            if item.kind == kind and item.original_filename == expected_name
        ),
        None,
    )
    if artifact is None:
        raise HTTPException(status_code=409, detail=f"{kind} preview artifact is unavailable")
    return artifact


@router.get("/revisions/{revision_id}/preview/model", response_class=FileResponse)
def revision_preview_model(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    require_readable_revision(db, revision_id, principal)
    artifact = preview_artifact(db, revision_id, "GLB", snapshot_id)
    return get_storage(settings).file_response(
        artifact.storage_key, media_type="model/gltf-binary", filename="model.glb"
    )


def _output_file(files: list[ArtifactFile], kind: str, filename: str) -> ArtifactFile | None:
    return next(
        (item for item in files if item.kind == kind and item.original_filename == filename), None
    )


@router.get("/revisions/{revision_id}/preview/pmi")
def revision_preview_annotations(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> dict:
    """Dimensions, tolerances and notes that a CAD system placed on the 3D model, and its views."""
    require_readable_revision(db, revision_id, principal)
    files = preview_files(db, revision_id, snapshot_id)
    # A version that was made by editing a dimension in Modelryx has it under the other kind.
    metadata = _output_file(files, "METADATA", "part-metadata.json") or _output_file(
        files, "OTHER", "part-metadata.json"
    )
    annotations, views = [], []
    if metadata is not None:
        try:
            data = get_storage(settings).read_bytes(metadata.storage_key)
            # Most models have none, and the metadata of an assembly can be large.
            if b'"pmi"' in data:
                document = stored_part_metadata(json.loads(data))
                annotations = [as_written(row) for row in document.get("pmi") or []]
                views = document.get("pmi_views") or []
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise HTTPException(
                status_code=409, detail="The dimensions and tolerances are unavailable"
            ) from error
    return {
        "annotations": annotations,
        "views": views if annotations else [],
        "pictures": bool(annotations) and _output_file(files, "OTHER", PMI_FILENAME) is not None,
    }


@router.get("/revisions/{revision_id}/preview/pmi/model", response_class=FileResponse)
def revision_preview_annotation_pictures(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    require_readable_revision(db, revision_id, principal)
    pictures = _output_file(preview_files(db, revision_id, snapshot_id), "OTHER", PMI_FILENAME)
    if pictures is None:
        raise HTTPException(
            status_code=404, detail="This model has no pictures of dimensions or tolerances"
        )
    return get_storage(settings).file_response(
        pictures.storage_key, media_type="model/gltf-binary", filename=PMI_FILENAME
    )


_DISPLAY_THUMBNAILS: OrderedDict[tuple[str, str, str], bytes] = OrderedDict()
_DISPLAY_THUMBNAIL_LIMIT = 64
_DISPLAY_THUMBNAIL_LOCK = threading.Lock()
# Drawing takes a second of computing time and some memory, so one after the other.
_DISPLAY_THUMBNAIL_DRAWING = threading.Lock()


def _known_thumbnail(cache_key: tuple[str, str, str]) -> bytes | None:
    with _DISPLAY_THUMBNAIL_LOCK:
        if cache_key in _DISPLAY_THUMBNAILS:
            _DISPLAY_THUMBNAILS.move_to_end(cache_key)
        return _DISPLAY_THUMBNAILS.get(cache_key)


def _display_thumbnail(
    storage: StorageProvider,
    model_key: str,
    model_sha: str,
    metadata_key: str,
    metadata_sha: str,
    up: str,
) -> bytes:
    # The content hashes keep this cache tied to immutable managed representations.
    cache_key = (model_sha, metadata_sha, up)
    if known := _known_thumbnail(cache_key):
        return known
    with (
        _DISPLAY_THUMBNAIL_DRAWING,
        tempfile.TemporaryDirectory(prefix="modelryx-display-thumbnail-") as directory,
        storage.local_file(model_key) as model_path,
        storage.local_file(metadata_key) as metadata_path,
    ):
        # Another request may have drawn it in the meantime.
        if known := _known_thumbnail(cache_key):
            return known
        output = Path(directory) / THUMBNAIL_NAME
        render_glb_thumbnail(model_path, output, preview_path=metadata_path, up=up)
        image = output.read_bytes()
    with _DISPLAY_THUMBNAIL_LOCK:
        _DISPLAY_THUMBNAILS[cache_key] = image
        while len(_DISPLAY_THUMBNAILS) > _DISPLAY_THUMBNAIL_LIMIT:
            _DISPLAY_THUMBNAILS.popitem(last=False)
    return image


@router.get("/revisions/{revision_id}/preview/thumbnail", response_class=Response)
def revision_preview_thumbnail(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    revision = require_readable_revision(db, revision_id, principal)
    files = preview_files(db, revision_id, snapshot_id)
    thumbnail = next(
        (
            item
            for item in files
            if item.kind == "IMAGE" and item.original_filename == THUMBNAIL_NAME
        ),
        None,
    )
    model = next(
        (item for item in files if item.kind == "GLB" and item.original_filename == "model.glb"),
        None,
    )
    metadata = next(
        (
            item
            for item in files
            if item.kind == "METADATA" and item.original_filename == "model-preview.json"
        ),
        None,
    )
    storage = get_storage(settings)
    if model is not None and metadata is not None:
        try:
            # Keep oversized models on the already-generated artifact path.
            if storage.size(model.storage_key) <= 64 * 1024 * 1024:
                image = _display_thumbnail(
                    storage,
                    model.storage_key,
                    model.sha256,
                    metadata.storage_key,
                    metadata.sha256,
                    up_axis(revision.cad_system),
                )
                return Response(
                    content=image,
                    media_type="image/png",
                    headers={"Content-Disposition": f'inline; filename="{THUMBNAIL_NAME}"'},
                )
        except Exception as error:  # A thumbnail failure must not hide a stored preview.
            logger.warning("display_thumbnail_failed revision=%s error=%s", revision_id, error)
    if thumbnail is None:
        raise HTTPException(status_code=404, detail="Revision thumbnail is unavailable")
    return storage.file_response(
        thumbnail.storage_key,
        media_type="image/png",
        filename=thumbnail.original_filename,
        content_disposition_type="inline",
    )


@router.get("/revisions/{revision_id}/preview/metadata", response_class=Response)
def revision_preview_metadata(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    require_readable_revision(db, revision_id, principal)
    revision = db.get(Revision, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    artifact = preview_artifact(db, revision_id, "METADATA", snapshot_id)
    return Response(
        get_storage(settings).read_bytes(artifact.storage_key),
        media_type="application/json",
        headers={"Content-Disposition": 'inline; filename="model-preview.json"'},
    )


def preview_items(
    db: Session,
    revision_id: uuid.UUID,
    settings: Settings,
    snapshot_id: uuid.UUID | None = None,
) -> Any:
    """The structure of a 3D preview, as its worker wrote it: normally a list of items."""
    metadata = preview_artifact(db, revision_id, "METADATA", snapshot_id)
    try:
        document = json.loads(get_storage(settings).read_bytes(metadata.storage_key))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HTTPException(
            status_code=409, detail="Preview navigation data is unavailable"
        ) from error
    return document.get("items") if isinstance(document, dict) else None


@router.get("/items/{item_id}/revisions/{revision_id}/preview/occurrence-map")
def preview_occurrence_map(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> dict:
    """Map managed BOM occurrences to preview IDs, by their CAD ID or a unique name."""
    # Root occurrences belong to the selected snapshot. Child content snapshots
    # are not recorded in this BOM, so nested matches would imply false provenance.
    bom = read_item_bom(item_id, revision_id, db, principal, 1, snapshot_id)
    items = preview_items(db, revision_id, settings, snapshot_id)
    return asdict(link_preview(bom.occurrences, items))


@router.get("/revisions/{revision_id}/preview/drawing", response_class=FileResponse)
def revision_preview_drawing(
    revision_id: uuid.UUID, db: Db, principal: Actor, settings: Config
) -> Response:
    require_readable_revision(db, revision_id, principal)
    artifact = preview_artifact(db, revision_id, "PDF")
    return get_storage(settings).file_response(
        artifact.storage_key, media_type="application/pdf", filename="drawing.pdf"
    )


def _drawing_representation_metadata(
    db: Session,
    revision_id: uuid.UUID,
    settings: Settings,
    snapshot_id: uuid.UUID | None = None,
) -> tuple[dict[str, dict], list[dict]]:
    files = preview_files(db, revision_id, snapshot_id)
    result: dict[str, dict] = {}
    failures: list[dict] = []
    normalized_file = next(
        (item for item in files if item.original_filename == "part-metadata.json"),
        None,
    )
    if normalized_file is not None:
        try:
            normalized = stored_part_metadata(
                json.loads(get_storage(settings).read_bytes(normalized_file.storage_key))
            )
            if sheets := drawing_sheets(normalized):
                identity = normalized["identity"]
                result["drawing.pdf"] = {
                    "display_name": str(identity.get("display_name") or "Drawing"),
                    "source_path": str(identity["name"]),
                    "sheet_count": len(sheets),
                    "sheets": sheets,
                    "warnings": [],
                }
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
    manifest_file = next(
        (item for item in files if item.original_filename == "drawing-previews.json"),
        None,
    )
    if manifest_file is None:
        return result, failures
    try:
        manifest = json.loads(get_storage(settings).read_bytes(manifest_file.storage_key))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return result, failures
    drawings = manifest.get("drawings", [])
    if not isinstance(drawings, list):
        return result, failures
    for index, drawing in enumerate(drawings[:100], start=1):
        if not isinstance(drawing, dict):
            continue
        source = str(drawing.get("source") or drawing.get("file") or "drawing")
        source_name = Path(source).stem
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", source_name).strip("-._")[:80]
        published_name = f"drawing-{index:04d}-{safe_name or 'drawing'}.pdf"
        sheets = drawing.get("sheets", [])
        result[published_name] = {
            "display_name": str(drawing.get("displayName") or source_name),
            "source_path": source,
            "sheet_count": len(sheets) if isinstance(sheets, list) else 0,
            "sheets": sheets if isinstance(sheets, list) else [],
            "warnings": drawing.get("warnings", []),
        }
    source_files = [
        item
        for item in files
        if item.artifact_id
        and (source := db.get(Artifact, item.artifact_id))
        and source.artifact_type == "DRAWING"
    ]
    source_by_path = {
        (item.reference_name or item.original_filename).replace("\\", "/").casefold(): item
        for item in source_files
    }
    raw_failures = manifest.get("failures", [])
    if isinstance(raw_failures, list):
        for failure in raw_failures[:100]:
            if not isinstance(failure, dict):
                continue
            source = str(failure.get("source") or "related drawing").replace("\\", "/")
            source_file = source_by_path.get(source.casefold())
            stable_id = (
                str(source_file.artifact_id)
                if source_file is not None and source_file.artifact_id is not None
                else "failed-" + hashlib.sha256(source.encode()).hexdigest()[:24]
            )
            failures.append(
                {
                    "id": stable_id,
                    "kind": "2D",
                    "filename": Path(source).name,
                    "display_name": str(failure.get("displayName") or Path(source).stem),
                    "source_path": source,
                    "source_artifact_id": (
                        str(source_file.artifact_id)
                        if source_file is not None and source_file.artifact_id is not None
                        else None
                    ),
                    "media_type": "application/pdf",
                    "preview_url": None,
                    "retry_url": None,
                    "state": "FAILED",
                    "error": str(failure.get("error") or "Drawing representation export failed"),
                    "sheet_count": None,
                    "sheets": [],
                }
            )
    return result, failures


@router.get("/revisions/{revision_id}/preview/representations")
def revision_preview_representations(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> list[dict]:
    require_readable_revision(db, revision_id, principal)
    revision = db.get(Revision, revision_id)
    if revision is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    files = preview_files(db, revision.id, snapshot_id)
    drawing_metadata, failed_drawings = _drawing_representation_metadata(
        db, revision.id, settings, snapshot_id
    )
    query = f"?snapshot_id={snapshot_id}" if snapshot_id is not None else ""
    result: list[dict] = []
    for item in files:
        container = db.get(Artifact, item.artifact_id) if item.artifact_id else None
        source_artifact_id = (
            str(container.derived_from_artifact_id)
            if container is not None and container.derived_from_artifact_id is not None
            else None
        )
        if item.kind == "GLB":
            result.append(
                {
                    "id": str(item.id),
                    "kind": "3D",
                    "filename": item.original_filename,
                    "media_type": item.mime_type,
                    "preview_url": f"/revisions/{revision.id}/preview/model{query}",
                    "source_artifact_id": source_artifact_id,
                    "state": "READY",
                }
            )
        elif item.kind == "PDF":
            metadata = drawing_metadata.get(item.original_filename, {})
            result.append(
                {
                    "id": str(item.id),
                    "kind": "2D",
                    "filename": item.original_filename,
                    "media_type": item.mime_type,
                    "preview_url": f"/revisions/{revision.id}/preview/drawings/{item.id}{query}",
                    "source_artifact_id": source_artifact_id,
                    "state": "READY",
                    **metadata,
                }
            )
        elif item.kind == "IMAGE" and item.mime_type == "image/png":
            if item.original_filename == THUMBNAIL_NAME:
                continue
            result.append(
                {
                    "id": str(item.id),
                    "kind": "2D",
                    "filename": item.original_filename,
                    "media_type": item.mime_type,
                    "preview_url": f"/revisions/{revision.id}/preview/images/{item.id}{query}",
                    "source_artifact_id": source_artifact_id,
                    "state": "READY",
                    "display_name": Path(item.original_filename).stem,
                }
            )
    ready_source_ids = {
        item.get("source_artifact_id")
        for item in result
        if item.get("state") == "READY" and item.get("source_artifact_id")
    }
    result.extend(
        item for item in failed_drawings if item.get("source_artifact_id") not in ready_source_ids
    )
    return result


@router.get(
    "/revisions/{revision_id}/preview/drawings/{artifact_file_id}",
    response_class=FileResponse,
)
def revision_preview_drawing_file(
    revision_id: uuid.UUID,
    artifact_file_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    require_readable_revision(db, revision_id, principal)
    artifact = next(
        (
            item
            for item in preview_files(db, revision_id, snapshot_id)
            if item.id == artifact_file_id and item.kind == "PDF"
        ),
        None,
    )
    if artifact is None:
        raise HTTPException(status_code=404, detail="Drawing representation not found")
    return get_storage(settings).file_response(
        artifact.storage_key, media_type="application/pdf", filename=artifact.original_filename
    )


@router.get(
    "/revisions/{revision_id}/preview/images/{artifact_file_id}",
    response_class=FileResponse,
)
def revision_preview_image_file(
    revision_id: uuid.UUID,
    artifact_file_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    require_readable_revision(db, revision_id, principal)
    artifact = next(
        (
            item
            for item in preview_files(db, revision_id, snapshot_id)
            if item.id == artifact_file_id and item.kind == "IMAGE"
        ),
        None,
    )
    if artifact is None:
        raise HTTPException(status_code=404, detail="Image representation not found")
    return get_storage(settings).file_response(
        artifact.storage_key, media_type=artifact.mime_type, filename=artifact.original_filename
    )
