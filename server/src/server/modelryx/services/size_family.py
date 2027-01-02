"""The sizes of a part with a configuration table: the package that a CAD worker makes of them.

The package is a ZIP file with ``sizes.json`` and up to two files for each size: a STEP file and the
native file switched to that size. The worker is another program, so nothing in the package is
trusted: every name, number and checksum is checked before the table is stored.
"""

import hashlib
import json
import math
import re
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.models import ArtifactFile, Item, Revision, RevisionRelationship
from modelryx.services.artifact_content import current_artifact_files

PACKAGE = "sizes.zip"
MANIFEST = "sizes.json"
# In Revision.derived_metadata_json.
KEY = "sizeFamily"
# In StagingSession.result_json: the Item and size that an upload is made from.
UPLOAD_KEY = "size_of"
RELATIONSHIP = "REFERENCE"
NOTE = "Size: "
MAX_NAME = 1000
MAX_SIZES = 100
MAX_PARAMETERS = 50
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
ROLES = {"step", "source"}
_ENTRY = re.compile(r"[\w+-][\w.+-]{0,119}")


def _text(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise RuntimeError(f"The CAD worker returned a list of sizes with an invalid {label}")
    return value


def _number(value: Any, label: str) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise RuntimeError(f"The CAD worker returned a list of sizes with an invalid {label}")
    return value


def _files(value: Any, archive: zipfile.ZipFile, used: set[str]) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict) or not set(value) <= ROLES:
        raise RuntimeError("The CAD worker returned a list of sizes with invalid files")
    files = {}
    for role, record in value.items():
        path = record.get("path") if isinstance(record, dict) else None
        if not isinstance(path, str) or not _ENTRY.fullmatch(path) or path in used:
            raise RuntimeError("The CAD worker returned a list of sizes with an unsafe file name")
        used.add(path)
        try:
            entry = archive.getinfo(path)
        except KeyError as exc:
            raise RuntimeError(f"The file {path} of a size is missing") from exc
        digest = hashlib.sha256()
        with archive.open(entry) as stream:
            while chunk := stream.read(CHUNK_BYTES):
                digest.update(chunk)
        if (
            entry.file_size <= 0
            or record.get("byte_size") != entry.file_size
            or record.get("sha256") != digest.hexdigest()
        ):
            raise RuntimeError(f"The file {path} of a size is damaged")
        files[role] = {"path": path, "byte_size": entry.file_size, "sha256": digest.hexdigest()}
    return files


def _size(value: Any, names: list[str], archive: zipfile.ZipFile, used: set[str]) -> dict:
    if not isinstance(value, dict):
        raise RuntimeError("The CAD worker returned an invalid size")
    parameters = value.get("parameters")
    if not isinstance(parameters, dict) or not set(parameters) <= set(names):
        raise RuntimeError("The CAD worker returned a size with invalid parameters")
    overall = value.get("overall_mm")
    if overall is not None and (not isinstance(overall, list) or len(overall) != 3):
        raise RuntimeError("The CAD worker returned a size with invalid measurements")
    error, material = value.get("error"), value.get("material")
    return {
        "name": _text(value.get("name"), "name", MAX_NAME),
        "error": None if error is None else _text(error, "message", 500),
        "parameters": {
            name: _text(text, "parameter", 100) for name, text in parameters.items() if text != ""
        },
        "files": _files(value.get("files"), archive, used),
        "overall_mm": overall and [_number(length, "measurement") for length in overall],
        "volume_mm3": _number(value.get("volume_mm3"), "volume"),
        "mass_kg": _number(value.get("mass_kg"), "weight"),
        "material": _text(material, "material", 500) if material else None,
    }


def read_size_family(path: Path, max_bytes: int) -> dict[str, Any]:
    """The checked table of sizes in a package from a CAD worker."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(entries) > MAX_SIZES * len(ROLES) + 1 or len(set(names)) != len(names):
                raise RuntimeError("The CAD worker returned a list of sizes with too many files")
            if sum(entry.file_size for entry in entries) > max_bytes:
                raise RuntimeError("The files of the sizes exceed the configured size limit")
            if MANIFEST not in names or archive.getinfo(MANIFEST).file_size > MAX_MANIFEST_BYTES:
                raise RuntimeError("The CAD worker returned files of sizes without their list")
            manifest = json.loads(archive.read(MANIFEST))
            if not isinstance(manifest, dict) or manifest.get("schemaVersion") != 1:
                raise RuntimeError("The CAD worker returned an unknown list of sizes")
            sizes, parameters = manifest.get("sizes"), manifest.get("parameters")
            if (
                not isinstance(sizes, list)
                or not 1 <= len(sizes) <= MAX_SIZES
                or not isinstance(parameters, list)
                or len(parameters) > MAX_PARAMETERS
            ):
                raise RuntimeError("The CAD worker returned an invalid list of sizes")
            parameters = [_text(name, "parameter name", MAX_NAME) for name in parameters]
            used = {MANIFEST}
            table = [_size(size, parameters, archive, used) for size in sizes]
            if len({size["name"] for size in table}) != len(table) or used != set(names):
                raise RuntimeError("The CAD worker returned an ambiguous list of sizes")
            total, active = manifest.get("total"), manifest.get("active")
            not_saved = manifest.get("notSaved")
            if type(total) is not int or total < len(table):
                raise RuntimeError("The CAD worker returned an invalid number of sizes")
            return {
                "active": None if active is None else _text(active, "name", MAX_NAME),
                "total": total,
                "parameters": parameters,
                "not_saved": None if not_saved is None else _text(not_saved, "message", 500),
                "sizes": table,
            }
    except (zipfile.BadZipFile, UnicodeError, ValueError, NotImplementedError) as exc:
        raise RuntimeError("The CAD worker returned a damaged list of sizes") from exc


def searchable(derived: dict | None) -> dict | None:
    """What search reads. The values of the other sizes would answer for this one."""
    if not isinstance(derived, dict):
        return derived
    return {key: value for key, value in derived.items() if key != KEY}


def size_family(revision: Revision | None) -> dict[str, Any] | None:
    value = (revision.derived_metadata_json or {}).get(KEY) if revision is not None else None
    return value if isinstance(value, dict) else None


def package_file(db: Session, revision_id: uuid.UUID) -> ArtifactFile | None:
    return next(
        (
            file
            for file in current_artifact_files(db, revision_id)
            if file.kind == "BUNDLE" and file.original_filename == PACKAGE
        ),
        None,
    )


def read_entry(path: Path, entry: str) -> Iterator[bytes]:
    with zipfile.ZipFile(path) as archive, archive.open(entry) as stream:
        while chunk := stream.read(CHUNK_BYTES):
            yield chunk


def is_size_link(relationship_type: str, note: str | None) -> bool:
    """Whether a relationship says that an Item was made from a size. Only Modelryx makes these."""
    return relationship_type == RELATIONSHIP and (note or "").startswith(NOTE)


def _size_links(item_id: uuid.UUID):
    """The Items that were made from the sizes of an Item, with the name of each size."""
    return (
        select(Item, RevisionRelationship.note)
        .join(Revision, Revision.part_id == Item.id)
        .join(RevisionRelationship, RevisionRelationship.source_revision_id == Revision.id)
        .where(
            RevisionRelationship.target_item_id == item_id,
            RevisionRelationship.relationship_type == RELATIONSHIP,
            RevisionRelationship.note.startswith(NOTE, autoescape=True),
            Item.status == "ACTIVE",
        )
        .order_by(RevisionRelationship.created_at.desc())
    )


def family_item(db: Session, item: Item) -> Item:
    """The Item that the sizes belong to: the one that ``item`` was made from, or itself."""
    root = db.scalar(
        select(Item)
        .join(RevisionRelationship, RevisionRelationship.target_item_id == Item.id)
        .join(Revision, Revision.id == RevisionRelationship.source_revision_id)
        .where(
            Revision.part_id == item.id,
            RevisionRelationship.relationship_type == RELATIONSHIP,
            RevisionRelationship.note.startswith(NOTE, autoescape=True),
            Item.status == "ACTIVE",
        )
        .order_by(RevisionRelationship.created_at)
        .limit(1)
    )
    return root or item


def items_of_sizes(db: Session, root: Item) -> dict[str, Item]:
    """The Item of each size that has one. The family's own Item is its active size."""
    current = db.get(Revision, root.current_revision_id) if root.current_revision_id else None
    active = (size_family(current) or {}).get("active")
    linked = {active: root} if active else {}
    for item, note in db.execute(_size_links(root.id)):
        linked[note.removeprefix(NOTE)] = item
    return linked


def record_size_link(db: Session, origin: Any, revision: Revision, actor_id: uuid.UUID) -> None:
    """Remember which size a new Item is. ``origin`` is what the upload was opened with."""
    if not isinstance(origin, dict):
        return
    root = db.get(Item, uuid.UUID(origin["item_id"]))
    if root is None:
        return
    # Only the Item is named: a link to its revision would keep that from being deleted.
    db.add(
        RevisionRelationship(
            source_revision_id=revision.id,
            target_item_id=root.id,
            relationship_type=RELATIONSHIP,
            note=f"{NOTE}{origin['size']}",
            created_by=actor_id,
        )
    )
