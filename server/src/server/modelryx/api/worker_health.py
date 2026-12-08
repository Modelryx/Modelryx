import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.core.worker_credentials import (
    WORKER_KEY_HEADER,
    heartbeat_key_matches,
    outbound_worker_key,
)
from modelryx.models import WorkerHeartbeat
from modelryx.services.cad_systems import CAD_SYSTEMS, cad_system_identity, worker_system_fields

router = APIRouter(prefix="/api/v1/workers", tags=["worker-health"])
Db = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]
Actor = Annotated[Principal, Depends(current_principal)]
BUILT_IN_EXTENSIONS = {".step", ".stp"}


@router.get("/cad-systems")
def cad_system_catalog(db: Db, _: Actor, settings: Config) -> list[dict]:
    """Expose CAD product names independently of processing endpoints."""
    from modelryx.services.external_workers import discover_workers

    systems = {system.id: system for system in CAD_SYSTEMS}
    configured: set[str] = set()
    for worker in discover_workers(db, settings):
        if not worker["enabled"]:
            continue
        capabilities = worker["capabilities"]
        system = cad_system_identity(capabilities["cadSystem"])
        systems.setdefault(system.id, system)
        if set(capabilities["sourceExtensions"]) - BUILT_IN_EXTENSIONS:
            configured.add(system.id)
    return [
        {"id": system.id, "label": system.label, "aliases": system.aliases,
         "hasWorker": system.id in configured}
        for system in sorted(systems.values(), key=lambda entry: (entry.label.casefold(), entry.id))
    ]


@router.get("/external-formats")
def external_formats(db: Db, _: Actor, settings: Config) -> list[dict]:
    """Expose supported formats without exposing worker endpoints or credentials."""
    from modelryx.services.external_workers import discover_workers

    # STEP retains its built-in path. Native CAD formats use external registrations.
    return [
        {
            "id": worker["id"],
            "cadSystem": worker["capabilities"]["cadSystem"],
            **worker_system_fields(worker["capabilities"]["cadSystem"]),
            "workerName": worker["capabilities"]["workerName"],
            "workerVersion": worker["capabilities"]["workerVersion"],
            "sourceExtensions": [
                extension
                for extension in worker["capabilities"]["sourceExtensions"]
                if extension not in BUILT_IN_EXTENSIONS
            ],
            "documentKinds": worker["capabilities"]["documentKinds"],
            "dependencyAnalysis": worker["capabilities"]["dependencyAnalysis"],
        }
        for worker in discover_workers(db, settings)
        if worker["enabled"]
        and any(
            extension not in BUILT_IN_EXTENSIONS
            for extension in worker["capabilities"]["sourceExtensions"]
        )
    ]


class HeartbeatRequest(BaseModel):
    worker_type: str = Field(min_length=2, max_length=32, pattern=r"^[A-Z][A-Z0-9_-]*$")
    machine_name: str = Field(min_length=1, max_length=255)
    worker_version: str = Field(min_length=1, max_length=100)
    application_version: str | None = Field(default=None, max_length=100)
    adapter_version: str | None = Field(default=None, max_length=100)
    compatibility_state: Literal["COMPATIBLE", "INCOMPATIBLE", "UNKNOWN"] = "UNKNOWN"
    capabilities: dict[str, Any] = Field(default_factory=dict)
    status: Literal["IDLE", "BUSY", "DEGRADED"] = "IDLE"
    current_job_id: uuid.UUID | None = None
    detail: str | None = Field(default=None, max_length=500)


@router.put("/heartbeat", status_code=204)
def record_heartbeat(
    payload: HeartbeatRequest,
    db: Db,
    settings: Config,
    x_modelryx_worker_key: Annotated[str | None, Header()] = None,
) -> Response:
    if not heartbeat_key_matches(settings, payload.worker_type, x_modelryx_worker_key):
        raise HTTPException(status_code=401, detail="Invalid worker credential")
    values = {
        **payload.model_dump(exclude={"capabilities"}),
        "capabilities_json": payload.capabilities,
        "last_heartbeat_at": datetime.now(UTC),
    }
    statement = insert(WorkerHeartbeat).values(**values)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.worker_type, WorkerHeartbeat.machine_name],
            set_={
                key: value
                for key, value in values.items()
                if key not in {"worker_type", "machine_name"}
            },
        )
    )
    db.commit()
    return Response(status_code=204)


class WorkerPreflightResponse(BaseModel):
    worker_type: str
    available: bool
    compatible: bool
    status: str | None = None
    message: str
    application_version: str | None = None
    adapter_version: str | None = None
    capabilities: dict = Field(default_factory=dict)


def _best_heartbeat(
    db: Session, worker_type: str, settings: Settings
) -> tuple[WorkerHeartbeat | None, bool]:
    rows = list(
        db.scalars(
            select(WorkerHeartbeat)
            .where(WorkerHeartbeat.worker_type == worker_type)
            .order_by(WorkerHeartbeat.last_heartbeat_at.desc())
        )
    )
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.worker_heartbeat_timeout_seconds)
    online = [row for row in rows if row.last_heartbeat_at >= cutoff]
    preferred = next(
        (row for row in online if row.compatibility_state != "INCOMPATIBLE"),
        online[0] if online else (rows[0] if rows else None),
    )
    return preferred, bool(online)


@router.get("/preflight", response_model=WorkerPreflightResponse)
async def worker_preflight(
    worker_type: Annotated[
        str, Query(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.:-]*$")
    ],
    db: Db,
    _: Actor,
    settings: Config,
    worker_id: Annotated[str | None, Query(max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")] = None,
) -> WorkerPreflightResponse:
    from modelryx.services.cad_routing import PLATFORM_WORKER_TYPES
    from modelryx.services.external_workers import discover_workers, validate_capabilities

    requested = worker_type.casefold()
    normalized = "".join(char for char in requested if char.isalnum())
    workers = (
        []
        if worker_id is None and worker_type.upper() in PLATFORM_WORKER_TYPES
        else discover_workers(db, settings)
    )
    candidates = [
        worker
        for worker in workers
        if worker["enabled"]
        and (
            worker["id"] == worker_id
            if worker_id is not None
            else (
                worker["id"].casefold() == requested
                or "".join(
                    char
                    for char in worker["capabilities"]["cadSystem"].casefold()
                    if char.isalnum()
                )
                == normalized
            )
        )
    ]
    if len(candidates) > 1:
        return WorkerPreflightResponse(
            worker_type=worker_type,
            available=False,
            compatible=False,
            message="Multiple enabled external workers match; select a unique worker registration.",
        )
    if candidates:
        external = candidates[0]
        available = False
        capabilities = {}
        try:
            worker_key = outbound_worker_key(settings, external["url"])
            if not worker_key:
                raise ValueError("No worker key is configured for this worker.")
            async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
                readiness = await client.get(f"{external['url'].rstrip('/')}/ready")
                readiness.raise_for_status()
                response = await client.get(
                    f"{external['url'].rstrip('/')}/api/v1/capabilities",
                    headers={WORKER_KEY_HEADER: worker_key},
                )
                response.raise_for_status()
                capabilities = response.json()
                if validate_capabilities(capabilities) != external["capabilities"]:
                    raise ValueError("Worker capabilities changed; register the worker again.")
            available = True
        except (httpx.HTTPError, ValueError, TypeError):
            pass
        return WorkerPreflightResponse(
            worker_type=worker_type,
            available=available,
            compatible=available,
            status="IDLE" if available else None,
            message=(
                "External CAD worker is online and compatible."
                if available
                else (
                    "The selected external CAD worker is offline or incompatible. "
                    "Check its readiness, shared key and registration."
                )
            ),
            adapter_version=capabilities.get("workerVersion") if available else None,
            capabilities=capabilities if available else {},
        )
    if worker_id is not None or worker_type.upper() not in PLATFORM_WORKER_TYPES:
        return WorkerPreflightResponse(
            worker_type=worker_type,
            available=False,
            compatible=False,
            message=(
                "No matching enabled external CAD worker could be verified. "
                "Check its registration or configured endpoint."
            ),
        )
    heartbeat, available = _best_heartbeat(db, worker_type, settings)
    compatible = bool(available and heartbeat and heartbeat.compatibility_state != "INCOMPATIBLE")
    if not available:
        message = (
            f"{worker_type} processing is currently unavailable. You may stage files, "
            "but processing will wait for an online worker."
        )
    elif not compatible:
        message = heartbeat.detail or f"{worker_type} worker is incompatible with this server."
    elif heartbeat.status == "DEGRADED":
        message = heartbeat.detail or f"{worker_type} worker is online with limited capabilities."
    else:
        message = f"{worker_type} worker is online and compatible."
    return WorkerPreflightResponse(
        worker_type=worker_type,
        available=available,
        compatible=compatible,
        status=heartbeat.status if heartbeat else None,
        message=message,
        application_version=heartbeat.application_version if heartbeat else None,
        adapter_version=heartbeat.adapter_version if heartbeat else None,
        capabilities=heartbeat.capabilities_json if heartbeat else {},
    )
