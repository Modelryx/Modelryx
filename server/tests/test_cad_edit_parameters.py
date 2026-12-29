"""Editable parameters for FreeCAD parts as the real converter reports them."""

import pytest
from modelryx.cad.inspection import inspect_metadata_snapshot
from modelryx.cad.models import CADParameterChangeRequest
from modelryx.cad.plans import describe_change, resolve_parameter_change
from part_metadata_samples import from_v1

SHA = "a" * 64


def plate_metadata(pocket_type: str = "ThroughAll") -> dict:
    """Shape of plate.part-metadata.json from the FreeCAD converter (trimmed)."""
    return {
        "features": {
            "items": [
                {
                    "persistent_id": "Pad",
                    "name": "Pad",
                    "type": "EXTRUSION",
                    "properties": {
                        "Length": "8.0 mm",
                        "Type": "Length",
                        "length_mm": 8.0,
                        "termination": "Length",
                        "sourceType": "PartDesign::Pad",
                        "volumeMm3": 19200.0,
                    },
                },
                {
                    "persistent_id": "Pocket",
                    "name": "Pocket",
                    "type": "POCKET",
                    "properties": {
                        "Type": pocket_type,
                        "depth_mm": 5.0,
                        "termination": pocket_type,
                        "sourceType": "PartDesign::Pocket",
                    },
                },
                {
                    "persistent_id": "HoleSketch",
                    "name": "HoleSketch",
                    "type": "SKETCH",
                    "properties": {"sourceType": "Sketcher::SketchObject"},
                },
            ]
        },
        "native": {
            "sketches": [
                {
                    "name": "HoleSketch",
                    "constraints": [
                        {
                            "index": 0,
                            "type": "Diameter",
                            "name": "HoleDiameter",
                            "driving": True,
                            "active": True,
                            "value": 10.0,
                            "unit": "mm",
                        },
                        {
                            "index": 1,
                            "type": "DistanceX",
                            "driving": True,
                            "active": True,
                            "value": 30.0,
                            "unit": "mm",
                        },
                    ],
                }
            ]
        },
    }


def inspect(metadata: dict):
    return inspect_metadata_snapshot(from_v1(metadata), revision_id="r1", source_sha256=SHA)


def editable(inspection, feature_id: str) -> dict[str, tuple]:
    feature = next(item for item in inspection.features if item.id == feature_id)
    return {p.name: (p.label, p.value, p.unit) for p in feature.parameters if p.editable}


def test_freecad_pad_length_is_editable_by_native_type() -> None:
    inspection = inspect(plate_metadata())

    assert editable(inspection, "Pad") == {"length_mm": ("Length", 8.0, "mm")}
    feature, expected, unit, operation = resolve_parameter_change(
        CADParameterChangeRequest(target_id="Pad", parameter="length_mm", value=12),
        inspection,
    )
    assert (feature, expected, unit, operation) == (
        "EXTRUSION",
        8.0,
        "mm",
        "feature.parameter.set_value",
    )


def test_through_all_pocket_depth_is_not_offered_or_accepted() -> None:
    inspection = inspect(plate_metadata("ThroughAll"))

    assert editable(inspection, "Pocket") == {}
    with pytest.raises(ValueError, match="does not drive Pocket"):
        resolve_parameter_change(
            CADParameterChangeRequest(target_id="Pocket", parameter="depth_mm", value=3),
            inspection,
        )


def test_length_pocket_depth_stays_editable() -> None:
    assert editable(inspect(plate_metadata("Length")), "Pocket") == {
        "depth_mm": ("Depth", 5.0, "mm")
    }


def test_sketch_constraints_carry_their_names_as_labels() -> None:
    assert editable(inspect(plate_metadata()), "HoleSketch") == {
        "Constraints[0]": ("HoleDiameter", 10.0, "mm"),
        "Constraints[1]": ("Horizontal distance #1", 30.0, "mm"),
    }


def test_plan_summary_uses_feature_and_parameter_labels() -> None:
    inspection = inspect(plate_metadata())

    assert (
        describe_change(inspection, "Pad", "length_mm", 8.0, 12.0, "mm")
        == "Change Pad Length from 8 mm to 12 mm"
    )
    assert (
        describe_change(inspection, "HoleSketch", "Constraints[0]", 10.0, 12.5, "mm")
        == "Change HoleSketch HoleDiameter from 10 mm to 12.5 mm"
    )
    assert (
        describe_change(inspection, "document", "material", None, "Steel", None)
        == "Change material from none to Steel"
    )
