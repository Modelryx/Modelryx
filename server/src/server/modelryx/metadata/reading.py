"""One door for every PartMetadata document: what comes in, and what the rest of Modelryx reads.

Workers may send 1.0 or 2.x. Inside, there is only 2.0.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from modelryx.metadata.engineering_validator import (
    validate_engineering_metadata,
    validate_v1_engineering_metadata,
)
from modelryx.metadata.upgrade import upgrade_part_metadata
from modelryx.metadata.validator import validate_part_metadata
from modelryx.metadata.version2 import validate_part_metadata_v2

# Notes on how a document was read. They are no problem of the CAD file, so nobody has to act.
READING_NOTES = {
    "ARRAY_GEOMETRY_UNVERIFIED", "NATIVE_TOO_LARGE", "PLACEMENT_UNKNOWN", "UNKNOWN_FIELD",
}  # fmt: skip


def accept_part_metadata(metadata: Any) -> dict[str, Any]:
    """The 2.0 form of what a worker sent. Raises ValueError when it breaks its contract."""
    version = metadata.get("schema_version") if isinstance(metadata, Mapping) else None
    if not str(version).startswith("2."):
        validate_part_metadata(metadata)
        validate_v1_engineering_metadata(metadata)
        metadata = upgrade_part_metadata(metadata)
    result = validate_part_metadata_v2(metadata)
    return validate_engineering_metadata(result)


def stored_part_metadata(value: Any) -> dict[str, Any]:
    """The 2.0 form of a document that Modelryx keeps, such as a file from before 2.0.

    A document that cannot be read counts as missing.
    """
    if not isinstance(value, Mapping):
        return {}
    version = str(value.get("schema_version"))
    if version.startswith("2."):
        return dict(value)
    if version != "1.0":
        return {}
    try:
        return accept_part_metadata(value)
    except ValueError:
        return {}


def section_status(metadata: Mapping[str, Any], section: str) -> str | None:
    """How complete a section is: complete, partial, unavailable, unsupported, not_applicable."""
    quality = metadata.get("quality")
    sections = quality.get("sections") if isinstance(quality, Mapping) else None
    row = sections.get(section) if isinstance(sections, Mapping) else None
    return row.get("status") if isinstance(row, Mapping) else None


def section_states(metadata: Mapping[str, Any]) -> dict[str, str]:
    quality = metadata.get("quality")
    sections = quality.get("sections") if isinstance(quality, Mapping) else None
    return {
        name: row["status"]
        for name, row in (sections if isinstance(sections, Mapping) else {}).items()
        if isinstance(row, Mapping) and row.get("status")
    }


def warning_texts(metadata: Mapping[str, Any]) -> list[str]:
    """The warnings about the CAD file, as text for people."""
    quality = metadata.get("quality")
    rows = quality.get("warnings") if isinstance(quality, Mapping) else None
    return [
        str(row["text"])
        for row in rows or []
        if isinstance(row, Mapping) and row.get("text") and row.get("code") not in READING_NOTES
    ]


def has_warning(metadata: Mapping[str, Any], code: str) -> bool:
    quality = metadata.get("quality")
    rows = quality.get("warnings") if isinstance(quality, Mapping) else None
    return any(isinstance(row, Mapping) and row.get("code") == code for row in rows or [])


def warning_text(metadata: Mapping[str, Any], code: str) -> str | None:
    """The text of the last warning with this code."""
    quality = metadata.get("quality")
    rows = quality.get("warnings") if isinstance(quality, Mapping) else None
    for row in reversed(rows or []):
        if isinstance(row, Mapping) and row.get("code") == code and row.get("text"):
            return str(row["text"])
    return None


def active_configuration(metadata: Mapping[str, Any], *kinds: str) -> str | None:
    """The active choice of the first of these kinds, such as the model state."""
    rows = [row for row in metadata.get("configurations") or [] if isinstance(row, Mapping)]
    for kind in kinds:
        for row in rows:
            if row.get("kind") == kind and row.get("active"):
                return str(row["active"])
    return None


def drawing_sheets(metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        sheet
        for drawing in metadata.get("drawings") or []
        if isinstance(drawing, Mapping)
        for sheet in drawing.get("sheets") or []
        if isinstance(sheet, dict)
    ]


def title_block(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """The title block of the first drawing that has one."""
    return next(
        (
            dict(drawing["title_block"])
            for drawing in metadata.get("drawings") or []
            if isinstance(drawing, Mapping) and drawing.get("title_block")
        ),
        {},
    )


def assembly_rows(metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each component with the facts of its definition, for lists that show both."""
    assembly = metadata.get("assembly")
    if not isinstance(assembly, Mapping):
        return []
    definitions = {
        row.get("id"): row for row in assembly.get("definitions") or [] if isinstance(row, Mapping)
    }
    facts = (
        "part_number", "revision", "description", "configuration", "material", "mass_kg",
        "document", "status",
    )  # fmt: skip
    return [
        {
            **{
                key: value
                for key in facts
                if (value := definitions.get(row.get("definition_id"), {}).get(key)) is not None
            },
            **row,
        }
        for row in assembly.get("components") or []
        if isinstance(row, Mapping)
    ]
