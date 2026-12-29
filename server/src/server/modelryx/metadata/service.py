"""Orchestration for validating and persisting revision-owned engineering metadata."""

from __future__ import annotations

import copy
import math
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from modelryx.metadata.derived import build_derived_metadata
from modelryx.metadata.reading import (
    accept_part_metadata,
    section_status,
    title_block,
    warning_texts,
)
from modelryx.models import (
    ArtifactFile,
    Item,
    MetadataExtraction,
    Revision,
    RevisionContentSnapshot,
)

# Property names that CAD files use for the same manufacturing fact, in small letters and digits.
_MANUFACTURING_ALIASES = {
    "process": ("manufacturingprocess", "process"),
    "stock_form": ("stockform", "stocktype"),
    "heat_treatment": ("heattreatment", "treatment", "thermaltreatment"),
    "surface_treatment": ("surfacetreatment", "coating"),
    "surface_roughness_ra_um": ("surfaceroughnessraum", "roughnessra"),
    "finish": ("finish", "surfacefinish", "coating"),
    "supplier": ("supplier", "vendor"),
    "manufacturer": ("manufacturer",),
}


def canonicalize_item_kind(metadata: dict, part_type: str) -> dict:
    """Make the managed PLM Item type authoritative over CAD geometry heuristics.

    A drawing stays a drawing, because it says what the file is and not what the Item is.
    """
    canonical = copy.deepcopy(metadata)
    kind = "assembly" if part_type == "ASSEMBLY" else "part"
    if canonical["identity"]["kind"] != "drawing" or kind == "assembly":
        canonical["identity"]["kind"] = kind
    if kind == "part":
        canonical["quality"]["sections"]["assembly"] = {"status": "not_applicable"}
    return canonical


def add_drawing_identity_warnings(metadata: dict, item: Item, revision: Revision) -> dict:
    """Record title-block completeness and consistency with the managed revision."""
    if not title_block(metadata):
        return metadata
    canonical = copy.deepcopy(metadata)
    identity = canonical["identity"]
    warnings = canonical["quality"]["warnings"]

    def check(label: str, drawing_value: object, managed: object, name: str) -> None:
        if not drawing_value:
            code = "TITLE_BLOCK_INCOMPLETE"
            text = f"Drawing title block does not provide a mapped {label}."
        elif managed and str(drawing_value).strip().casefold() != str(managed).strip().casefold():
            code = "TITLE_BLOCK_MISMATCH"
            text = (
                f"Drawing title-block {label} '{drawing_value}' does not match "
                f"Modelryx {name} '{managed}'."
            )
        else:
            return
        if all(row["text"] != text for row in warnings):
            warnings.append({"code": code, "section": "drawings", "text": text})

    number, code = getattr(item, "part_number", None), getattr(revision, "revision_code", None)
    check("part number", identity.get("part_number"), number, "item")
    check("revision", identity.get("revision"), code, "revision")
    return canonical


def fill_manufacturing(metadata: dict) -> dict:
    """Take manufacturing facts from the properties of the CAD file, where the worker sent none."""
    keyed: dict[str, Any] = {}
    for source in (metadata.get("properties", {}), title_block(metadata)):
        for key, value in source.items():
            name = "".join(character for character in key.casefold() if character.isalnum())
            keyed.setdefault(name, value)
    manufacturing = dict(metadata.get("manufacturing", {}))
    for target, aliases in _MANUFACTURING_ALIASES.items():
        if manufacturing.get(target) not in (None, ""):
            continue
        convert = _roughness if target == "surface_roughness_ra_um" else _manufacturing_text
        value = next(
            (found for name in aliases if (found := convert(keyed.get(name))) is not None), None
        )
        if value is not None:
            manufacturing[target] = value
    return {**metadata, "manufacturing": manufacturing} if manufacturing else metadata


def _manufacturing_text(value: object) -> str | None:
    """A CAD property may hold a number where the contract wants text, such as a vendor code."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer():
            value = int(value)
    return str(value).strip() or None


def _roughness(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def extraction_values(metadata: dict, derived: dict) -> dict[str, Any]:
    """The columns of MetadataExtraction that searches use. 0 stands for "not measured"."""
    geometry = metadata.get("geometry", {})
    box = geometry.get("bounding_box", {})
    topology = geometry.get("topology", {})
    physical = metadata.get("physical", {})
    counts = derived["feature_counts"]
    diameters = derived["hole_diameters_mm"]
    return {
        "schema_version": metadata["schema_version"],
        "metadata_json": metadata,
        "derived_json": derived,
        "material": derived.get("material_search"),
        **{f"bbox_{axis}": box.get(axis, 0) for axis in ("x_mm", "y_mm", "z_mm")},
        **{key: derived.get(key, 0) for key in ("bbox_min_mm", "bbox_mid_mm", "bbox_max_mm")},
        "volume_mm3": geometry.get("volume_mm3", 0),
        "surface_area_mm2": geometry.get("surface_area_mm2", 0),
        "mass_kg": physical.get("mass_kg"),
        "density_kg_m3": physical.get("density_kg_m3"),
        "hole_diameter_min_mm": min(diameters) if diameters else None,
        "hole_diameter_max_mm": max(diameters) if diameters else None,
        "drawing_count": derived["drawing_count"],
        "tolerance_count": derived["tolerance_count"],
        "instance_count": derived.get("instance_count"),
        **{key: topology.get(key) for key in ("solid_count", "face_count", "edge_count")},
        **{
            f"{name}_count": counts.get(name)
            for name in (
                "hole", "fillet", "chamfer", "extrusion", "revolution", "pocket", "pattern",
                "thread",
            )
        },
        "warnings_json": warning_texts(metadata),
    }  # fmt: skip


class MetadataService:
    """Own the CAD-neutral metadata ingestion workflow."""

    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def status_for(metadata: dict) -> str:
        geometry = section_status(metadata, "geometry")
        is_assembly = metadata["identity"]["kind"] == "assembly"
        if (
            is_assembly
            and metadata.get("assembly", {}).get("components")
            and geometry in {"partial", "unavailable"}
        ):
            # Native occurrence/BOM evidence remains usable without aggregate assembly geometry.
            return "PARTIAL"
        if geometry != "complete" and not (
            geometry == "not_applicable" and metadata.get("drawings")
        ):
            return "INVALID"
        relevant = [section_status(metadata, name) for name in ("physical", "features")]
        if (state := section_status(metadata, "metadata")) is not None:
            relevant.append(state)
        if is_assembly:
            relevant.append(section_status(metadata, "assembly"))
        complete = all(value in {"complete", "not_applicable"} for value in relevant)
        return "READY" if complete else "PARTIAL"

    def ingest(
        self,
        *,
        revision: Revision,
        snapshot: RevisionContentSnapshot | None = None,
        raw_artifact: ArtifactFile,
        metadata: dict,
    ) -> MetadataExtraction:
        """Validate and append one immutable extraction, then update current status."""
        # Reject malformed worker output before performing any persistence lookup.
        # This also keeps the validator usable with detached/test revision values.
        metadata = accept_part_metadata(metadata)
        part_id = getattr(revision, "part_id", None)
        item = self.db.get(Item, part_id) if part_id is not None else None
        if item is not None:
            metadata = canonicalize_item_kind(metadata, item.part_type)
            metadata = add_drawing_identity_warnings(metadata, item, revision)
        metadata = accept_part_metadata(fill_manufacturing(metadata))
        if isinstance(getattr(revision, "derived_metadata_json", None), dict) and (
            "partMetadata" in revision.derived_metadata_json
        ):
            revision.derived_metadata_json["partMetadata"] = metadata
        source = metadata["source"]
        status = self.status_for(metadata)
        kind = metadata["identity"]["kind"]
        extraction = MetadataExtraction(
            id=uuid.uuid4(),
            revision_id=revision.id,
            snapshot_id=snapshot.id if snapshot is not None else None,
            raw_artifact_id=raw_artifact.id,
            worker_type=source["worker"],
            worker_version=source["worker_version"],
            source_system=source["system"],
            source_system_version=source.get("system_version"),
            status=status,
            extracted_at=datetime.fromisoformat(source["extracted_at"].replace("Z", "+00:00")),
            kind="part" if kind == "drawing" and item is not None else kind,
            errors_json=[],
            **extraction_values(metadata, build_derived_metadata(metadata)),
        )
        self.db.add(extraction)
        # ``revisions.current_metadata_extraction_id`` is a circular foreign key
        # declared with ``use_alter=True``. Persist the extraction first so unit-of-work
        # ordering cannot depend on the order in which model modules were imported.
        self.db.flush()
        revision.metadata_status = status
        revision.current_metadata_extraction_id = extraction.id
        return extraction
