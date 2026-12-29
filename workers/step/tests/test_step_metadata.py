from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCC.Core.gp import gp_Pln

from converter.step_metadata import extract_part_metadata


def test_step_metadata_preserves_required_quality_contract() -> None:
    metadata = extract_part_metadata(BRepPrimAPI_MakeBox(10, 20, 30).Shape(), "box.step")

    assert metadata["source"]["worker"] == "modelryx-step-worker"
    assert metadata["source"]["worker_version"] == "2.4.0"
    assert metadata["schema_version"] == "2.0"
    assert metadata["geometry"]["volume_mm3"] == 6000
    assert metadata["geometry"]["center"] == {"x_mm": 5, "y_mm": 10, "z_mm": 15}
    assert "assembly" not in metadata
    assert metadata["quality"]["sections"] == {
        "geometry": {"status": "complete"},
        "physical": {"status": "unavailable"},
        "features": {"status": "unsupported"},
        "assembly": {"status": "not_applicable"},
    }
    assert [row["code"] for row in metadata["quality"]["warnings"]] == [
        "PHYSICAL_UNAVAILABLE", "FEATURES_UNSUPPORTED",
    ]


def test_a_surface_has_an_area_and_no_volume() -> None:
    face = BRepBuilderAPI_MakeFace(gp_Pln(), 0, 10, 0, 20).Face()
    geometry = extract_part_metadata(face, "sheet.step")["geometry"]
    assert geometry["surface_area_mm2"] == 200
    assert "volume_mm3" not in geometry
