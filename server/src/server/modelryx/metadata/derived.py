"""Server-owned deterministic fields derived from normalized PartMetadata."""

from __future__ import annotations

from collections import Counter
from typing import Any

from modelryx.metadata.reading import section_states

# Feature types of 2.0 -> the counter that searches use.
_COUNTED_TYPES = {
    "HOLE": "hole", "FILLET": "fillet", "CHAMFER": "chamfer", "EXTRUSION": "extrusion",
    "REVOLUTION": "revolution", "PATTERN": "pattern", "THREAD": "thread",
}  # fmt: skip


def tolerance_count(metadata: dict[str, Any]) -> int | None:
    """The number of tolerances on the drawings, or None when some of them may be missing."""
    drawings = [row for row in metadata.get("drawings") or [] if isinstance(row, dict)]
    if section_states(metadata).get("related_drawings") == "partial":
        return None
    if not drawings or any(row.get("tolerances_complete") is not True for row in drawings):
        return None
    return sum(
        is_toleranced(entity)
        for drawing in drawings
        for entity in drawing.get("entities") or []
        if isinstance(entity, dict)
    )


def is_toleranced(entity: dict[str, Any]) -> bool:
    if entity.get("type") == "GDT":
        return True
    names = ("lower", "upper", "minimum", "maximum", "fit", "tolerance_text")
    return entity.get("type") == "DIMENSION" and any(
        entity.get(name) not in (None, "") for name in names
    )


def feature_counts(metadata: dict[str, Any]) -> dict[str, int]:
    """How many features of each kind there are. A missing count is unknown and not zero."""
    features = metadata.get("features") or {}
    counts: Counter[str] = Counter()
    for item in features.get("items") or []:
        if not isinstance(item, dict) or item.get("suppressed") is True:
            continue
        kind, operation = item.get("type"), item.get("operation")
        # A cut extrusion is what people call a pocket.
        name = "pocket" if (kind, operation) == ("EXTRUSION", "cut") else _COUNTED_TYPES.get(kind)
        if name:
            counts[name] += 1
    holes = sum(row.get("count", 1) for row in features.get("holes") or [] if isinstance(row, dict))
    if holes:
        counts["hole"] = holes
    # Some workers count more exactly than one for each item.
    return {**counts, **(features.get("counts") or {})}


def assembly_counts(metadata: dict[str, Any]) -> dict[str, int]:
    """Components that are not suppressed, with their quantities, and the parts they are."""
    assembly = metadata.get("assembly") or {}
    components = [
        row
        for row in assembly.get("components") or []
        if isinstance(row, dict) and row.get("suppressed") is not True
    ]
    if metadata["identity"]["kind"] != "assembly" or not components:
        return {}
    used = {row.get("definition_id") for row in components}
    kinds = [row.get("kind") for row in assembly.get("definitions") or [] if row.get("id") in used]
    return {
        "instance_count": sum(
            row.get("bom", {}).get("quantity", 1) for row in components
        ),
        "unique_component_count": len(used),
        "subassembly_count": kinds.count("assembly"),
    }


def _geometry(metadata: dict[str, Any], states: dict[str, str]) -> dict[str, Any]:
    geometry = metadata.get("geometry")
    if not geometry:
        return {}
    box = geometry["bounding_box"]
    dimensions = [box["x_mm"], box["y_mm"], box["z_mm"]]
    shortest, middle, longest = sorted_dimensions = sorted(dimensions)
    bounding_volume = dimensions[0] * dimensions[1] * dimensions[2]
    volume = geometry.get("volume_mm3")
    fill_ratio = volume / bounding_volume if volume is not None and bounding_volume > 0 else None
    derived: dict[str, Any] = {
        "bbox_sorted_mm": sorted_dimensions,
        "bbox_min_mm": shortest,
        "bbox_mid_mm": middle,
        "bbox_max_mm": longest,
        "bounding_box_volume_mm3": bounding_volume,
        "fill_ratio": fill_ratio,
        "aspect_xy": dimensions[0] / dimensions[1] if dimensions[1] > 0 else None,
        "aspect_yz": dimensions[1] / dimensions[2] if dimensions[2] > 0 else None,
        "aspect_xz": dimensions[0] / dimensions[2] if dimensions[2] > 0 else None,
    }
    if states.get("geometry") == "complete" and middle > 0:
        if shortest / longest <= 0.1:
            geometry_class = "sheet_like"
        elif middle / longest <= 0.25:
            geometry_class = "slender"
        elif fill_ratio is not None and fill_ratio >= 0.75:
            geometry_class = "prismatic"
        else:
            geometry_class = "complex"
        derived["geometry_classification"] = {
            "value": geometry_class,
            "method": "bounding_box_and_fill_ratio",
            "confidence": 0.65,
            "inferred": True,
        }
        derived["principal_dimensions_mm"] = sorted_dimensions
    return derived


def build_derived_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    states = section_states(metadata)
    derived = _geometry(metadata, states)
    physical = metadata.get("physical") or {}
    material = (physical.get("material") or {}).get("name")
    if material:
        derived["material_search"] = " ".join(str(material).split()).casefold()[:255]
    if physical.get("density_kg_m3") is not None:
        derived["density_kg_m3"] = physical["density_kg_m3"]
    holes = (metadata.get("features") or {}).get("holes") or []
    derived["hole_diameters_mm"] = sorted({float(hole["diameter_mm"]) for hole in holes})
    derived["feature_counts"] = feature_counts(metadata)
    drawings = metadata.get("drawings") or []
    derived["drawing_count"] = len(drawings)
    derived["drawing_entity_count"] = sum(len(row.get("entities") or []) for row in drawings)
    derived["tolerance_count"] = tolerance_count(metadata)
    derived |= assembly_counts(metadata)
    derived["quality_search"] = states
    return derived
