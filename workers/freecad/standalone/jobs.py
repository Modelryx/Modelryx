"""Durable single-process FreeCAD conversion queue."""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, RLock, Thread
from uuid import uuid4
from zipfile import ZipFile

from document_integrity import declared_content
from modelryx_worker_sdk import describe_output, validate_result
from worker_io import atomic_write_json

from .conversion import (
    ALL_OUTPUTS,
    OUTPUTS,
    ConversionRequest,
    RejectedRequest,
    expired,
    is_fcstd_document,
    materialize_source,
)


def export_preview_members(package: ZipFile, workspace: Path, requested: set[str]) -> None:
    """Expose the generic worker roles without changing the authoritative PFG conversion."""
    for role in ("model-preview", "glb"):
        if role not in requested:
            continue
        name, _, limit = OUTPUTS[role]
        entries = [entry for entry in package.infolist() if entry.filename == name]
        if len(entries) != 1 or not 0 < entries[0].file_size <= limit:
            raise ValueError(f"FreeCAD preview has a missing, ambiguous or oversized {role} output")
        with package.open(entries[0]) as source, (workspace / name).open("wb") as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)
        file = workspace / name
        if role == "model-preview":
            value = json.loads(file.read_bytes())
            if not isinstance(value, dict):
                raise ValueError("FreeCAD model preview must be a JSON object")
        else:
            with file.open("rb") as stream:
                header = stream.read(12)
            if (len(header) != 12 or header[:4] != b"glTF"
                    or int.from_bytes(header[4:8], "little") != 2
                    or int.from_bytes(header[8:12], "little") != file.stat().st_size):
                raise ValueError("FreeCAD GLB output is invalid")


LOGGER = logging.getLogger(__name__)
DAMAGED_PREFIX = ".damaged-"
# Files exported beside the model, with their first bytes. A binary STL file has none of its own.
EXTRA_OUTPUTS = {
    "step": b"ISO-10303-21;",
    "mesh-stl": b"",
    "mesh-3mf": b"PK\x03\x04",
    "drawing-pdf": b"%PDF-",
    "size-family": b"PK\x03\x04",
}
# What one run of FreeCAD exports, with its name in messages. In this order: the sizes can take the
# longest, and the time of a job is limited.
EXTRA_EXPORTS = (
    ("STEP file", ("step",)),
    ("3D printing file", ("mesh-stl", "mesh-3mf")),
    ("drawing PDF", ("drawing-pdf",)),
    ("list of sizes", ("size-family",)),
)
SIZE_MISMATCH = "The uploaded source does not have the size given in the request"
ACTIVE = {"Queued", "Reconstructing", "Extracting", "Validating"}


_NATIVE_ERROR = re.compile(r"^(?:ValueError|RuntimeError): (.+)$", re.MULTILINE)


def native_failure_message(error: Exception, action: str) -> str:
    """The reason that a FreeCAD script gave, without the traceback."""
    reasons = _NATIVE_ERROR.findall(str(error))
    reason = reasons[-1].strip() if reasons else "see the worker log"
    return f"FreeCAD could not {action}: {reason}"[:500]


def may_have_drawing_pages(source: Path) -> bool:
    """Whether to start the FreeCAD window for the PDF, which takes seconds."""
    try:
        types = declared_content(source).types.values()
    except ValueError:
        return True  # Let FreeCAD decide.
    return any(type_id.startswith("TechDraw::DrawPage") for type_id in types)


def has_sizes(metadata: Path) -> bool:
    """Whether the conversion found several configurations to choose from."""
    try:
        found = json.loads(metadata.read_text(encoding="utf-8")).get("configurations") or []
        return any(
            entry.get("kind") == "model_state" and len(entry.get("available") or []) > 1
            for entry in found
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def seconds_left(request: ConversionRequest) -> float:
    return (request.expiresAt - datetime.now(UTC)).total_seconds()


def publish_reserve(remaining: float) -> float:
    """Time kept free after an optional output, so that a finished model still gets published."""
    return min(30.0, remaining * 0.2)


class JobInterrupted(Exception):
    def __init__(self, state: str):
        self.state = state


class JobConflict(Exception):
    pass


class QueueFull(Exception):
    pass


class JobStore:
    def __init__(self, root: Path, adapter, *, capacity: int = 4, retention: int = 86400):
        self.root = root
        self.adapter = adapter
        self.capacity = capacity
        self.retention = retention
        self.lock = RLock()
        self.stop = Event()
        self.thread = Thread(target=self.run, name="freecad-queue")

    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        for path in self.root.glob(".upload-*"):
            shutil.rmtree(path)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join()

    def records(self):
        """Every readable job. A damaged one is set aside, so that it cannot stop the others."""
        found = []
        for path in self.root.glob("[!.]*/job.json"):
            try:
                found.append(self.read(path))
            except ValueError:
                self.set_aside(path.parent)
        return found

    @staticmethod
    def read(path: Path) -> dict:
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("id") != path.parent.name:
            raise ValueError("The job record is incomplete")
        try:
            ConversionRequest.model_validate(record["request"])
            for field in ("createdAt", "updatedAt"):
                if datetime.fromisoformat(record[field]).tzinfo is None:
                    raise ValueError("The job record has a time without a timezone")
            record["state"], record["sourceMediaType"], record["cancellationRequested"]
        except (KeyError, TypeError) as error:
            raise ValueError("The job record is incomplete") from error
        return record

    def set_aside(self, directory: Path) -> None:
        target = self.root / f"{DAMAGED_PREFIX}{directory.name}-{uuid4().hex[:8]}"
        try:
            directory.rename(target)
            # Its age decides when it is removed; the rename does not change it.
            os.utime(target)
        except OSError:
            LOGGER.exception("Could not set aside the damaged job %s", directory.name)
        else:
            LOGGER.error("Set aside the damaged job %s as %s", directory.name, target.name)

    def remove_old_damaged(self) -> None:
        for path in self.root.glob(f"{DAMAGED_PREFIX}*"):
            try:
                if time.time() - path.stat().st_mtime >= self.retention:
                    shutil.rmtree(path)
            except OSError:
                LOGGER.warning("Could not remove the damaged job %s", path.name, exc_info=True)

    def write(self, record: dict, **changes) -> None:
        record.update(changes, updatedAt=datetime.now(UTC).isoformat())
        atomic_write_json(self.root / record["id"] / "job.json", record)

    def get(self, job_id: str) -> dict | None:
        path = self.root / job_id / "job.json"
        if not path.is_file():
            return None
        try:
            return self.read(path)
        except ValueError:
            self.set_aside(path.parent)
            return None

    def cancel(self, job_id: str) -> bool:
        with self.lock:
            record = self.get(job_id)
            if record is None:
                return False
            if record["state"] in ACTIVE:
                self.write(record, cancellationRequested=True)
            return True

    def submit(self, request: ConversionRequest, stream, media_type: str) -> dict:
        payload = request.model_dump(mode="json")
        with TemporaryDirectory(dir=self.root, prefix=".upload-") as staging:
            directory = Path(staging)
            digest = hashlib.sha256()
            size = 0
            with (directory / "source").open("wb") as target:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > request.source.size:
                        raise RejectedRequest("SOURCE_SIZE_MISMATCH", SIZE_MISMATCH)
                    digest.update(chunk)
                    target.write(chunk)
            if size != request.source.size:
                raise RejectedRequest("SOURCE_SIZE_MISMATCH", SIZE_MISMATCH)
            if digest.hexdigest() != request.source.sha256.lower():
                raise RejectedRequest(
                    "SOURCE_CHECKSUM_MISMATCH",
                    "The uploaded source does not match the SHA-256 in the request",
                )
            with self.lock:
                current = self.get(request.jobId)
                if current is not None:
                    if current["request"] != payload or current["sourceMediaType"] != media_type:
                        raise JobConflict
                    return current
                if expired(request):
                    raise RejectedRequest(
                        "REQUEST_EXPIRED",
                        "The job request has expired. If it is new, compare the clocks of the "
                        "server and the worker",
                    )
                if self.adapter.compatibility()[0] != "COMPATIBLE":
                    raise QueueFull
                if sum(record["state"] in ACTIVE for record in self.records()) >= self.capacity:
                    raise QueueFull
                now = datetime.now(UTC).isoformat()
                record = {
                    "id": request.jobId,
                    "request": payload,
                    "sourceMediaType": media_type,
                    "state": "Queued",
                    "stage": "queued",
                    "progress": 0,
                    "createdAt": now,
                    "updatedAt": now,
                    "cancellationRequested": False,
                }
                atomic_write_json(directory / "job.json", record)
                directory.rename(self.root / request.jobId)
                return record

    def run(self):
        while not self.stop.is_set():
            try:
                self.run_next()
            except Exception:
                # For example a full disk. The queue has to survive it.
                LOGGER.exception("The FreeCAD job queue could not continue; trying again")
                self.stop.wait(5)

    def run_next(self):
        with self.lock:
            self.remove_old_damaged()
            pending = []
            for record in self.records():
                if record["state"] in ACTIVE - {"Queued"}:
                    # No job runs at this point: a restart or a queue error interrupted this one.
                    self.write(record, state="Queued", stage="recovering", progress=0)
                if record["state"] == "Queued":
                    pending.append(record)
                elif (
                    record["state"] not in ACTIVE
                    and (
                        datetime.now(UTC) - datetime.fromisoformat(record["updatedAt"])
                    ).total_seconds()
                    >= self.retention
                ):
                    try:
                        shutil.rmtree(self.root / record["id"])
                    except OSError:
                        LOGGER.warning("Could not reclaim job %s", record["id"], exc_info=True)
        if pending:
            self.process(min(pending, key=lambda record: record["createdAt"]))
        else:
            self.stop.wait(1)

    def edit(self, request: ConversionRequest, workspace: Path, source: Path, report, check):
        """Apply the confirmed plan to a private copy; the edited document is then converted."""
        report("editing", 10, "")
        plan = workspace / "plan.json"
        atomic_write_json(plan, request.editPlan)
        edited = workspace / ALL_OUTPUTS["edited-source"][0]
        self.adapter.execute_plan(
            plan,
            source,
            edited,
            workspace / ALL_OUTPUTS["edit-report"][0],
            timeout_seconds=min(
                1800, max(1, (request.expiresAt - datetime.now(UTC)).total_seconds())
            ),
            cancellation_callback=check,
        )
        if not edited.is_file() or not (workspace / ALL_OUTPUTS["edit-report"][0]).is_file():
            raise RuntimeError("FreeCAD did not produce the edited document and its report")
        # Convert a copy, so the published edited source is byte for byte what FreeCAD saved.
        converted = workspace / "edited" / source.name
        converted.parent.mkdir()
        shutil.copyfile(edited, converted)
        return converted

    def export_extra(
        self,
        label: str,
        roles: list[str],
        request: ConversionRequest,
        source: Path,
        workspace: Path,
        check,
    ) -> str | None:
        """Export files beside the finished model; return the warning if that failed.

        A document can have nothing to export, and then there is no file and no warning.
        """
        files = {role: workspace / OUTPUTS[role][0] for role in roles}
        required = not set(roles).isdisjoint(request.requiredOutputs)
        if roles[0].startswith("mesh-"):
            export, target = self.adapter.export_mesh, list(files.values())
        else:
            export = {
                "step": self.adapter.export_step,
                "drawing-pdf": self.adapter.export_drawing_pdf,
                "size-family": self.adapter.export_sizes,
            }[roles[0]]
            target = files[roles[0]]
        try:
            # The model is finished. Unless this file is required, stop it early enough to
            # publish the model before the job expires.
            remaining = seconds_left(request)
            if not required:
                remaining -= publish_reserve(remaining)
            export(
                source,
                target,
                timeout_seconds=min(1800, max(1, remaining)),
                cancellation_callback=check,
            )
            for role, file in files.items():
                signature = EXTRA_OUTPUTS[role]
                if file.exists():
                    if file.stat().st_size > OUTPUTS[role][2]:
                        raise ValueError(f"FreeCAD {label} exceeds its size limit")
                    with file.open("rb") as stream:
                        if stream.read(len(signature)) != signature:
                            raise ValueError(f"FreeCAD produced an invalid {label}")
                elif role in request.requiredOutputs:
                    raise ValueError(f"FreeCAD {label} is unavailable")
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
            if required:
                raise
            LOGGER.warning("FreeCAD could not export the %s", label, exc_info=True)
            for file in files.values():
                file.unlink(missing_ok=True)
            if isinstance(error, subprocess.TimeoutExpired):
                return f"The {label} took too long and is missing. The model is complete."
            return f"FreeCAD could not export the {label}."
        return None

    def process(self, record: dict):
        request = ConversionRequest.model_validate(record["request"])
        directory = self.root / request.jobId

        def check_interrupted():
            with self.lock:
                current = self.get(request.jobId)
            if current["cancellationRequested"]:
                raise JobInterrupted("Cancelled")
            if expired(request):
                raise JobInterrupted("Expired")
            if self.stop.is_set():
                raise JobInterrupted("Queued")

        def report(stage: str, progress: int, _message: str):
            with self.lock:
                check_interrupted()
                record.update(self.get(request.jobId))
                self.write(
                    record, state="Extracting", stage=stage, progress=min(80, max(10, progress))
                )

        source = None
        try:
            with self.lock:
                check_interrupted()
                self.write(record, state="Reconstructing", stage="reconstructing", progress=5)
            # A process killed during extraction can leave a workspace behind.
            workspace = directory / "workspace"
            if workspace.exists():
                shutil.rmtree(workspace)
            workspace.mkdir()
            source = materialize_source(
                directory / "source",
                workspace / "input",
                request.source.rootPath,
                record["sourceMediaType"],
                check_interrupted,
            )
            preview = workspace / "preview.pfg"
            if request.configuration is not None:
                # Everything below reads this copy, so all outputs show the same configuration.
                report("configuring", 10, "")
                self.adapter.apply_configuration(
                    source,
                    request.configuration.name,
                    timeout_seconds=min(1800, max(1, seconds_left(request))),
                    cancellation_callback=check_interrupted,
                )
            if request.editPlan is not None:
                source = self.edit(request, workspace, source, report, check_interrupted)
            report("extracting", 10, "")
            self.adapter.convert(
                source,
                preview,
                timeout_seconds=min(
                    1800, max(1, (request.expiresAt - datetime.now(UTC)).total_seconds())
                ),
                max_nodes=100_000,
                max_triangles=5_000_000,
                progress_callback=report,
                cancellation_callback=check_interrupted,
            )
            with self.lock:
                check_interrupted()
                self.write(record, state="Validating", stage="validating", progress=85)
            requested = set(request.requiredOutputs) | set(request.preferredOutputs)
            with ZipFile(preview) as package:
                export_preview_members(package, workspace, requested)
                diagnostics_entry = package.getinfo("diagnostics.json")
                if diagnostics_entry.file_size > 8 * 1024**2:
                    raise ValueError("FreeCAD diagnostics exceed their size limit")
                diagnostics = json.loads(package.read(diagnostics_entry))
            warnings = [
                warning["message"]
                for warning in diagnostics.get("warnings", [])
                if warning.get("message", "").strip()
            ]
            metadata = workspace / OUTPUTS["part-metadata"][0]
            for label, group in EXTRA_EXPORTS:
                roles = [role for role in group if role in requested]
                if not roles:
                    continue
                role = roles[0]
                if (
                    role == "drawing-pdf"
                    and role not in request.requiredOutputs
                    and request.documentKind != "drawing"
                    and not may_have_drawing_pages(source)
                ):
                    continue
                if role == "size-family" and role not in request.requiredOutputs and (
                    not has_sizes(metadata)
                    # The file of one size would need the files that the part links to.
                    or sum(1 for _ in (workspace / "input").rglob("*.[fF][cC][sS][tT][dD]")) > 1
                ):
                    continue
                failure = self.export_extra(
                    label, roles, request, source, workspace, check_interrupted
                )
                if failure:
                    warnings.append(failure)
                elif (
                    role == "drawing-pdf"
                    and request.documentKind == "drawing"
                    and not (workspace / OUTPUTS[role][0]).exists()
                ):
                    warnings.append("FreeCAD document contains no exportable drawing pages.")
            outputs = []
            for role, (name, media_type, limit) in ALL_OUTPUTS.items():
                if role in requested:
                    check_interrupted()
                    file = workspace / name
                    if role in EXTRA_OUTPUTS and not file.exists():
                        continue
                    if file.stat().st_size > limit:
                        raise ValueError("FreeCAD output exceeds its size limit")
                    outputs.append(
                        describe_output(
                            request.jobId,
                            role,
                            file,
                            media_type,
                            generator=self.adapter.generator,
                            source_role="PRIMARY",
                        )
                    )
                    os.replace(file, directory / name)
            result = {
                **{
                    key: record["request"][key]
                    for key in (
                        "contractVersion",
                        "jobId",
                        "attempt",
                        "cadSystem",
                        "configuration",
                    )
                },
                "sourceSha256": request.source.sha256,
                "adapterVersion": self.adapter.worker_version,
                "cadVersion": self.adapter.application_version(),
                "status": "partial" if warnings else "complete",
                "warnings": warnings,
                "outputs": outputs,
            }
            validate_result(
                record["request"],
                result,
                allowed_outputs={
                    role: (media_type, limit)
                    for role, (_, media_type, limit) in ALL_OUTPUTS.items()
                },
            )
            with self.lock:
                check_interrupted()
                self.write(
                    record,
                    result=result,
                    state="Partial" if warnings else "ReadyToPublish",
                    stage="complete",
                    progress=100,
                )
        except Exception as error:
            with self.lock:
                if not isinstance(error, JobInterrupted):
                    try:
                        check_interrupted()
                    except JobInterrupted as interruption:
                        error = interruption
                record.update(self.get(request.jobId))
                if isinstance(error, JobInterrupted):
                    self.write(record, state=error.state, stage=error.state.lower())
                else:
                    LOGGER.exception("FreeCAD conversion failed for %s", request.jobId)
                    timed_out = isinstance(error, subprocess.TimeoutExpired)
                    invalid_package = record["state"] == "Reconstructing"
                    editing = record["stage"] == "editing"
                    configuring = record["stage"] == "configuring"
                    message = "FreeCAD could not convert the document. See the worker log."
                    if invalid_package:
                        message = "The FreeCAD dependency package is invalid or exceeds its limits."
                    elif editing and not timed_out:
                        message = native_failure_message(error, "apply the edit")
                    code = "TIMEOUT" if timed_out else "EDIT_FAILED" if editing else (
                        "CONVERSION_FAILED"
                    )
                    if timed_out:
                        message = "FreeCAD did not finish within the time limit."
                    elif source and not editing and not is_fcstd_document(source):
                        code = "INVALID_SOURCE"
                        message = f"{source.name} is not a FreeCAD document, or it is damaged."
                    elif configuring:
                        code = "CONFIGURATION_FAILED"
                        message = native_failure_message(error, "use the configuration")
                    self.write(
                        record,
                        state="Failed",
                        error={
                            "code": code,
                            "message": message,
                            "retryable": timed_out,
                            "stage": record["stage"],
                        },
                    )
        finally:
            shutil.rmtree(directory / "workspace", ignore_errors=True)
            if record["state"] not in ACTIVE:
                (directory / "source").unlink(missing_ok=True)
            if record["state"] not in {"Partial", "ReadyToPublish"}:
                for name, _, _ in ALL_OUTPUTS.values():
                    (directory / name).unlink(missing_ok=True)
