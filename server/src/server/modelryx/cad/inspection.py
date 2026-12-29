import math
import re
from collections.abc import Mapping
from typing import Any

from modelryx.cad.models import (
    CADDocumentInspection,
    CADFeature,
    CADGeometryInspection,
    CADParameter,
)
from modelryx.metadata.array_quality import ARRAY_GEOMETRY_WARNING, has_unverified_array_geometry
from modelryx.metadata.reading import title_block as drawing_title_block
from modelryx.metadata.reading import warning_texts

EDITABLE_PARAMETERS = {
    "PAD": {"length_mm", "length"},
    "POCKET": {"depth_mm", "depth", "length_mm", "length"},
    "HOLE": {"diameter_mm", "diameter", "radius_mm", "radius"},
    "FILLET": {"radius_mm", "radius"},
}
# Workers report generic types (a FreeCAD Pad is EXTRUSION); the native type
# decides which parameters the controlled worker can edit.
NATIVE_EDIT_KEYS = {
    "PartDesign::Pad": "PAD",
    "PartDesign::Pocket": "POCKET",
    "PartDesign::Hole": "HOLE",
    "PartDesign::Fillet": "FILLET",
}
LENGTH_PARAMETERS = {"length_mm", "length", "depth_mm", "depth"}
PARAMETER_LABELS = {
    "length_mm": "Length",
    "length": "Length",
    "depth_mm": "Depth",
    "depth": "Depth",
    "diameter_mm": "Diameter",
    "diameter": "Diameter",
    "radius_mm": "Radius",
    "radius": "Radius",
}
CONSTRAINT_LABELS = {
    "Distance": "Distance",
    "DistanceX": "Horizontal distance",
    "DistanceY": "Vertical distance",
    "Radius": "Radius",
    "Diameter": "Diameter",
    "Angle": "Angle",
}


def edit_key(feature_type: str, native_type: str | None) -> str:
    """Key into EDITABLE_PARAMETERS for a feature, preferring its native type."""
    return NATIVE_EDIT_KEYS.get(native_type or "") or feature_type.upper()


def _edit_type(feature: Mapping[str, Any]) -> str:
    """What a plan calls the feature: an extrusion that adds is a pad, one that cuts a pocket."""
    kind = str(feature.get("type") or "OTHER")
    if kind == "EXTRUSION":
        return {"add": "PAD", "cut": "POCKET"}.get(str(feature.get("operation")), kind)
    return kind


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _parameters(feature: Mapping[str, Any]) -> list[CADParameter]:
    raw = _mapping(feature.get("properties"))
    editable_names = set(
        EDITABLE_PARAMETERS.get(edit_key(_edit_type(feature), feature.get("native_type")), set())
    )
    termination = raw.get("termination", raw.get("Type"))
    if termination is not None and str(termination) != "Length":
        # Through all / up to face: the stored length does not drive the shape.
        editable_names -= LENGTH_PARAMETERS
    return [
        CADParameter(
            name=str(name)[:255],
            label=PARAMETER_LABELS.get(str(name)) if str(name) in editable_names else None,
            value=item if isinstance(item, str | int | float | bool) or item is None else str(item),
            unit="deg"
            if "angle" in str(name).casefold()
            else "mm"
            if str(name) in editable_names
            else None,
            editable=(
                str(name) in editable_names
                and isinstance(item, int | float)
                and not isinstance(item, bool)
            ),
        )
        for name, item in sorted(raw.items())[:500]
    ]


def _constraint_label(constraint: Mapping[str, Any]) -> str:
    name = constraint.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()[:255]
    kind = str(constraint.get("type") or "Value")
    kind = CONSTRAINT_LABELS.get(kind, kind)
    return f"{kind} #{constraint.get('index')}"[:255]


def _sketch_parameters(metadata: Mapping[str, Any], name: str) -> list[CADParameter]:
    sketches = [s for s in metadata.get("sketches") or []
                if isinstance(s, Mapping) and s.get("feature_id", s.get("name")) == name]
    if len(sketches) != 1:
        return []
    constraints = sketches[0].get("constraints", [])
    if not isinstance(constraints, list):
        return []
    if sketches[0].get("editing_supported") is False:
        # Native addresses are worker-defined; an ordinal is not an edit target.
        return [
            CADParameter(name=str(c.get("name") or f"Constraints[{c.get('index')}]")[:255],
                         value=float(c["value"]), unit=c["unit"], editable=False,
                         label=_constraint_label(c),
                         native_constraint_type=str(c.get("type") or "Unknown"))
            for c in constraints[:500]
            if isinstance(c, Mapping) and isinstance(c.get("value"), int | float)
            and not isinstance(c["value"], bool) and math.isfinite(c["value"])
            and c.get("unit") in {"mm", "deg"}
        ]
    result = []
    for constraint in constraints:
        if not isinstance(constraint, Mapping):
            continue
        index, value, unit = (
            constraint.get("index"), constraint.get("value"), constraint.get("unit")
        )
        if (not isinstance(index, int) or isinstance(index, bool) or index < 0
                or not isinstance(value, int | float) or isinstance(value, bool)
                or not math.isfinite(value) or unit not in {"mm", "deg"}
                or constraint.get("type") not in {
                    "Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle"
                }
                or constraint.get("driving") is not True or constraint.get("active") is not True
                or constraint.get("expression") is not None
                or constraint.get("expression_status") == "ambiguous"):
            continue
        if unit != ("deg" if constraint["type"] == "Angle" else "mm"):
            continue
        result.append(
            CADParameter(name=f"Constraints[{index}]", value=value, unit=unit,
                         editable=constraint.get("editing_supported") is not False,
                         label=_constraint_label(constraint),
                         native_constraint_type=constraint["type"])
        )
    return result[:500]


PARAMETERS_TARGET = "parameters"
# Title block attributes of a drawing, edited by tag (attribute.set_value).
TITLE_BLOCK_TARGET = "title-block"


def _named_parameters(metadata: Mapping[str, Any]) -> CADFeature | None:
    """Named model/user parameters (Inventor's Parameters dialog) as one addressable target.

    Workers mark each parameter ``editable`` and give its ``value`` in mm or deg; only parameters
    set by a plain number are editable, never relations or tables. A parameter without a unit has
    its value in drawing units.
    """
    parameters = []
    for raw in list(metadata.get("parameters") or [])[:500]:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("name"), str):
            continue
        name, value, unit = raw["name"].strip(), raw.get("value"), raw.get("unit")
        if (
            not isinstance(raw.get("editable"), bool)
            or not name
            or len(name) > 255
            or unit not in {"mm", "deg", None}
            or not isinstance(value, int | float)
            or isinstance(value, bool)
            or not math.isfinite(value)
        ):
            continue
        parameters.append(
            CADParameter(
                name=name,
                label=name,
                value=float(value),
                unit=unit,
                editable=raw.get("editable") is True,
            )
        )
    if not parameters:
        return None
    return CADFeature(
        id=PARAMETERS_TARGET, name="Parameters", type="PARAMETERS", parameters=parameters
    )


def _title_block(metadata: Mapping[str, Any]) -> CADFeature | None:
    """Title block attributes of a drawing: tag -> text."""
    values = drawing_title_block(metadata)
    attributes = [
        CADParameter(name=tag, label=tag, value=text, editable=True)
        for tag, text in list(values.items())[:200]
        if isinstance(tag, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]{1,255}", tag)
        and isinstance(text, str)
        and len(text) <= 255
        and not any(ord(char) < 32 or ord(char) == 127 for char in text)
    ]
    if not attributes:
        return None
    return CADFeature(
        id=TITLE_BLOCK_TARGET, name="Title block", type="TITLE_BLOCK", parameters=attributes
    )


def _material_name(value: Any) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("name")
    return str(value) if value not in {None, ""} else None


def inspect_metadata_snapshot(
    metadata: Mapping[str, Any], *, revision_id: str, source_sha256: str | None
) -> CADDocumentInspection:
    source = _mapping(metadata.get("source"))
    identity = _mapping(metadata.get("identity"))
    geometry = _mapping(metadata.get("geometry"))
    topology = _mapping(geometry.get("topology"))
    bbox = _mapping(geometry.get("bounding_box"))
    uncertain_geometry = has_unverified_array_geometry(metadata)
    feature_section = _mapping(metadata.get("features"))
    # Reserve room for geometry, feature-ID, and mutation-readiness warnings.
    warnings = warning_texts(metadata)[:97]
    if uncertain_geometry:
        warnings.append(ARRAY_GEOMETRY_WARNING)
    features: list[CADFeature] = []
    for raw_value in list(feature_section.get("items", []))[:10_000]:
        raw = _mapping(raw_value)
        persistent_id = raw.get("id")
        if not isinstance(persistent_id, str) or not persistent_id.strip():
            continue
        feature_type = _edit_type(raw)
        features.append(
            CADFeature(
                id=persistent_id,
                name=str(raw["name"]) if raw.get("name") is not None else None,
                type=feature_type,
                parameters=(
                    _sketch_parameters(metadata, persistent_id)
                    if feature_type.upper() == "SKETCH" and metadata.get("sketches")
                    else _parameters(raw)
                ),
                native_type=raw.get("native_type"),
            )
        )
    named = _named_parameters(metadata)
    if named is not None and not any(feature.id == PARAMETERS_TARGET for feature in features):
        features.append(named)
    title_block = _title_block(metadata)
    if title_block is not None and not any(
        feature.id == TITLE_BLOCK_TARGET for feature in features
    ):
        features.append(title_block)
    added = (named is not None) + (title_block is not None)
    if len(features) - added < len(list(feature_section.get("items", []))):
        warnings.append("Features without worker-supplied persistent IDs are not addressable.")
    mutation_ready = source_sha256 is not None
    if mutation_ready:
        warnings.append(
            "Editable targets are restricted to allow-listed parameters from the "
            "verified metadata snapshot."
        )
    else:
        warnings.append(
            "A verified native CAD artifact is required before a CAD session can be created."
        )
    material_value = _mapping(metadata.get("physical")).get("material")
    return CADDocumentInspection(
        worker_id="cad-metadata",
        worker_version=str(source.get("worker_version") or "unknown"),
        cad_system=str(source.get("system") or "Unknown"),
        cad_version=str(source["system_version"]) if source.get("system_version") else None,
        source_revision_id=revision_id,
        source_artifact_sha256=source_sha256,
        document_label=str(identity["display_name"]) if identity.get("display_name") else None,
        features=features,
        geometry=CADGeometryInspection(
            bounding_box_mm={
                key: number
                for key in ("x_mm", "y_mm", "z_mm")
                if not uncertain_geometry and (number := _number(bbox.get(key))) is not None
            },
            volume_mm3=_number(geometry.get("volume_mm3")) if not uncertain_geometry else None,
            surface_area_mm2=(
                _number(geometry.get("surface_area_mm2")) if not uncertain_geometry else None
            ),
            solid_count=int(topology["solid_count"])
            if not uncertain_geometry and isinstance(topology.get("solid_count"), int)
            else None,
        ),
        material=_material_name(material_value),
        mutation_ready=mutation_ready,
        warnings=[str(value)[:1000] for value in warnings],
    )
