"""Dispatch CAD conversion to the standalone worker."""

import hashlib
import json
import re
import time
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import httpx
from modelryx_worker_sdk import validate_result as validate_worker_result

from modelryx.core.worker_credentials import WORKER_KEY_HEADER, outbound_worker_key
from modelryx.services.size_family import PACKAGE as SIZES_PACKAGE
from modelryx.services.worker_errors import raise_for_worker_status
from modelryx.services.worker_polling import read_job_status

OUTPUTS = {
    "modelryx-preview": ("preview.pfg", "application/zip"),
    "part-metadata": ("preview.part-metadata.json", "application/json"),
    "native-snapshot": ("preview.cad-raw-metadata.json", "application/json"),
}


# Edit jobs (controlled CAD editing) also return the edited native document and the worker's
# report of what it changed and checked.
EDIT_OUTPUTS = {
    "edited-source": ("edited-source.native", "application/octet-stream"),
    "edit-report": ("edit-report.json", "application/json"),
}
# An edited part also gets the files that a conversion makes beside the model. Files made from the
# model before the edit do not go into the new version, so without these it would have none.
EDIT_EXTRA_OUTPUTS = {
    "step": ("model.step", "model/step"),
    "drawing-pdf": ("drawing.pdf", "application/pdf"),
    "mesh-stl": ("model.stl", "model/stl"),
    "mesh-3mf": ("model.3mf", "model/3mf"),
    "size-family": (SIZES_PACKAGE, "application/zip"),
}
# A new part has one size, and is converted again after its check-in.
NEW_PART_OUTPUTS = {"step", "drawing-pdf"}
EDIT_REPORT_MAX_BYTES = 8 * 1024 * 1024
# Workers on the native contract (Inventor, AutoCAD) return the conversion outputs as separate
# roles instead of a Modelryx preview package; an edit job lands them under these names.
NATIVE_OUTPUTS = {
    "native-snapshot": OUTPUTS["native-snapshot"],
    "part-metadata": OUTPUTS["part-metadata"],
    "model-preview": ("model-preview.json", "application/json"),
}
NATIVE_PREFERRED_OUTPUTS = {
    "glb": ("model.glb", "model/gltf-binary"),
    # Pictures of the dimensions and tolerances on the model. Their values are in the metadata.
    "pmi": ("pmi.glb", "model/gltf-binary"),
}


def uses_preview_package(capabilities: dict) -> bool:
    """FreeCAD-style workers return one modelryx-preview package; others return separate roles."""
    return "modelryx-preview" in (capabilities.get("outputRoles") or [])


def convert_remote(
    source,
    workspace,
    output,
    settings,
    job,
    document_kind,
    check_cancelled,
    report,
    *,
    endpoint=None,
    edit_plan=None,
):
    """Convert ``source`` on a standalone worker; with ``edit_plan``, edit it first.

    Outputs land beside ``output`` under their contract names (``EDIT_OUTPUTS`` too for edits).
    """
    root_path = source.relative_to(workspace).as_posix()
    dependencies = [path for path in workspace.rglob("*") if path.is_file()]
    if len(dependencies) == 1:
        upload = source
        media_type = "application/octet-stream"
    else:
        upload = workspace.parent / f"{workspace.name}-source.zip"
        with zipfile.ZipFile(upload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(dependencies):
                archive.write(path, path.relative_to(workspace).as_posix())
        media_type = "application/zip"

    digest = hashlib.sha256()
    with upload.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            check_cancelled()
            digest.update(chunk)
    remote_id = str(uuid.uuid5(job.id, f"attempt:{max(job.attempt_count, 1)}"))
    request = {
        "contractVersion": "1.0",
        "jobId": remote_id,
        "attempt": max(job.attempt_count, 1),
        "documentKind": document_kind,
        "source": {
            "snapshotId": str(job.snapshot_id),
            "sha256": digest.hexdigest(),
            "size": upload.stat().st_size,
            "rootPath": root_path,
        },
        "configuration": None,
        "requiredOutputs": list(OUTPUTS) + (list(EDIT_OUTPUTS) if edit_plan is not None else []),
        "preferredOutputs": [],
        "expiresAt": (
            datetime.now(UTC) + timedelta(seconds=settings.converter_timeout_seconds)
        ).isoformat(),
    }
    if edit_plan is not None:
        request["editPlan"] = edit_plan
    from modelryx.services.cad_worker_settings import worker_default

    endpoint = endpoint or worker_default(settings)
    if not endpoint:
        raise RuntimeError("The external CAD endpoint is not configured")
    base = endpoint.rstrip("/")
    worker_key = outbound_worker_key(settings, endpoint)
    if not worker_key:
        raise RuntimeError("No worker key is configured for the external CAD endpoint")
    headers = {WORKER_KEY_HEADER: worker_key}
    deadline = time.monotonic() + settings.converter_timeout_seconds
    try:
        with httpx.Client(timeout=60, follow_redirects=False) as client:
            capabilities = client.get(f"{base}/api/v1/capabilities", headers=headers)
            raise_for_worker_status(capabilities, "CAD")
            advertised = capabilities.json()
            roles = advertised.get("outputRoles", [])
            package = uses_preview_package(advertised)
            if (
                advertised.get("contractVersion") != "1.0"
                or not isinstance(advertised.get("cadSystem"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}", advertised["cadSystem"])
                or document_kind not in advertised.get("documentKinds", [])
                or not set(OUTPUTS if package else NATIVE_OUTPUTS).issubset(roles)
            ):
                raise RuntimeError("Standalone CAD worker lacks required capabilities")
            if not package:
                if edit_plan is None:
                    raise RuntimeError("This CAD worker converts through the external worker job")
                request["requiredOutputs"] = list(NATIVE_OUTPUTS) + list(EDIT_OUTPUTS)
                request["preferredOutputs"] = [r for r in NATIVE_PREFERRED_OUTPUTS if r in roles]
            if edit_plan is not None and edit_plan["operation"] not in (
                (advertised.get("editing") or {}).get("operations", [])
            ):
                raise RuntimeError("The CAD worker does not offer this edit; check its settings")
            if edit_plan is not None and package:
                extra = [
                    role
                    for role in EDIT_EXTRA_OUTPUTS
                    if role in roles
                    and (edit_plan["operation"] != "part.create" or role in NEW_PART_OUTPUTS)
                ]
                if edit_plan["operation"] == "drawing.create":
                    if "drawing-pdf" not in extra:
                        raise RuntimeError("The CAD worker cannot make a PDF of the drawing")
                    extra.remove("drawing-pdf")
                    request["requiredOutputs"].append("drawing-pdf")
                request["preferredOutputs"] = extra
            request["cadSystem"] = advertised["cadSystem"]
            with upload.open("rb") as stream:
                response = client.post(
                    f"{base}/api/v1/jobs",
                    headers=headers,
                    files={
                        "request": ("request.json", json.dumps(request), "application/json"),
                        "source": (upload.name, stream, media_type),
                    },
                )
            raise_for_worker_status(response, "CAD")

            def check_active() -> None:
                check_cancelled()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Standalone CAD worker timed out")

            def wait(seconds: float) -> None:
                time.sleep(seconds)
                check_active()

            while True:
                try:
                    check_active()
                    record = read_job_status(
                        client, f"{base}/api/v1/jobs/{remote_id}", headers=headers, wait=wait
                    )
                except Exception:
                    # Nobody will collect the result, so the CAD system must not keep working.
                    try:
                        client.post(f"{base}/api/v1/jobs/{remote_id}/cancel", headers=headers)
                    except httpx.HTTPError:
                        pass
                    raise
                if record.get("id") != remote_id:
                    raise RuntimeError("Standalone CAD worker returned a different job")
                state = record.get("state")
                if state in {"ReadyToPublish", "Partial"}:
                    break
                if state in {"Failed", "Cancelled", "Expired"}:
                    error = record.get("error") if isinstance(record.get("error"), dict) else {}
                    message = error.get("message")
                    if state == "Failed" and isinstance(message, str) and message.strip():
                        # The worker's own reason, such as why FreeCAD refused an edit.
                        raise RuntimeError(message.strip()[:500])
                    raise RuntimeError(f"Standalone CAD job ended in {state}")
                if state not in {
                    "Queued",
                    "Reconstructing",
                    "Extracting",
                    "Converting",
                    "Validating",
                }:
                    raise RuntimeError("Standalone CAD worker returned an invalid state")
                report(
                    str(record.get("stage") or "CONVERTING")[:32],
                    min(69, max(20, int(record.get("progress") or 20))),
                    "Processing with the standalone CAD worker.",
                )
                time.sleep(1)
            result = record.get("result")
            validate_result(request, result, state, settings, advertised.get("adapterVersion"))
            names = {
                **OUTPUTS,
                **NATIVE_OUTPUTS,
                **NATIVE_PREFERRED_OUTPUTS,
                **EDIT_OUTPUTS,
                **EDIT_EXTRA_OUTPUTS,
            }
            for manifest in result["outputs"]:
                role = manifest["role"]
                path = output.parent / names[role][0]
                digest = hashlib.sha256()
                size = 0
                with client.stream(
                    "GET", base + manifest["downloadUrl"], headers=headers
                ) as response:
                    response.raise_for_status()
                    with path.open("wb") as stream:
                        for chunk in response.iter_bytes():
                            check_cancelled()
                            size += len(chunk)
                            if size > manifest["size"]:
                                raise RuntimeError(f"CAD output {role} exceeds its declared size")
                            digest.update(chunk)
                            stream.write(chunk)
                if size != manifest["size"] or digest.hexdigest() != manifest["sha256"].lower():
                    raise RuntimeError(f"CAD output {role} failed integrity validation")
    finally:
        if upload != source:
            upload.unlink(missing_ok=True)


def validate_result(request, result, state, settings, expected_adapter_version=None):
    limits = {
        role: (
            media_type,
            settings.max_preview_package_bytes
            if role == "modelryx-preview"
            else settings.max_preview_bom_bytes,
        )
        for role, (_, media_type) in OUTPUTS.items()
    }
    limits["model-preview"] = (NATIVE_OUTPUTS["model-preview"][1], settings.max_preview_bom_bytes)
    for role, (_, media_type) in NATIVE_PREFERRED_OUTPUTS.items():
        limits[role] = (media_type, settings.max_preview_glb_bytes)
    for role, (_, media_type) in EDIT_EXTRA_OUTPUTS.items():
        limits[role] = (media_type, settings.max_preview_package_bytes)
    limits["drawing-pdf"] = (EDIT_EXTRA_OUTPUTS["drawing-pdf"][1], settings.max_pdf_preview_bytes)
    limits["edited-source"] = (EDIT_OUTPUTS["edited-source"][1], settings.cad_session_max_bytes)
    limits["edit-report"] = (EDIT_OUTPUTS["edit-report"][1], EDIT_REPORT_MAX_BYTES)
    try:
        validate_worker_result(request, result, allowed_outputs=limits)
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"Standalone CAD result is invalid: {error}") from error
    if (
        expected_adapter_version is not None
        and result["adapterVersion"] != expected_adapter_version
    ) or state != ("Partial" if result["warnings"] else "ReadyToPublish"):
        raise RuntimeError("Standalone CAD result has invalid status or converter version")
