from copy import deepcopy

from modelryx.metadata import compare_part_metadata
from test_metadata_schema import current_metadata


def test_equivalent_cross_format_geometry_passes_phase0_tolerances() -> None:
    freecad = current_metadata()
    step = deepcopy(freecad)
    step["source"]["system"] = "step"
    step["geometry"]["bounding_box"]["x_mm"] += 0.009
    step["geometry"]["volume_mm3"] *= 1.0009
    step["geometry"]["surface_area_mm2"] *= 0.9991
    step["quality"]["sections"]["features"] = {"status": "unsupported"}
    step.pop("features", None)
    assert compare_part_metadata(freecad, step) == []


def test_reports_geometry_outside_tolerance_with_field_paths() -> None:
    freecad = current_metadata()
    step = deepcopy(freecad)
    step["geometry"]["bounding_box"]["z_mm"] += 0.02
    step["geometry"]["volume_mm3"] *= 1.002
    step["geometry"]["topology"]["solid_count"] = 2
    differences = compare_part_metadata(freecad, step)
    assert [difference.field for difference in differences] == [
        "geometry.bounding_box.z_mm",
        "geometry.volume_mm3",
        "geometry.topology.solid_count",
    ]


def test_ignores_format_specific_feature_availability() -> None:
    freecad = current_metadata()
    freecad["features"] = {"counts": {"hole": 4}}
    step = deepcopy(freecad)
    step.pop("features")
    step["quality"]["sections"]["features"] = {"status": "unsupported"}
    assert compare_part_metadata(freecad, step) == []
