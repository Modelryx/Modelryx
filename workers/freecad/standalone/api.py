"""Authenticated HTTP entry point for standalone FreeCAD conversion."""

import hmac
import os
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from modelryx_worker_sdk import CONTRACT_VERSION
from preprocessor_api import accepted_worker_keys, analyze
from pydantic import ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .conversion import (
    ALL_OUTPUTS,
    DOCUMENT_KINDS,
    MAX_SOURCE_BYTES,
    OUTPUTS,
    PACKAGE_TYPES,
    ConversionRequest,
    RejectedRequest,
)
from .jobs import JobConflict, JobStore, QueueFull

MAX_REQUEST_BYTES = 64 * 1024
MAX_BODY_BYTES = MAX_SOURCE_BYTES + MAX_REQUEST_BYTES + 64 * 1024


def create_app(*, adapter=None, root: Path | None = None, worker_key: str | None = None):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        keys = [worker_key] if worker_key else accepted_worker_keys()
        if not keys:
            raise RuntimeError(
                "MODELRYX_WORKER_API_KEYS or MODELRYX_INTERNAL_WORKER_KEY is required"
            )
        native = adapter
        if native is None:
            from modelryx_freecad_adapter import FreeCADWorkerAdapter

            native = FreeCADWorkerAdapter()
        store = JobStore(
            root
            if root is not None
            else Path(os.environ.get("MODELRYX_FREECAD_JOB_ROOT", "/data/jobs")),
            native,
        )
        app.state.worker_keys = [key.encode() for key in keys]
        app.state.store = store
        app.state.upload_lock = Lock()
        store.start()
        try:
            yield
        finally:
            await run_in_threadpool(store.close)

    app = FastAPI(title="Modelryx FreeCAD Worker", lifespan=lifespan)
    app.add_api_route("/analyze", analyze, methods=["POST"])

    def authenticate(request: Request):
        supplied = request.headers.get("X-Modelryx-Worker-Key", "").encode()
        matched = False
        for key in request.app.state.worker_keys:
            matched |= hmac.compare_digest(supplied, key)
        if not supplied or not matched:
            raise HTTPException(401, "Invalid worker key")

    def store(request: Request) -> JobStore:
        return request.app.state.store

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def readiness(request: Request):
        jobs = store(request)
        if (
            not jobs.thread.is_alive()
            or jobs.adapter.compatibility()[0] != "COMPATIBLE"
            or not os.access(jobs.root, os.W_OK)
        ):
            raise HTTPException(503, "FreeCAD conversion is unavailable")
        return {"status": "ready"}

    @app.get("/api/v1/capabilities", dependencies=[Depends(authenticate)])
    def capabilities(request: Request):
        adapter = store(request).adapter
        cad_version = getattr(adapter, "application_version", lambda: None)()
        return {
            "contractVersion": CONTRACT_VERSION,
            "cadSystem": "freecad",
            "workerName": "FreeCAD",
            "workerVersion": adapter.worker_version,
            # Runtime information: Modelryx shows it and leaves it out of the registration.
            "cadVersion": f"FreeCAD {cad_version}" if cad_version else None,
            "documentKinds": list(DOCUMENT_KINDS),
            "sourceExtensions": [".fcstd"],
            # FreeCAD runs one job at a time. Further jobs wait in Modelryx.
            "maxConcurrentJobs": 1,
            **output_capabilities(),
            "dependencyAnalysis": True,
            # Modelryx can ask for a configuration of the file (its name for it: model state).
            "modelStateSelection": True,
            "modelStateSourceExtensions": [".fcstd"],
            **editing_capabilities(store(request).adapter),
        }

    @app.post("/api/v1/jobs", status_code=202, dependencies=[Depends(authenticate)])
    async def submit(request: Request):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data;"):
            raise HTTPException(400, "Expected a multipart request")
        lock = request.app.state.upload_lock
        if not lock.acquire(blocking=False):
            raise HTTPException(
                429, "FreeCAD is accepting another upload", headers={"Retry-After": "1"}
            )
        try:
            try:
                parser = MultiPartParser(
                    request.headers,
                    bounded_body(request),
                    max_files=2,
                    max_fields=0,
                )
                form = await parser.parse()
            except MultiPartException as error:
                raise HTTPException(400, error.message) from error
            try:
                envelope, source = form.get("request"), form.get("source")
                if not isinstance(envelope, UploadFile) or not isinstance(source, UploadFile):
                    raise HTTPException(400, "Expected request and source file parts")
                media_type = source.content_type
                if media_type not in PACKAGE_TYPES:
                    return rejected(
                        "UNSUPPORTED_MEDIA_TYPE",
                        "The source must be sent as application/octet-stream (one FCStd file) or "
                        "application/zip (a dependency package)",
                    )
                payload = await envelope.read(MAX_REQUEST_BYTES + 1)
                if len(payload) > MAX_REQUEST_BYTES:
                    raise HTTPException(400, "Request JSON exceeds its size limit")
                try:
                    job = ConversionRequest.model_validate_json(payload)
                    job.check_profile()
                    record = await run_in_threadpool(
                        store(request).submit, job, source.file, media_type
                    )
                except RejectedRequest as error:
                    return rejected(error.code, str(error))
                except ValidationError as error:
                    return rejected("INVALID_REQUEST", validation_message(error))
                except ValueError as error:
                    return rejected("INVALID_REQUEST", str(error))
                except JobConflict as error:
                    raise HTTPException(
                        409, "Job ID already refers to a different request"
                    ) from error
                except QueueFull as error:
                    raise HTTPException(
                        429, "FreeCAD cannot accept more jobs", headers={"Retry-After": "5"}
                    ) from error
                return JSONResponse(
                    record, status_code=202, headers={"Location": f"/api/v1/jobs/{job.jobId}"}
                )
            finally:
                await form.close()
        finally:
            lock.release()

    @app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(authenticate)])
    def status(job_id: UUID, request: Request):
        jobs = store(request)
        with jobs.lock:
            record = jobs.get(str(job_id))
        if record is None:
            raise HTTPException(404, "Job not found")
        return record

    @app.post("/api/v1/jobs/{job_id}/cancel", status_code=202, dependencies=[Depends(authenticate)])
    def cancel(job_id: UUID, request: Request):
        if not store(request).cancel(str(job_id)):
            raise HTTPException(404, "Job not found")
        return {"id": str(job_id)}

    @app.get("/api/v1/jobs/{job_id}/outputs/{role}", dependencies=[Depends(authenticate)])
    def output(job_id: UUID, role: str, request: Request):
        jobs = store(request)
        with jobs.lock:
            record = jobs.get(str(job_id))
            manifest = next(
                (
                    item
                    for item in (record or {}).get("result", {}).get("outputs", [])
                    if item["role"] == role
                ),
                None,
            )
            if manifest is None:
                raise HTTPException(404, "Output not found")
            file = (jobs.root / str(job_id) / ALL_OUTPUTS[role][0]).open("rb")

        def chunks():
            with file:
                while chunk := file.read(1024 * 1024):
                    yield chunk

        return StreamingResponse(
            chunks(),
            media_type=manifest["mediaType"],
            headers={"Content-Length": str(manifest["size"])},
            background=BackgroundTask(file.close),
        )

    return app


# Operations the server may put in an edit plan; saving, recompute and export are implicit.
EDIT_OPERATIONS = (
    "sketch.constraint.set_value",
    "feature.parameter.set_value",
    "material.set",
    "sketch.create",
    "feature.create_pad",
    "feature.create_pocket",
    "feature.create_hole",
    "feature.create_fillet",
    "drawing.create",
    "part.create",
)


def switched_off(name: str) -> bool:
    return os.environ.get(name, "").strip().casefold() in {"0", "false", "no", "off"}


def output_capabilities() -> dict:
    """The files this worker makes, and which of them Modelryx should ask for.

    MODELRYX_FREECAD_STEP_ENABLED, _MESH_ENABLED and _SIZES_ENABLED=false leave out their files.
    Modelryx compares this with the registration, so re-register the worker after a value changes.
    """
    optional = {
        "step": "MODELRYX_FREECAD_STEP_ENABLED",
        "mesh-stl": "MODELRYX_FREECAD_MESH_ENABLED",
        "mesh-3mf": "MODELRYX_FREECAD_MESH_ENABLED",
        "size-family": "MODELRYX_FREECAD_SIZES_ENABLED",
    }
    roles = [role for role in OUTPUTS if role not in optional or not switched_off(optional[role])]
    step = [role for role in roles if role == "step"]
    # Parts are printed one by one, and only a part has sizes.
    part = [role for role in roles if role in optional]
    return {
        "outputRoles": roles,
        "processingProfile": {
            "preferredOutputs": {
                # Parts and assemblies can contain drawing pages.
                "part": ["glb", *part, "drawing-pdf"],
                "assembly": ["glb", *step, "drawing-pdf"],
                "drawing": ["glb", "drawing-pdf"],
            }
        },
    }


def editing_capabilities(adapter) -> dict:
    """Advertise controlled edits unless this worker opts out (MODELRYX_FREECAD_EDITING_ENABLED).

    On by default; false, 0, no or off switches it off. A worker registered under
    Administration > Operations must be re-registered after the value changes.
    """
    if switched_off("MODELRYX_FREECAD_EDITING_ENABLED"):
        return {}
    if adapter.compatibility()[0] != "COMPATIBLE" or not hasattr(adapter, "execute_plan"):
        return {}
    supported = set(getattr(adapter, "capabilities", dict)().get("mutate", EDIT_OPERATIONS))
    operations = [operation for operation in EDIT_OPERATIONS if operation in supported]
    if not operations:
        return {}
    return {"editing": {"version": "1", "documentKinds": ["part"], "operations": operations}}


def rejected(code: str, reason: str) -> JSONResponse:
    """A refused job: ``detail`` for people, ``code`` for programs."""
    return JSONResponse({"detail": reason, "code": code}, status_code=400)


def validation_message(error: ValidationError) -> str:
    """The fields that are wrong and why, without repeating the submitted values."""
    problems = [
        f"{'.'.join(str(part) for part in item['loc']) or 'request'}: {item['msg']}"
        for item in error.errors(include_url=False, include_input=False, include_context=False)
    ]
    return ("The job request is invalid: " + "; ".join(problems[:5]))[:500]


async def bounded_body(request: Request):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise MultiPartException("Source upload exceeds its size limit")
        yield chunk


app = create_app()
