"""Write the CAD-neutral PartMetadata 2.0 document from the raw FreeCAD record.

The raw record is stored next to it with all its evidence. This document holds each fact once, and
leaves out what is not known. This module deliberately does not import FreeCAD, so that it can be
tested without it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from math import isfinite, pi
from typing import Any

SCHEMA = "modelryx.part-metadata"
SCHEMA_VERSION = "2.0"
NATIVE_LIMIT_BYTES = 256 * 1024
QUALITY_STATES = {"complete", "partial", "unavailable", "unsupported", "not_applicable"}
FEATURE_NAMES = (
    "hole",
    "fillet",
    "chamfer",
    "extrusion",
    "revolution",
    "pocket",
    "pattern",
    "thread",
)

FREECAD_REFERENCE_GEOMETRY = {
    "PartDesign::Plane": "plane",
    "PartDesign::Line": "axis",
    "PartDesign::Point": "point",
    "PartDesign::CoordinateSystem": "coordinate_system",
    "PartDesign::ShapeBinder": "shape_binder",
    "PartDesign::SubShapeBinder": "shape_binder",
    "App::Plane": "plane",
    "App::Line": "axis",
    "App::Point": "point",
}

FREECAD_FEATURE_TYPES = {
    **{
        f"PartDesign::{name}": "pattern"
        for name in ("LinearPattern", "PolarPattern", "Mirrored", "MultiTransform", "Scaled")
    },
    **{
        f"PartDesign::{name}": "boss"
        for name in (
            "AdditiveBox",
            "AdditivePrism",
            "AdditiveCylinder",
            "AdditiveCone",
            "AdditiveSphere",
            "AdditiveTorus",
            "AdditiveWedge",
            "AdditiveEllipsoid",
        )
    },
    **{
        f"PartDesign::{name}": "pocket"
        for name in (
            "Pocket",
            "SubtractiveBox",
            "SubtractivePrism",
            "SubtractiveCylinder",
            "SubtractiveCone",
            "SubtractiveSphere",
            "SubtractiveTorus",
            "SubtractiveWedge",
            "SubtractiveEllipsoid",
        )
    },
    **{f"PartDesign::{name}": "loft" for name in ("AdditiveLoft", "SubtractiveLoft")},
    **{
        f"PartDesign::{name}": "sweep"
        for name in ("AdditivePipe", "SubtractivePipe", "AdditiveHelix", "SubtractiveHelix")
    },
    **{
        f"Part::{name}": "boss"
        for name in ("Box", "Cylinder", "Cone", "Sphere", "Torus", "Prism", "Wedge", "Ellipsoid")
    },
    **{f"Part::{name}": "boolean" for name in ("Common", "Fuse", "Cut")},
    "PartDesign::Hole": "hole",
    "PartDesign::Fillet": "fillet",
    "PartDesign::Chamfer": "chamfer",
    "PartDesign::Pad": "extrusion",
    "PartDesign::Revolution": "revolution",
    "PartDesign::Groove": "revolution",
    "PartDesign::Thickness": "shell",
    "PartDesign::Draft": "draft",
    "PartDesign::Boolean": "boolean",
    "Part::Fillet": "fillet",
    "Part::Chamfer": "chamfer",
    "Part::Extrusion": "extrusion",
    "Part::Revolution": "revolution",
    "Part::Loft": "loft",
    "Part::Thickness": "shell",
}


def freecad_reference_geometry_kind(type_id: str) -> str | None:
    """Classify construction/reference objects that are not modeling features."""
    if "Origin" in type_id:
        return "origin"
    return FREECAD_REFERENCE_GEOMETRY.get(type_id)


def normalized_freecad_feature_name(type_id: str, proxy_type: str | None = None) -> str | None:
    """Map a FreeCAD history type to a PartMetadata engineering feature class."""
    if type_id == "Part::FeaturePython" and str(proxy_type or "").casefold() in {
        "array",
        "patharray",
        "pointarray",
    }:
        return "pattern"
    return FREECAD_FEATURE_TYPES.get(type_id)


def normalized_freecad_feature_names(
    type_id: str,
    profile_geometry_types: tuple[str, ...] = (),
    closed_profile_count: int = 0,
    *,
    proxy_type: str | None = None,
    suppressed: bool = False,
) -> list[str]:
    """Map one history operation to the physical features it creates.

    A single circular pocket profile can represent a hole. Multiple wires can
    contain islands, so their circles alone do not establish separate holes.
    """
    if suppressed:
        return []
    feature = normalized_freecad_feature_name(type_id, proxy_type)
    if feature == "hole" and profile_geometry_types:
        circles = sum(
            geometry_type.casefold() in {"part::geomcircle", "part.circle"}
            for geometry_type in profile_geometry_types
        )
        points = sum(
            geometry_type.casefold() in {"part::geompoint", "part.point", "point"}
            for geometry_type in profile_geometry_types
        )
        return ["hole"] * (circles or points or 1)
    if feature != "pocket" or not profile_geometry_types:
        return [feature] if feature else []
    circles = sum(
        geometry_type.casefold() in {"part::geomcircle", "part.circle"}
        for geometry_type in profile_geometry_types
    )
    if circles:
        if len(profile_geometry_types) == 1 and closed_profile_count == 1:
            return ["hole"]
        return ["pocket"]
    if closed_profile_count:
        return ["pocket"] * closed_profile_count
    return ["pocket"]


def freecad_feature_suppressed(properties: Mapping[str, Any]) -> bool | None:
    """Return an explicit native suppression state without inferring it from visibility.

    FreeCAD hides earlier Part Design history objects as part of normal tip rendering, so
    ``Visibility = false`` does not mean that a feature is suppressed. Only a populated,
    boolean suppression property is authoritative enough to affect effective feature counts.
    """
    keyed = {_property_key(str(name)): value for name, value in properties.items()}
    for name in ("suppressed", "issuppressed"):
        value = keyed.get(name)
        if isinstance(value, bool):
            return value
    return None


class PartMetadataNormalizationError(ValueError):
    """Raised when raw extraction data cannot form a valid PartMetadata document."""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    return value


def _numeric(value: Any) -> int | float | None:
    """A number, also when FreeCAD wrote it as text."""
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    return _number(value)


def _measured(value: Any, field: str) -> int | float:
    number = _number(value)
    if number is None or number < 0:
        raise PartMetadataNormalizationError(f"{field} must be a non-negative finite number")
    return number


def _text(value: Any, limit: int = 4000) -> str | None:
    if value is None or isinstance(value, (bool, Mapping, list, tuple)):
        return None
    return str(value).strip()[:limit] or None


def _present(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _filled(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value not in (None, [], {}, "")}


def _properties(values: Any) -> dict[str, Any]:
    """The values that a property may have: text, numbers, yes or no, and lists of one kind."""
    result: dict[str, Any] = {}
    for key, value in _mapping(values).items():
        if isinstance(value, (str, bool)) or _number(value) is not None:
            result[str(key)] = value
        elif isinstance(value, list) and value:
            if all(isinstance(item, str) for item in value) or all(
                _number(item) is not None for item in value
            ):
                result[str(key)] = list(value)
        elif isinstance(value, Mapping) and value:
            result[str(key)] = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return result


# unit as FreeCAD writes it -> (factor, unit of the contract)
_UNITS: dict[str, tuple[float, str]] = {
    "mm": (1, "mm"), "cm": (10, "mm"), "m": (1000, "mm"), "um": (0.001, "mm"),
    "µm": (0.001, "mm"), "in": (25.4, "mm"), '"': (25.4, "mm"), "ft": (304.8, "mm"),
    "'": (304.8, "mm"), "deg": (1, "deg"), "°": (1, "deg"), "rad": (180 / pi, "deg"),
    "kg": (1, "kg"), "g": (0.001, "kg"), "s": (1, "s"), "K": (1, "K"), "N": (1, "N"),
    "mm^2": (1, "mm2"), "mm2": (1, "mm2"), "mm^3": (1, "mm3"), "mm3": (1, "mm3"),
    "kg/m^3": (1, "kg/m3"), "kg/m3": (1, "kg/m3"), "MPa": (1, "MPa"),
}  # fmt: skip


def _measure(raw: Mapping[str, Any], *fields: str) -> dict[str, Any]:
    """The named numbers in a unit of the contract, with the original value when it changed."""
    numbers = {field: _numeric(raw.get(field)) for field in fields}
    spelling = _text(raw.get("unit"), 40)
    if spelling is None:
        return _present(numbers)
    factor, unit = _UNITS.get(spelling, (None, None))
    if factor is None:
        # A value in another unit must not look like a plain number.
        return _present({"source_value": numbers.get("value"), "source_unit": spelling})
    result: dict[str, Any] = {
        name: value if factor == 1 else round(value * factor, 9)
        for name, value in numbers.items()
        if value is not None
    }
    result["unit"] = unit
    if factor != 1 and numbers.get("value") is not None:
        result |= {"source_value": numbers["value"], "source_unit": spelling}
    return result


def _property_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _string_list(value: Any) -> list[str] | None:
    if isinstance(value, str):
        items = [item.strip() for item in value.replace(";", ",").split(",")]
        return [item for item in items if item]
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return [item.strip() for item in value if item.strip()]
    return None


def identity_from_properties(properties: Mapping[str, Any]) -> dict[str, Any]:
    """Map common FreeCAD property aliases into CAD-neutral identity fields."""
    aliases = {
        "display_name": ("displayname", "title"),
        "description": ("description", "desc"),
        "part_number": (
            "partnumber",
            "drawingnumber",
            "partno",
            "partnum",
            "stockcode",
        ),
        "revision": ("revision", "revisionnumber", "rev"),
    }
    keyed = {_property_key(str(name)): value for name, value in properties.items()}
    result: dict[str, Any] = {}
    for field, names in aliases.items():
        value = next((keyed[name] for name in names if keyed.get(name) is not None), None)
        if isinstance(value, str) and value.strip():
            result[field] = value.strip()
    for field, names in {
        "classification": ("classification", "class", "category", "categories"),
        "tags": ("tags", "keywords"),
    }.items():
        value = next((keyed[name] for name in names if keyed.get(name) is not None), None)
        if items := _string_list(value):
            result[field] = items
    return result


_FEATURE_TYPES = {
    "POCKET": ("EXTRUSION", "cut"),
    "REVOLVE": ("REVOLUTION", None),
    "HOLE": ("HOLE", "cut"),
    "BOSS": ("BOSS", "add"),
    "UNKNOWN_FEATURE": ("OTHER", None),
}
_GDT_SYMBOLS = {
    "geometric_tolerance": "GDT",
    "datum_feature": "DATUM",
    "surface_finish": "FINISH",
    "weld_symbol": "WELD",
    "weld_symbol_tile": "WELD",
}
# These capabilities repeat a section. The others say something more.
_CAPABILITY_IS_SECTION = {
    "geometry", "physical_properties", "feature_history", "native_bom", "external_dependencies",
    "assembly_constraints",
}  # fmt: skip
# Facts that have their place in the document, so that the diagnostic data does not repeat them.
_NATIVE_ELSEWHERE = {
    "occurrences", "component_occurrence_ids", "bom_rows", "parameters", "parameter_graph",
    "configurations", "available_model_states", "active_model_state", "sketches",
    "reference_geometry", "assembly_joints", "drawing_sheets", "title_block",
    "extraction_diagnostics",
}  # fmt: skip
_ARRAY_DIAGNOSTICS = {
    "LINK_ARRAY_ELEMENT_ACTIVITY_UNKNOWN", "LINK_ARRAY_EVIDENCE_TRUNCATED",
    "LINK_ARRAY_EXTRACTION_FAILED", "LINK_ARRAY_SUPPRESSED_GEOMETRY_UNVERIFIED",
}  # fmt: skip


class PartMetadataNormalizer:
    """Translate the raw record of one FreeCAD document."""

    def __init__(self, worker: str = "modelryx-freecad-worker", worker_version: str = "unknown"):
        self.worker = worker
        self.worker_version = worker_version

    def normalize(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise PartMetadataNormalizationError("raw metadata must be a mapping")
        name = _text(raw.get("document_label"))
        if name is None:
            raise PartMetadataNormalizationError("document_label is required")
        kind = raw.get("kind", "part")
        if kind not in {"part", "assembly"}:
            raise PartMetadataNormalizationError("kind must be part or assembly")

        native = _mapping(raw.get("native"))
        geometry = _geometry(raw)
        drawings = _drawings(raw)
        if drawings and not geometry and kind == "part":
            kind = "drawing"
        warnings = _warnings(raw)
        graph = _mapping(native.get("parameter_graph"))
        source_document = _mapping(raw.get("source_document"))
        properties = dict(_mapping(raw.get("properties")))
        configurations = _configurations(native, properties)
        title_block = _mapping(native.get("title_block"))
        optional = {
            "configurations": configurations,
            "geometry": geometry,
            "physical": _physical(raw),
            "features": _features(raw),
            "parameters": _parameters(raw),
            "parameter_links": _filled(
                {name: graph.get(name) for name in ("edges", "key_parameters", "cycles")}
            ),
            "sketches": [_filled(row) for row in _rows(native.get("sketches"))],
            "reference_geometry": [_filled(row) for row in _rows(native.get("reference_geometry"))],
            "drawings": drawings,
            "assembly": _assembly(native) if kind == "assembly" else None,
            "properties": _properties(
                {
                    key: value
                    for key, value in properties.items()
                    if key not in title_block or value != title_block[key]
                }
            ),
            "quality": {"sections": _sections(raw, kind, geometry), "warnings": warnings},
            "native": _native(raw, warnings),
        }
        return {
            "schema": SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "source": _present(
                {
                    "system": "freecad",
                    "system_version": _text(raw.get("freecad_version"), 255),
                    "saved_version": _text(source_document.get("authoring_freecad_version"), 255),
                    "worker": self.worker,
                    "worker_version": raw.get("worker_version", self.worker_version),
                    "extracted_at": raw.get("extracted_at")
                    or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
            ),
            "identity": {
                "name": name,
                "kind": kind,
                **identity_from_properties(_mapping(raw.get("properties"))),
            },
            **{key: value for key, value in optional.items() if value},
        }


def _geometry(raw: Mapping[str, Any]) -> dict[str, Any]:
    topology = {
        name: value for name, value in _mapping(raw.get("topology")).items() if value is not None
    }
    # A document without a visible shape has zeros in the raw record.
    if not any(topology.values()):
        return {}
    box = _mapping(raw.get("bounding_box"))
    center = _mapping(raw.get("center"))
    volume = _measured(raw.get("shape_volume"), "shape_volume")
    area = _measured(raw.get("shape_area"), "shape_area")
    return _filled(
        {
            "bounding_box": {
                f"{axis}_mm": _measured(box.get(axis), f"bounding_box.{axis}") for axis in "xyz"
            },
            "center": {
                f"{axis}_mm": center[axis]
                for axis in "xyz"
                if _number(center.get(axis)) is not None
            },
            # Surfaces, wires and meshes have no volume, which is not a volume of zero.
            "volume_mm3": volume if topology.get("solid_count") else None,
            "surface_area_mm2": area or None,
            "topology": topology,
        }
    )


def _physical(raw: Mapping[str, Any]) -> dict[str, Any]:
    physical = _filled(_mapping(raw.get("physical")))
    if "mass_kg" in physical:
        # FreeCAD has no mass of its own: it is the volume times the density of the material.
        physical["mass_source"] = "calculated"
    return physical


def _features(raw: Mapping[str, Any]) -> dict[str, Any]:
    features = _mapping(raw.get("features"))
    if not features:
        return {}
    counts = {
        name: value
        for name in FEATURE_NAMES
        if isinstance(value := _mapping(features.get("summary")).get(f"{name}_count"), int)
        # Nothing in the history is read as a thread, so zero does not mean that there is none.
        and not (name == "thread" and value == 0)
    }
    return {
        "source": features.get("source", "history"),
        **_filled(
            {
                "items": [_feature(row) for row in _rows(features.get("items"))],
                "holes": [_present(row) for row in _rows(features.get("holes"))],
                "counts": counts,
            }
        ),
    }


def _feature(row: Mapping[str, Any]) -> dict[str, Any]:
    raw_type = str(row.get("type") or "UNKNOWN_FEATURE")
    properties = _properties(row.get("properties"))
    native_type = properties.pop("sourceType", None)
    suppressed = properties.pop("suppressed", None)
    kind, operation = _FEATURE_TYPES.get(raw_type, (raw_type, None))
    if native_type == "PartDesign::Pad":
        operation = "add"
    elif native_type == "PartDesign::Groove" or str(native_type).startswith(
        "PartDesign::Subtractive"
    ):
        operation = "cut"
    elif str(native_type).startswith("PartDesign::Additive"):
        operation = "add"
    return _filled(
        {
            "id": _text(row.get("persistent_id"), 2000),
            "name": _text(row.get("name"), 255),
            "type": kind,
            "operation": operation,
            "suppressed": suppressed if isinstance(suppressed, bool) else None,
            "native_type": native_type,
            "properties": properties,
        }
    )


def _parameters(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    result = []
    # The graph gives every parameter the name that its links use. It is unique in the document,
    # which the alias of a cell and the name of a property are not.
    nodes = _rows(_mapping(_mapping(raw.get("native")).get("parameter_graph")).get("nodes"))
    for row in nodes or _rows(raw.get("parameters")):
        name = _text(row.get("id") or row.get("name"), 2000)
        if name is None:
            continue
        label = _text(row.get("display_name"))
        is_user = row.get("is_user")
        value = row.get("value")
        result.append(
            {
                "name": name,
                **_present(
                    {
                        "label": label if label != name else None,
                        **_measure(row, "value"),
                        "text": str(value).lower()
                        if isinstance(value, bool)
                        else _text(value)
                        if isinstance(value, str)
                        else None,
                        "expression": _text(row.get("expression")),
                        "role": None if is_user is None else "user" if is_user else "model",
                        "key": row.get("is_key"),
                        "feature_id": _text(row.get("feature_id")),
                    }
                ),
            }
        )
    return result


def _configurations(native: Mapping[str, Any], properties: dict[str, Any]) -> list[dict[str, Any]]:
    """The choices of the file. Takes the active one out of the properties that repeat it."""
    repeated = _text(properties.pop("configuration", None), 255)
    found = _mapping(native.get("configurations"))
    selectors = [_filled(row) for row in _rows(found.get("selectors"))]
    states = native.get("available_model_states") or []
    rows = []
    if states:
        rows.append(
            {
                "kind": "model_state",
                "active": _text(native.get("active_model_state"), 255),
                "available": list(states),
                "selectors": selectors,
            }
        )
    elif selectors:
        rows.append(
            {
                "kind": "configuration",
                "active": _text(found.get("active"), 255),
                "available": [str(name)[:255] for name in found.get("variants") or []],
                "selectors": selectors,
            }
        )
    elif repeated:
        rows.append({"kind": "configuration", "active": repeated})
    return [_filled(row) for row in rows]


def _drawings(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    native = _mapping(raw.get("native"))
    capabilities = _mapping(_mapping(raw.get("extraction")).get("capabilities"))
    states = {capabilities.get(name) for name in ("drawing_dimensions", "gdt")} - {None}
    result = []
    for row in _rows(raw.get("drawings")):
        entities = [_drawing_entity(value) for value in _rows(row.get("entities"))]
        certain = all(known for _entity, known in entities)
        result.append(
            {
                "id": row["stable_id"],
                **_filled(
                    {
                        "filename": row.get("filename"),
                        "mime_type": row.get("mime_type"),
                        "page_count": row.get("page_count"),
                        "sections": [
                            {
                                "id": section["stable_id"],
                                **{name: section[name] for name in ("kind", "page", "text")},
                            }
                            for section in _rows(row.get("sections"))
                        ],
                        "entities": [entity for entity, _known in entities],
                        "tolerances_complete": certain and states <= {"complete", "not_applicable"},
                    }
                ),
            }
        )
    if result:
        result[0] |= _filled(
            {
                "sheets": [_sheet(row) for row in _rows(native.get("drawing_sheets"))],
                "title_block": {
                    str(key): text
                    for key, value in _mapping(native.get("title_block")).items()
                    if (text := _text(value))
                },
            }
        )
    return result


def _sheet(row: Mapping[str, Any]) -> dict[str, Any]:
    return _present(
        {
            "id": row["stable_id"],
            "name": _text(row.get("name"), 255),
            "page": row.get("page"),
            "width_mm": row.get("width_mm"),
            "height_mm": row.get("height_mm"),
            "view_count": row.get("view_count"),
            "title_block_name": _text(row.get("title_block_name"), 255),
            "model_space": row.get("is_model_space"),
        }
    )


def _drawing_entity(row: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """The entity, and whether its tolerance is certain."""
    kind = str(row["type"])
    symbol = _text(row.get("symbol_kind"), 255)
    certain = True
    if kind == "GDT":
        kind = _GDT_SYMBOLS.get(symbol or "", "OTHER")
        certain = kind != "OTHER"
    elif kind == "ANNOTATION":
        kind = "NOTE"
    limits: dict[str, Any] = {}
    words = None
    tolerance = row.get("tolerance")
    if kind == "DIMENSION" and isinstance(tolerance, Mapping):
        limits, words = _limits(tolerance)
        # A tolerance whose size nobody could read.
        certain = bool(limits or words or tolerance.get("enabled") is not None)
    properties = _properties(row.get("properties"))
    for name, value in _properties(row.get("weld_details")).items():
        properties.setdefault(f"weld_{name}", value)
    extra = {name: row.get(name) for name in ("scale_type", "projection_direction", "rotation_deg")}
    for name, value in _properties(extra).items():
        properties.setdefault(name, value)
    references = [
        {**_present(reference), "target": target}
        for target in ("model", "drawing")
        for reference in _rows(row.get(f"{target}_references"))
    ]
    scale = _numeric(row.get("scale"))
    return _filled(
        {
            "id": str(row["stable_id"]),
            "type": kind,
            "subtype": _text(row.get("dimension_kind") or row.get("view_kind") or symbol, 255),
            "text": _text(row.get("text")),
            **_measure({**row, **limits}, "value", "lower", "upper"),
            "tolerance_text": _text(words, 255),
            "page": row["page"],
            "view": _text(row.get("view"), 255),
            "scale": scale if scale is not None and scale >= 0 else None,
            "item_reference": _text(row.get("item_reference"), 255),
            "references": references,
            "properties": properties,
        }
    ), certain


def _limits(tolerance: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """The limits as numbers, or as words such as "H7" when one of them is no number."""
    if tolerance.get("enabled") is False:
        return {}, None
    upper, lower = _numeric(tolerance.get("upper")), _numeric(tolerance.get("lower"))
    texts = [text for name in ("upper", "lower") if (text := _text(tolerance.get(name)))]
    if any(_numeric(text) is None for text in texts):
        return {}, "/".join(texts)
    if not texts:
        words = _text(tolerance.get("format")) or "with a tolerance"
        return {}, words if tolerance.get("enabled") is True else None
    if upper is not None and (lower is None or tolerance.get("symmetric") is True):
        return {"upper": abs(upper), "lower": -abs(upper)}, None
    return _present({"upper": upper, "lower": lower}), None


def _assembly(native: Mapping[str, Any]) -> dict[str, Any]:
    """The components, and each part once however often it is placed."""
    chosen = set(native.get("component_occurrence_ids") or [])
    occurrences = {
        row["occurrenceId"]: row
        for row in _rows(native.get("occurrences"))
        if row.get("occurrenceId") in chosen
    }
    parents: dict[str, str | None] = {}
    everything = {row.get("occurrenceId"): row for row in _rows(native.get("occurrences"))}
    for identity, row in occurrences.items():
        parent = row.get("parentOccurrenceId")
        # The object of a link array is no component when its elements are.
        while parent is not None and parent not in occurrences:
            parent = _mapping(everything.get(parent)).get("parentOccurrenceId")
        parents[identity] = parent
    top = [identity for identity, parent in parents.items() if parent is None]
    if (
        len(top) == 1
        and top[0] in parents.values()
        and occurrences[top[0]].get("nodeType") == "assembly"
    ):
        # One group that holds everything is the assembly itself, not a component of it.
        del occurrences[top[0]], parents[top[0]]
        parents = {key: None if value == top[0] else value for key, value in parents.items()}
    holders = set(parents.values())

    arrays = {row.get("name") for row in _rows(native.get("link_arrays"))}
    definitions: dict[str, dict[str, Any]] = {}
    ids: dict[str, str] = {}
    components = []
    for identity, row in occurrences.items():
        definition = _definition(row, identity in holders)
        properties = _properties(row.get("properties"))
        facts = json.dumps({k: v for k, v in definition.items() if k != "name"}, sort_keys=True)
        if facts not in ids:
            used = sum(key.split("#")[0] == definition["id"] for key in definitions)
            ids[facts] = definition["id"] + (f"#{used + 1}" if used else "")
            definitions[ids[facts]] = {**definition, "properties": properties}
        else:
            # What differs between two placements is no fact about the part.
            known = definitions[ids[facts]]
            known["properties"] = {
                key: value
                for key, value in known["properties"].items()
                if key in properties and properties[key] == value
            }
        display = _mapping(row.get("display"))
        components.append(
            _present(
                {
                    "id": identity,
                    "parent_id": parents[identity],
                    "definition_id": ids[facts],
                    "name": _text(row.get("name"), 2000) or identity,
                    "transform": row.get("transform"),
                    "suppressed": row.get("suppressed"),
                    "visible": display.get("visible"),
                    "bom": _bom(row, parents[identity], arrays),
                }
            )
        )
    return _filled(
        {
            "definitions": [
                _filled({**row, "id": identity}) for identity, row in definitions.items()
            ],
            "components": components,
            "joints": [_filled(row) for row in _rows(native.get("assembly_joints"))],
        }
    )


def _definition(row: Mapping[str, Any], has_children: bool) -> dict[str, Any]:
    source = _mapping(row.get("source"))
    identity = identity_from_properties(_mapping(row.get("properties")))
    external = source.get("externalDocument") is True
    return _present(
        {
            "id": str(row.get("partId") or row["occurrenceId"]),
            "kind": "assembly" if has_children or row.get("nodeType") == "assembly" else "part",
            "name": _text(source.get("linkedObjectName") or row.get("name"), 255),
            **{key: identity.get(key) for key in ("part_number", "revision", "description")},
            "configuration": _text(row.get("configuration"), 255),
            "material": _text(row.get("material"), 255),
            "document": _text(source.get("linkedDocument")) if external else None,
            "external": external,
            "status": "resolved" if external else None,
        }
    )


def _bom(row: Mapping[str, Any], parent: str | None, arrays: set[Any]) -> dict[str, Any]:
    """How the component finds its line in the managed BOM of this file.

    The BOM of a file has a line for each link to another file, whatever group holds the link. The
    key is the one that the dependency check gives to the same link.
    """
    source = _mapping(row.get("source"))
    name = str(source.get("objectName"))
    # An array whose elements are unknown has a line for each element, and none for itself.
    whole_array = name in arrays and "arrayIndex" not in source
    if (
        whole_array
        or source.get("externalDocument") is not True
        or source.get("typeId") not in {"App::Link", "App::LinkElement"}
    ):
        return {"included": False}
    if source.get("arrayObjectName") == name:
        name = f"{name}_i{source.get('arrayIndex')}"
    key = f"{source.get('document')}::{name}.LinkedObject"
    if len(key) > 255:
        key = f"{key[:236]}::{hashlib.sha256(key.encode()).hexdigest()[:16]}"
    return {"key": key, **({"parent_id": None} if parent is not None else {})}


def _sections(
    raw: Mapping[str, Any], kind: str, geometry: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    extraction = _mapping(raw.get("extraction"))
    states = dict(_mapping(raw.get("quality")))
    if any(state not in QUALITY_STATES for key, state in states.items() if key != "warnings"):
        raise PartMetadataNormalizationError(f"quality must be one of {sorted(QUALITY_STATES)}")
    sections = {
        name: {"status": states[name]}
        for name in ("geometry", "physical", "features", "assembly")
        if name in states
    }
    for name, value in _mapping(extraction.get("sections")).items():
        sections[name] = _present(
            {
                "status": value.get("status"),
                "method": value.get("method"),
                "found": value.get("records_found"),
                "skipped": value.get("records_skipped"),
                "confidence": value.get("confidence"),
            }
        )
    for name, state in _mapping(extraction.get("capabilities")).items():
        if name not in _CAPABILITY_IS_SECTION:
            sections.setdefault(name, {"status": state})
    if kind == "drawing":
        sections["geometry"] = {"status": "not_applicable"}
    sections.setdefault("geometry", {"status": "complete" if geometry else "unavailable"})
    return sections


def _warnings(raw: Mapping[str, Any]) -> list[dict[str, str]]:
    native = _mapping(raw.get("native"))
    warnings = [dict(row) for row in _rows(_mapping(raw.get("quality")).get("warnings"))]
    grouped: dict[tuple[str, str], list[str]] = {}
    for issue in _rows(native.get("extraction_diagnostics")):
        key = (str(issue.get("code")), str(issue.get("section")))
        text = _text(issue.get("message"), 3900) or key[0]
        if text not in grouped.setdefault(key, []):
            grouped[key].append(text)
    for (code, section), texts in grouped.items():
        more = f" ({len(texts) - 1} more like this)" if len(texts) > 1 else ""
        warnings.append({"code": code, "section": section, "text": texts[0] + more})
    if _array_geometry_unverified(native):
        warnings.append(
            {
                "code": "ARRAY_GEOMETRY_UNVERIFIED",
                "section": "geometry",
                "text": "Array geometry or element activity is unverified; combined measurements, "
                "mass and array quantities may include suppressed or uninspected elements.",
            }
        )
    return warnings


def _array_geometry_unverified(native: Mapping[str, Any]) -> bool:
    if any(
        row.get("code") in _ARRAY_DIAGNOSTICS for row in _rows(native.get("extraction_diagnostics"))
    ):
        return True
    return any(
        array.get("status") == "unavailable"
        or array.get("truncated")
        or any(
            _mapping(array.get("suppression_summary")).get(name) != 0
            for name in ("unknown_inspected_count", "uninspected_count")
        )
        for array in _rows(native.get("link_arrays"))
    )


def _native(raw: Mapping[str, Any], warnings: list[dict[str, str]]) -> dict[str, Any]:
    """Diagnostic data that Modelryx does not read. The raw file has everything."""
    native = _filled(
        {
            **{
                key: value
                for key, value in _mapping(raw.get("native")).items()
                if key not in _NATIVE_ELSEWHERE
            },
            "object_count": raw.get("object_count"),
            "source_document": raw.get("source_document"),
        }
    )
    if len(json.dumps(native, ensure_ascii=False).encode()) > NATIVE_LIMIT_BYTES:
        warnings.append(
            {
                "code": "NATIVE_TOO_LARGE",
                "section": "native",
                "text": "The diagnostic data was too large and left out. "
                "The worker's file still has it.",
            }
        )
        return {}
    return native


def normalize_freecad_metadata(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Convenience entry point using the default FreeCAD worker identity."""
    return PartMetadataNormalizer().normalize(raw)
