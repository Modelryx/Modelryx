from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime

from pydantic import ValidationError

from modelryx.cad.models import CADWorkerCapabilities, CADWorkerSummary
from modelryx.models import WorkerHeartbeat


def _capabilities(heartbeat: WorkerHeartbeat) -> CADWorkerCapabilities | None:
    payload = dict(heartbeat.capabilities_json or {})
    payload.setdefault("worker_version", heartbeat.worker_version)
    payload.setdefault("cad_version", heartbeat.application_version or "unknown")
    try:
        return CADWorkerCapabilities.model_validate(payload)
    except ValidationError:
        return None


def _timestamp(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _eligible_heartbeats(
    heartbeats: Iterable[WorkerHeartbeat], *, cutoff: datetime | None
) -> list[WorkerHeartbeat]:
    values = [
        heartbeat
        for heartbeat in heartbeats
        if heartbeat.compatibility_state == "COMPATIBLE"
        and heartbeat.status in {"IDLE", "BUSY"}
        and (cutoff is None or _timestamp(heartbeat.last_heartbeat_at) >= _timestamp(cutoff))
    ]
    return sorted(values, key=lambda value: _timestamp(value.last_heartbeat_at), reverse=True)


def worker_capabilities(
    worker_id: str,
    heartbeats: Iterable[WorkerHeartbeat],
    *,
    cutoff: datetime | None = None,
) -> CADWorkerCapabilities:
    for heartbeat in _eligible_heartbeats(heartbeats, cutoff=cutoff):
        capabilities = _capabilities(heartbeat)
        if capabilities is not None and capabilities.worker_id == worker_id:
            return capabilities
    raise ValueError(f"Unknown or unavailable CAD worker: {worker_id}")


def worker_summaries(
    heartbeats: Iterable[WorkerHeartbeat], *, cutoff: datetime | None = None
) -> list[CADWorkerSummary]:
    summaries: dict[str, CADWorkerSummary] = {}
    for heartbeat in _eligible_heartbeats(heartbeats, cutoff=cutoff):
        capabilities = _capabilities(heartbeat)
        if capabilities is None or capabilities.worker_id in summaries:
            continue
        summaries[capabilities.worker_id] = CADWorkerSummary(
            worker_id=capabilities.worker_id,
            cad_system=capabilities.cad_system,
            worker_version=capabilities.worker_version,
            protocol_version=capabilities.protocol_version,
            available=True,
            mutation_enabled=bool(capabilities.mutate),
        )
    return sorted(summaries.values(), key=lambda value: value.worker_id)


# Read operations the inspection serves from the revision's verified metadata snapshot.
EXTERNAL_READ_CAPABILITIES = [
    "document.inspect",
    "feature.tree",
    "feature.parameters",
    "sketch.constraints",
    "geometry.inspect",
    "material.get",
]


def _external_capabilities(worker: dict) -> CADWorkerCapabilities:
    capabilities = worker["capabilities"]
    return CADWorkerCapabilities(
        worker_id=worker["id"],
        worker_version=capabilities["workerVersion"][:100],
        cad_system=capabilities["cadSystem"],
        cad_version="unknown",
        read=EXTERNAL_READ_CAPABILITIES,
        mutate=capabilities["editing"]["operations"],
        limits={"max_document_bytes": 2 * 1024**3, "timeout_seconds": 1800, "max_objects": 100_000},
    )


def editing_workers(db, settings) -> list[dict]:
    """Enabled external workers that advertise controlled edits (edit contract version 1)."""
    from modelryx.services.external_workers import discover_workers

    return [
        worker
        for worker in discover_workers(db, settings)
        if worker["enabled"]
        and worker["capabilities"].get("editing")
        and re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,99}", worker["id"])
    ]


def editing_worker(db, settings, worker_id: str) -> dict:
    worker = next((w for w in editing_workers(db, settings) if w["id"] == worker_id), None)
    if worker is None:
        raise ValueError(f"Unknown or unavailable CAD editing worker: {worker_id}")
    return worker


def editing_worker_capabilities(db, settings, worker_id: str) -> CADWorkerCapabilities:
    return _external_capabilities(editing_worker(db, settings, worker_id))


def editing_worker_summaries(db, settings) -> list[CADWorkerSummary]:
    return [
        CADWorkerSummary(
            worker_id=worker["id"],
            cad_system=worker["capabilities"]["cadSystem"],
            worker_version=worker["capabilities"]["workerVersion"][:100],
            protocol_version="1.0",
            available=True,
            mutation_enabled=True,
            operations=list(worker["capabilities"]["editing"]["operations"]),
        )
        for worker in editing_workers(db, settings)
    ]
