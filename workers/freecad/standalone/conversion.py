"""Validate and materialize the standalone FreeCAD conversion inputs."""

import json
import re
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from modelryx_worker_sdk import CONTRACT_VERSION
from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_SOURCE_BYTES = 2 * 1024**3
MAX_MEMBERS = 4096
DOCUMENT_KINDS = ("part", "assembly", "drawing")
OUTPUTS = {
    "modelryx-preview": ("preview.pfg", "application/zip", 1024**3),
    "model-preview": ("model-preview.json", "application/json", 64 * 1024**2),
    "glb": ("model.glb", "model/gltf-binary", 512 * 1024**2),
    "drawing-pdf": ("drawing.pdf", "application/pdf", 50 * 1024**2),
    "step": ("model.step", "model/step", 1024**3),
    # For 3D printing.
    "mesh-stl": ("model.stl", "model/stl", 1024**3),
    "mesh-3mf": ("model.3mf", "model/3mf", 1024**3),
    # Every size of a part with a configuration table: measurements, STEP and FreeCAD files.
    "size-family": ("sizes.zip", "application/zip", 1024**3),
    "part-metadata": ("preview.part-metadata.json", "application/json", 64 * 1024**2),
    "native-snapshot": ("preview.cad-raw-metadata.json", "application/json", 64 * 1024**2),
}
# Controlled edits (CAD editing, server setting MODELRYX_CAD_EDITING_ENABLED): the job applies one
# server-authored plan to the source, then converts the edited document. Only with an edit plan.
EDIT_OUTPUTS = {
    "edited-source": ("edited-source.FCStd", "application/octet-stream", MAX_SOURCE_BYTES),
    "edit-report": ("edit-report.json", "application/json", 8 * 1024**2),
}
ALL_OUTPUTS = {**OUTPUTS, **EDIT_OUTPUTS}
EDIT_PLAN_FIELDS = frozenset(
    {"operation", "target_id", "parameter", "expected_value", "new_value", "source_sha256", "unit"}
)
MAX_EDIT_PLAN_BYTES = 16 * 1024
PACKAGE_TYPES = {"application/zip", "application/octet-stream"}


class RejectedRequest(ValueError):
    """A request that cannot run, with a stable code and a reason that is safe to return."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def logical_parts(path: str) -> list[str]:
    parts = path.split("/")
    if any(
        not part
        or part in {".", ".."}
        or part.endswith((".", " "))
        or PureWindowsPath(part).is_reserved()
        or re.search(r'[\\:<>"|?*\x00-\x1f]', part)
        for part in parts
    ):
        raise ValueError("Unsafe package path")
    return parts


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshotId: UUID
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    size: int = Field(strict=True, gt=0, le=MAX_SOURCE_BYTES)
    rootPath: str

    @field_validator("rootPath")
    @classmethod
    def validate_root(cls, value: str) -> str:
        logical_parts(value)
        if not value.lower().endswith(".fcstd"):
            raise ValueError("The root must be an FCStd document")
        return value


class Configuration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)


class ConversionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contractVersion: str
    jobId: str
    attempt: int = Field(strict=True, gt=0)
    cadSystem: str
    documentKind: str
    source: Source
    configuration: Configuration | None = None
    requiredOutputs: list[str] = Field(min_length=1)
    preferredOutputs: list[str] = Field(default_factory=list)
    expiresAt: datetime
    editPlan: dict[str, Any] | None = None

    def check_profile(self) -> None:
        if str(UUID(self.jobId)) != self.jobId:
            raise ValueError("jobId must be a canonical UUID")
        if self.contractVersion != CONTRACT_VERSION or self.cadSystem != "freecad":
            raise ValueError("Unsupported worker contract or CAD system")
        if self.documentKind not in DOCUMENT_KINDS:
            raise ValueError("Unsupported document kind")
        roles = set(self.requiredOutputs) | set(self.preferredOutputs)
        if not set(self.requiredOutputs).issubset(ALL_OUTPUTS):
            raise ValueError("Unsupported required output role")
        if self.editPlan is None:
            if roles & set(EDIT_OUTPUTS):
                raise ValueError("Edit outputs require an edit plan")
        else:
            if self.documentKind != "part":
                raise ValueError("Only part documents can be edited")
            if self.configuration is not None:
                raise ValueError("An edit cannot choose a configuration")
            if not set(EDIT_OUTPUTS).issubset(self.requiredOutputs):
                raise ValueError("An edit job must require the edited source and its report")
            plan = self.editPlan
            if (
                not set(plan).issubset(EDIT_PLAN_FIELDS)
                or not {"operation", "target_id", "source_sha256"}.issubset(plan)
                or len(json.dumps(plan)) > MAX_EDIT_PLAN_BYTES
            ):
                raise ValueError("Unsupported edit plan")
            if str(plan["source_sha256"]).lower() != self.source.sha256.lower():
                raise ValueError("The edit plan must target the submitted source")
        if self.expiresAt.tzinfo is None:
            raise ValueError("expiresAt must include a timezone")


def copy_source(stream: BinaryIO, output: Path, check_interrupted: Callable[[], None]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as target:
        while chunk := stream.read(1024 * 1024):
            check_interrupted()
            target.write(chunk)


def materialize_source(
    source: Path,
    destination: Path,
    root_path: str,
    media_type: str,
    check_interrupted: Callable[[], None],
) -> Path:
    """Reconstruct an isolated FCStd workspace with case-preserving dependency paths."""
    root = destination.joinpath(*logical_parts(root_path))
    if media_type == "application/octet-stream":
        with source.open("rb") as stream:
            copy_source(stream, root, check_interrupted)
        return root

    with ZipFile(source) as archive:
        entries = archive.infolist()
        if (
            len(entries) > MAX_MEMBERS
            or sum(entry.file_size for entry in entries) > MAX_SOURCE_BYTES
        ):
            raise ValueError("Dependency package exceeds its expansion limits")
        seen: dict[str, str] = {}
        members = []
        for entry in entries:
            name = entry.orig_filename.removesuffix("/") if entry.is_dir() else entry.orig_filename
            parts = logical_parts(name)
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if kind not in {0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG}:
                raise ValueError(
                    "Dependency packages may contain only regular files and directories"
                )
            for index in range(1, len(parts) + 1):
                prefix = "/".join(parts[:index])
                if seen.setdefault(prefix.casefold(), prefix) != prefix:
                    raise ValueError("Dependency package has ambiguous paths")
            if entry.is_dir():
                continue
            if not (name.lower().endswith(".fcstd") or name == "_modelryx/dependency-report.json"):
                raise ValueError("Unsupported file in the FreeCAD dependency package")
            members.append((entry, parts))
        files = {entry.filename for entry, _ in members}
        if len(files) != len(members) or root_path not in files:
            raise ValueError(
                "Dependency package has duplicate files or is missing the declared root"
            )
        for entry, parts in members:
            output = destination.joinpath(*parts)
            with archive.open(entry) as stream:
                copy_source(stream, output, check_interrupted)
    return root


def is_fcstd_document(path: Path) -> bool:
    """Whether the file has the document entry that every FCStd file starts from."""
    try:
        with ZipFile(path) as archive:
            return archive.getinfo("Document.xml").file_size > 0
    except (BadZipFile, KeyError, OSError):
        return False


def expired(request: ConversionRequest) -> bool:
    return request.expiresAt <= datetime.now(UTC)
