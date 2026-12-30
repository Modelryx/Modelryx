"""Configuration and capability matching for standalone CAD workers."""

import json
import re
from collections import deque
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from secrets import randbelow
from threading import Lock

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.config import Settings, get_settings
from modelryx.core.worker_credentials import WORKER_KEY_HEADER, outbound_worker_key
from modelryx.models import ApplicationSetting
from modelryx.services.cad_systems import cad_system_identity
from modelryx.services.worker_errors import UNREACHABLE_ERRORS
from modelryx.services.worker_output_policy import validate_processing_profile

PREFIX = "external_worker."
JOB_TYPE = "EXTERNAL_CAD_TO_MODELRYX"
REQUIRED_OUTPUTS = frozenset({"native-snapshot", "part-metadata", "model-preview"})
DOCUMENT_KINDS = frozenset({"part", "assembly", "drawing", "model", "presentation"})
# The original boolean capability covered these two formats.
LEGACY_MODEL_STATE_EXTENSIONS = frozenset({".ipt", ".iam"})


class AmbiguousWorkerError(ValueError):
    """A source maps to different CAD systems or conflicting registrations."""


def _capability_system(value: object) -> str:
    if not isinstance(value, dict) or value.get("contractVersion") != "1.0":
        raise ValueError("Worker must advertise contract version 1.0")
    system = value.get("cadSystem")
    if not isinstance(system, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}", system):
        raise ValueError("Worker CAD system contains invalid characters")
    return system


def validate_dependency_capabilities(value: object) -> dict:
    """Preprocessors advertise analysis support without conversion output roles."""
    system = _capability_system(value)
    if value.get("dependencyAnalysis") is not True:
        raise ValueError("The endpoint does not advertise dependency analysis")
    return {"contractVersion": "1.0", "cadSystem": system, "dependencyAnalysis": True}


def runtime_cad_version(value: object) -> str | None:
    """The native CAD runtime a worker reports in its capabilities, when it reports one.

    ``cadVersion`` describes the installed CAD product (for example "Autodesk Inventor 2027"),
    which changes when the CAD software is updated. It is shown to administrators and never part
    of the registered capabilities, so a CAD update does not ask for re-registration.
    """
    if not isinstance(value, dict):
        return None
    version = value.get("cadVersion")
    if not isinstance(version, str):
        return None
    version = " ".join(version.split())
    return version[:100] if version and version.isprintable() else None


def runtime_geometry_conversion(value: object) -> dict | None:
    """Whether a worker can reach the STEP server that makes its 3D previews, when it reports this.

    Like ``cadVersion`` it describes the moment, so it is shown to administrators and never part of
    the registered capabilities.
    """
    state = value.get("geometryConversion") if isinstance(value, dict) else None
    if not isinstance(state, dict) or state.get("status") not in ("AVAILABLE", "UNAVAILABLE"):
        return None
    detail = state.get("detail")
    detail = " ".join(detail.split()) if isinstance(detail, str) else ""
    return {
        "status": state["status"],
        "detail": detail[:500] if detail and detail.isprintable() else None,
    }


def validate_capabilities(value: object) -> dict:
    """Accept only a bounded, supported subset of the versioned worker contract."""
    system = _capability_system(value)
    name = value.get("workerName", system)
    version = value.get("workerVersion", "unknown")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise ValueError("Worker name must contain between 1 and 100 characters")
    if not isinstance(version, str) or not 1 <= len(version.strip()) <= 100:
        raise ValueError("Worker version must contain between 1 and 100 characters")

    def strings(name: str, pattern: str) -> list[str]:
        values = value.get(name)
        if not isinstance(values, list) or not 1 <= len(values) <= 32:
            raise ValueError(f"Worker {name} must be a nonempty list of at most 32 entries")
        if any(not isinstance(item, str) or not re.fullmatch(pattern, item) for item in values):
            raise ValueError(f"Worker {name} contains an invalid entry")
        return sorted(set(values))

    kinds = strings("documentKinds", r"[a-z][a-z0-9-]{0,31}")
    extensions = [item.casefold() for item in strings("sourceExtensions", r"\.[A-Za-z0-9]{1,16}")]
    extensions = sorted(set(extensions))
    outputs = strings("outputRoles", r"[a-z][a-z0-9-]{0,63}")
    if not set(kinds) <= DOCUMENT_KINDS:
        raise ValueError("Worker advertises an unsupported document kind")
    if not REQUIRED_OUTPUTS <= set(outputs):
        raise ValueError("Worker must provide native-snapshot, part-metadata, and model-preview")
    dependency_analysis = value.get("dependencyAnalysis", False)
    if type(dependency_analysis) is not bool:
        raise ValueError("Worker dependencyAnalysis must be a boolean")
    capabilities = {
        "contractVersion": "1.0",
        "cadSystem": system,
        "workerName": name.strip(),
        "workerVersion": version.strip(),
        "documentKinds": kinds,
        "sourceExtensions": extensions,
        "outputRoles": outputs,
        "dependencyAnalysis": dependency_analysis,
    }
    if "editing" in value:
        capabilities["editing"] = validate_editing_capabilities(value["editing"], kinds)
    if "processingProfile" in value:
        capabilities["processingProfile"] = validate_processing_profile(
            value["processingProfile"], kinds, outputs
        )
    if "modelStateSelection" in value:
        if type(value["modelStateSelection"]) is not bool:
            raise ValueError("Worker modelStateSelection must be a boolean")
        capabilities["modelStateSelection"] = value["modelStateSelection"]
    if "modelStateSourceExtensions" in value:
        declared = strings("modelStateSourceExtensions", r"\.[A-Za-z0-9]{1,16}")
        model_state_extensions = {ext.casefold() for ext in declared}
        if not capabilities.get("modelStateSelection") or not model_state_extensions.issubset(
            extensions
        ):
            raise ValueError(
                "Worker modelStateSourceExtensions requires model state support "
                "and advertised formats"
            )
        capabilities["modelStateSourceExtensions"] = sorted(model_state_extensions)
    return capabilities


EDIT_OPERATIONS = frozenset(
    {
        "sketch.constraint.set_value",
        "feature.parameter.set_value",
        # A named model or user parameter (Inventor parameters, AutoCAD user parameters).
        "parameter.set_value",
        # A title block attribute of an AutoCAD drawing, by tag.
        "attribute.set_value",
        "material.set",
        "sketch.create",
        "feature.create_pad",
        "feature.create_pocket",
        "feature.create_hole",
        "feature.create_fillet",
        # A drawing page with the views and main dimensions of a part (FreeCAD).
        "drawing.create",
        # A new part from a form (cad/part_drafts.py). It has no existing document to edit.
        "part.create",
    }
)


def validate_editing_capabilities(value: object, kinds: list[str]) -> dict:
    """Controlled CAD edits a worker accepts in an edit job (edit contract version 1)."""
    if not isinstance(value, dict) or set(value) != {"version", "documentKinds", "operations"}:
        raise ValueError("Worker editing must declare version, documentKinds and operations")
    if value["version"] != "1":
        raise ValueError("Worker editing version is unsupported")
    edit_kinds, operations = value["documentKinds"], value["operations"]
    # Parts, and drawings for workers whose documents are drawings (AutoCAD title blocks).
    if (
        not isinstance(edit_kinds, list)
        or not edit_kinds
        or len(set(edit_kinds)) != len(edit_kinds)
        or any(kind not in {"part", "drawing"} or kind not in kinds for kind in edit_kinds)
        or not isinstance(operations, list)
        or not 1 <= len(operations) <= 32
        or any(operation not in EDIT_OPERATIONS for operation in operations)
    ):
        raise ValueError("Worker editing advertises unsupported document kinds or operations")
    return {
        "version": "1",
        "documentKinds": sorted(edit_kinds, key=["part", "drawing"].index),
        "operations": sorted(set(operations)),
    }


def supports_model_state(filename: str, worker: dict | None) -> bool:
    capabilities = worker["capabilities"] if worker else {}
    extension = Path(filename).suffix.casefold()
    supported_formats = capabilities.get(
        "modelStateSourceExtensions", LEGACY_MODEL_STATE_EXTENSIONS
    )
    return (
        capabilities.get("modelStateSelection") is True
        and extension in capabilities["sourceExtensions"]
        and extension in supported_formats
    )


def registered_workers(db: Session) -> list[dict]:
    rows = db.scalars(
        select(ApplicationSetting)
        .where(ApplicationSetting.key.startswith(PREFIX, autoescape=True))
        .order_by(ApplicationSetting.key)
    )
    result = []
    for row in rows:
        try:
            value = json.loads(row.value)
            capabilities = validate_capabilities(value["capabilities"])
            if not isinstance(value.get("url"), str) or type(value.get("enabled")) is not bool:
                continue
            result.append({"id": row.key[len(PREFIX) :], **value, "capabilities": capabilities})
        except (ValueError, TypeError, KeyError):
            continue
    return result


class WorkerCapabilitiesChanged(ValueError):
    """The live worker no longer matches its registered capabilities."""


async def probe_external_worker(
    worker: dict, settings: Settings, *, check_ready: bool = True
) -> dict:
    worker_key = outbound_worker_key(settings, worker["url"])
    if not worker_key:
        raise ValueError("No worker key is configured for this worker.")
    async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
        if check_ready:
            readiness = await client.get(f"{worker['url'].rstrip('/')}/ready")
            readiness.raise_for_status()
        response = await client.get(
            f"{worker['url'].rstrip('/')}/api/v1/capabilities",
            headers={WORKER_KEY_HEADER: worker_key},
        )
        response.raise_for_status()
        capabilities = response.json()
        if validate_capabilities(capabilities) != worker["capabilities"]:
            raise WorkerCapabilitiesChanged("External worker capabilities changed; re-register it")
        return capabilities


def matching_workers(
    db: Session, filename: str, cad_system: str, settings: Settings | None = None
) -> list[dict]:
    """Return the enabled endpoints for one CAD system and source format."""
    extension = Path(filename).suffix.casefold()
    system = cad_system_identity(cad_system).id
    candidates = [
        w
        for w in discover_workers(db, settings or get_settings())
        if w["enabled"]
        and extension in w["capabilities"]["sourceExtensions"]
        and (
            system in {"", "unknown"}
            or cad_system_identity(w["capabilities"]["cadSystem"]).id == system
        )
    ]
    validate_worker_pool(candidates)
    return candidates


def validate_worker_pool(candidates: list[dict]) -> None:
    if len(candidates) < 2:
        return
    systems = {cad_system_identity(w["capabilities"]["cadSystem"]).id for w in candidates}
    if len(systems) != 1:
        raise AmbiguousWorkerError("More than one CAD system matches this source")
    urls = {w.get("url", "").rstrip("/").casefold() for w in candidates}
    if "" in urls or len(urls) != len(candidates):
        raise AmbiguousWorkerError("Multiple registrations match the same worker endpoint")


def matching_worker(
    db: Session, filename: str, cad_system: str, settings: Settings | None = None
) -> dict | None:
    """Return a format representative for eligibility checks, without consuming a turn."""
    workers = matching_workers(db, filename, cad_system, settings)
    return workers[0] if workers else None


_rotation_lock = Lock()


@lru_cache(maxsize=256)
def _pool_rotation(endpoints: tuple[str, ...]) -> deque[str]:
    # Stagger the first choice across independent API and general-worker processes.
    rotation = deque(endpoints)
    rotation.rotate(randbelow(len(endpoints)))
    return rotation


def dispatch_order(workers: list[dict]) -> Iterator[dict]:
    """Take a turn per attempted endpoint, so skipping one keeps its peers balanced."""
    if len(workers) < 2:
        yield from workers
        return
    remaining = {w["url"]: w for w in workers}
    endpoints = tuple(sorted(remaining))
    while remaining:
        # A concurrent dispatch may advance the rotation between probes. Never
        # probe the same URL twice or hold the lock while contacting a server.
        with _rotation_lock:
            rotation = _pool_rotation(endpoints)
            url = next(url for url in rotation if url in remaining)
            rotation.remove(url)
            rotation.append(url)
        yield remaining.pop(url)


def default_worker_unreachable(db: Session, settings: Settings) -> bool:
    """Whether the configured CAD server, which nobody has to register, does not answer now."""
    from modelryx.services.cad_worker_settings import CAD_WORKER_KEY, configured_url, worker_default

    url = configured_url(db, CAD_WORKER_KEY, worker_default(settings))
    worker_key = outbound_worker_key(settings, url)
    if not url or not worker_key:
        return False
    try:
        with httpx.Client(timeout=3.0, follow_redirects=False) as client:
            client.get(
                f"{url.rstrip('/')}/api/v1/capabilities", headers={WORKER_KEY_HEADER: worker_key}
            )
    except UNREACHABLE_ERRORS:
        return True
    except httpx.HTTPError:
        return False
    return False


def discover_workers(db: Session, settings: Settings) -> list[dict]:
    """Merge registrations with capabilities advertised by the configured external server.

    Registrations remain authoritative. URL-only deployments expose the same neutral format
    contract, without inventing extensions or requiring a second administrator registration.
    """
    workers = registered_workers(db)
    from modelryx.services.cad_worker_settings import CAD_WORKER_KEY, configured_url, worker_default

    url = configured_url(db, CAD_WORKER_KEY, worker_default(settings))
    worker_key = outbound_worker_key(settings, url)
    if (
        not url
        or not worker_key
        or any(w["enabled"] and w["url"].rstrip("/") == url.rstrip("/") for w in workers)
    ):
        return workers
    try:
        with httpx.Client(timeout=3.0, follow_redirects=False) as client:
            response = client.get(
                f"{url.rstrip('/')}/api/v1/capabilities",
                headers={WORKER_KEY_HEADER: worker_key},
            )
            response.raise_for_status()
            capabilities = validate_capabilities(response.json())
    except (httpx.HTTPError, ValueError, TypeError):
        return workers
    if any(
        w["enabled"]
        and cad_system_identity(w["capabilities"]["cadSystem"]).id
        == cad_system_identity(capabilities["cadSystem"]).id
        for w in workers
    ):
        return workers
    identifier = re.sub(r"[^a-z0-9_-]", "", capabilities["cadSystem"].casefold())
    if not identifier or not identifier[0].isalpha():
        identifier = "configured-" + identifier
    identifier = identifier[:64]
    if any(w["id"] == identifier for w in workers):
        identifier = "configured-" + identifier[:53]
    return [*workers, {"id": identifier, "url": url, "enabled": True, "capabilities": capabilities}]
