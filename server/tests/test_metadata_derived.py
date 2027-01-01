from copy import deepcopy

import pytest
from modelryx.metadata import accept_part_metadata, build_derived_metadata
from test_metadata_schema import current_metadata


def test_builds_orientation_independent_geometry_fields() -> None:
    metadata = current_metadata()
    derived = build_derived_metadata(metadata)
    assert derived["bbox_sorted_mm"] == [12, 80, 120]
    assert derived["bbox_min_mm"] == 12
    assert derived["bbox_mid_mm"] == 80
    assert derived["bbox_max_mm"] == 120
    assert derived["bounding_box_volume_mm3"] == 115200
    assert derived["fill_ratio"] == 45000 / 115200
    assert derived["aspect_xy"] == 1.5
    assert derived["aspect_yz"] == 80 / 12
    assert derived["aspect_xz"] == 10
    assert derived["principal_dimensions_mm"] == [12, 80, 120]
    assert derived["geometry_classification"]["value"] == "sheet_like"


def test_preserves_original_bounding_box_axis_order() -> None:
    metadata = current_metadata()
    original = deepcopy(metadata["geometry"]["bounding_box"])
    build_derived_metadata(metadata)
    assert metadata["geometry"]["bounding_box"] == original


def test_material_search_ignores_case_and_spaces() -> None:
    metadata = current_metadata()
    metadata["physical"] = {
        "material": {"name": "Aluminum  6061-T6 "}
    }
    assert build_derived_metadata(metadata)["material_search"] == "aluminum 6061-t6"


def test_zero_bounding_volume_has_no_fill_or_invalid_ratios() -> None:
    metadata = current_metadata()
    metadata["geometry"]["bounding_box"]["z_mm"] = 0
    derived = build_derived_metadata(metadata)
    assert derived["fill_ratio"] is None
    assert derived["aspect_yz"] is None
    assert derived["aspect_xz"] is None
    assert derived["geometry_classification"]["value"] == "sheet_like"


@pytest.mark.parametrize("status", ["partial", "unavailable", "unsupported", "not_applicable"])
def test_geometry_inferences_require_complete_measurements(status: str) -> None:
    metadata = current_metadata()
    metadata["quality"]["sections"]["geometry"] = {"status": status}
    derived = build_derived_metadata(metadata)
    assert "geometry_classification" not in derived
    assert "principal_dimensions_mm" not in derived
    assert derived["bbox_sorted_mm"] == [12, 80, 120]


@pytest.mark.parametrize("extent", [0, 120])
def test_geometry_inferences_require_two_positive_axes(extent: int) -> None:
    metadata = current_metadata()
    metadata["geometry"]["bounding_box"] = {"x_mm": extent, "y_mm": 0, "z_mm": 0}
    metadata["geometry"]["volume_mm3"] = 0
    derived = build_derived_metadata(metadata)
    assert "geometry_classification" not in derived
    assert "principal_dimensions_mm" not in derived
    assert derived["fill_ratio"] is None


def with_drawing(entities: list[dict], **facts) -> dict:
    metadata = current_metadata()
    rows = [{"id": str(index), "page": 1, **row} for index, row in enumerate(entities)]
    metadata["drawings"] = [
        {"id": "drawing", "tolerances_complete": True, "entities": rows, **facts}
    ]
    return accept_part_metadata(metadata)


def test_tolerance_count_excludes_weld_datum_surface_and_plain_dimensions() -> None:
    metadata = with_drawing(
        [
            *({"type": kind} for kind in ("DATUM", "FINISH", "WELD", "NOTE")),
            {"type": "GDT"},
            {"type": "DIMENSION", "nominal": 5},
            {"type": "DIMENSION", "nominal": 5, "upper": 0.1},
            {"type": "DIMENSION", "nominal": 5, "fit": "H7"},
        ]
    )
    assert build_derived_metadata(metadata)["tolerance_count"] == 3


@pytest.mark.parametrize("complete", [False, None])
def test_tolerance_count_is_unknown_for_incomplete_drawings(complete) -> None:
    metadata = with_drawing([{"type": "GDT"}])
    if complete is None:
        del metadata["drawings"][0]["tolerances_complete"]
    else:
        metadata["drawings"][0]["tolerances_complete"] = complete
    assert build_derived_metadata(metadata)["tolerance_count"] is None


@pytest.mark.parametrize(
    "flags, expected",
    [([True], 1), ([False, True], None), ([True, False], None)],
)
def test_related_drawing_tolerance_coverage(flags, expected) -> None:
    from modelryx.services.processing import merge_related_drawing_metadata

    manifest = {
        "drawings": [
            {
                "source": f"sheet-{index}.slddrw",
                "toleranceCoverageComplete": flag,
                "entities": [
                    {
                        "stable_id": "d",
                        "page": 1,
                        "type": "DIMENSION",
                        "tolerance": {"enabled": True, "upper": 0.1},
                    }
                ],
            }
            for index, flag in enumerate(flags)
        ]
    }
    merged = merge_related_drawing_metadata(current_metadata(), manifest)
    assert [d["tolerances_complete"] for d in merged["drawings"]] == flags
    assert build_derived_metadata(merged)["tolerance_count"] == expected
    assert accept_part_metadata(merged) == merged


@pytest.mark.parametrize("complete", [True, False])
def test_related_symbol_properties_preserve_coverage(complete):
    from modelryx.services.processing import merge_related_drawing_metadata

    symbols = [
        ("COSMETIC", "cosmetic_thread", {"callout": "M8"}),
        ("COSMETIC", "dowel_pin", {"flipped": False}),
        ("WELD", "weld_bead", {"solid_fill": True}),
    ]
    if not complete:
        symbols.extend([
            ("UNKNOWN_ENTITY", "custom_symbol", {"line_count": 3}),
            ("UNKNOWN_ENTITY", "block", {"instance_name": "Detail A"}),
        ])
    drawing = {
        "source": "sheet.idw",
        "toleranceCoverageComplete": complete,
        "entities": [
            {
                "stable_id": subtype,
                "type": kind,
                "page": 1,
                "symbol_kind": subtype,
                "properties": properties,
            }
            for kind, subtype, properties in symbols
        ],
    }
    merged = merge_related_drawing_metadata(current_metadata(), {"drawings": [drawing]})
    assert accept_part_metadata(merged) == merged
    rows = merged["drawings"][0]["entities"]
    for row, (kind, subtype, properties) in zip(rows, symbols, strict=True):
        assert row["type"] == ("OTHER" if kind == "UNKNOWN_ENTITY" else kind)
        assert row["subtype"] == subtype
        assert row["properties"] == properties
    assert build_derived_metadata(merged)["tolerance_count"] == (0 if complete else None)


@pytest.mark.parametrize("failure", [True, False])
def test_incomplete_related_inventory_preserves_verified_sheets(failure):
    from modelryx.services.processing import merge_related_drawing_metadata

    drawing = {
        "source": "sample.SLDDRW",
        "toleranceCoverageComplete": True,
        "sheets": [{"id": "sheet-A", "page": 1, "title_block_name": "ISO"}],
        "entities": [{"stable_id": "d", "page": 1, "type": "TOLERANCE"}],
    }
    manifest = {
        "drawings": [drawing],
        "discoveryComplete": failure,
        "failures": [{"source": "missing.SLDDRW", "error": "COMException"}] if failure else [],
    }
    original = current_metadata()
    merged = merge_related_drawing_metadata(original, manifest)
    assert accept_part_metadata(merged) == merged
    assert merged["drawings"][0]["tolerances_complete"] is True
    sheet = merged["drawings"][0]["sheets"][0]
    assert sheet["id"] == "sheet-A" and sheet["title_block_name"] == "ISO"
    assert merged["quality"]["sections"]["related_drawings"]["status"] == "partial"
    assert merged["quality"]["warnings"][-1]["code"] == "RELATED_DRAWINGS_INCOMPLETE"
    assert build_derived_metadata(merged)["tolerance_count"] is None
    assert "related_drawings" not in original["quality"]["sections"]
    complete = merge_related_drawing_metadata(original, {"drawings": [drawing]})
    assert build_derived_metadata(complete)["tolerance_count"] == 1
    missing = merge_related_drawing_metadata(complete, {**manifest, "drawings": []})
    assert build_derived_metadata(missing)["tolerance_count"] is None


def test_a_cut_extrusion_is_a_pocket_and_a_suppressed_feature_does_not_count() -> None:
    metadata = current_metadata()
    metadata["features"] = {
        "items": [
            {"id": "1", "type": "EXTRUSION", "operation": "add"},
            {"id": "2", "type": "EXTRUSION", "operation": "cut"},
            {"id": "3", "type": "FILLET", "suppressed": True},
        ]
    }
    assert build_derived_metadata(metadata)["feature_counts"] == {"extrusion": 1, "pocket": 1}
    metadata["features"]["counts"] = {"pocket": 0}
    assert build_derived_metadata(metadata)["feature_counts"]["pocket"] == 0
