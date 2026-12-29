from copy import deepcopy

import pytest
from modelryx.metadata import MetadataSchemaError, accept_part_metadata, build_derived_metadata
from modelryx.metadata.reading import assembly_rows, section_status
from modelryx.metadata.service import (
    MetadataService,
    add_drawing_identity_warnings,
    canonicalize_item_kind,
    fill_manufacturing,
)
from modelryx.metadata.validator import validate_part_metadata


def valid_metadata() -> dict:
    return {
        "schema": "modelryx.part-metadata",
        "schema_version": "1.0",
        "source": {
            "system": "freecad",
            "system_version": "1.0.2",
            "worker": "modelryx-freecad-worker",
            "worker_version": "modelryx-fcstd-5",
            "extracted_at": "2026-08-21T12:00:00Z",
        },
        "identity": {"name": "Bracket", "kind": "part"},
        "geometry": {
            "bounding_box": {"x_mm": 120, "y_mm": 80, "z_mm": 12},
            "shape": {"volume_mm3": 45000, "surface_area_mm2": 22000},
            "topology": {"solid_count": 1, "face_count": 14},
        },
        "assembly": {"is_assembly": False},
        "quality": {
            "geometry": "complete",
            "physical": "unavailable",
            "features": "unsupported",
            "assembly": "not_applicable",
            "warnings": ["Material was not available from source."],
        },
    }


def current_metadata() -> dict:
    """The same document in the form that Modelryx keeps."""
    return accept_part_metadata(valid_metadata())


def test_accepts_part_metadata_v1() -> None:
    metadata = valid_metadata()
    assert validate_part_metadata(metadata) is metadata


def test_accepts_optional_metadata_quality_and_rejects_invalid_quality() -> None:
    metadata = valid_metadata()
    metadata["source"]["system"] = "example_cad"
    metadata["source"]["system_version"] = "2506.0.0.0"
    metadata["quality"]["metadata"] = "partial"
    assert validate_part_metadata(metadata) is metadata
    metadata["quality"]["physical"] = "complete"
    metadata["quality"]["features"] = "complete"
    assert MetadataService.status_for(accept_part_metadata(metadata)) == "PARTIAL"
    metadata["quality"]["metadata"] = "unknown"
    with pytest.raises(MetadataSchemaError, match="quality.metadata"):
        validate_part_metadata(metadata)


def test_accepts_external_assembly_occurrences_and_groups() -> None:
    metadata = valid_metadata()
    metadata["source"]["system"] = "example_cad"
    metadata["identity"]["kind"] = "assembly"
    component = {
        "occurrence_id": "occurrence:1",
        "name": "Nut",
        "quantity": 1,
        "native_prototype_id": "prototype:nut",
        "reference_set": "MODEL",
        "occurrence_order": 0,
        "visible": True,
        "reference": None,
        "substitute": None,
        "representation_mode": "exact",
        "position_status": "positioned",
        "load_diagnostic": "loaded",
    }
    metadata["assembly"] = {
        "is_assembly": True,
        "components": [component, {**component, "occurrence_id": "occurrence:2"}],
        "component_groups": [{
            "parent_occurrence_id": None,
            "native_prototype_id": "prototype:nut",
            "revision": "A",
            "quantity": 2,
            "occurrence_ids": ["occurrence:1", "occurrence:2"],
            "reference": None,
            "substitute": None,
        }],
    }
    assert validate_part_metadata(metadata) is metadata
    group = metadata["assembly"]["component_groups"][0]
    group["occurrence_ids"] = ["occurrence:1", "occurrence:1"]
    with pytest.raises(MetadataSchemaError, match="occurrence_ids"):
        validate_part_metadata(metadata)
    group["occurrence_ids"] = ["occurrence:1", "occurrence:2"]
    group["unexpected"] = True
    with pytest.raises(MetadataSchemaError, match="component_groups"):
        validate_part_metadata(metadata)


@pytest.mark.parametrize("source_system", ["freecad", "example_cad"])
def test_native_data_of_any_cad_system_becomes_common_facts(source_system: str) -> None:
    metadata = valid_metadata()
    metadata["source"]["system"] = source_system
    metadata["identity"]["kind"] = "assembly"
    metadata["properties"] = {
        "manufacturing_process": "machining",
        "stock_form": "plate",
        "finish": "anodized",
        "configuration": "Production",
    }
    metadata["physical"] = {"material": {"name": "Aluminum 6061-T6"}}
    metadata["native"] = {
        "parameters": [
            {"name": "Thickness", "value": 12.5, "unit": "mm", "is_key": True},
            {"name": "Description", "value": "not numeric", "expression": "2 * Thickness"},
        ],
        "occurrences": [
            {
                "id": "root/plate:1",
                "name": "Plate",
                "quantity": 2,
                "part_number": "P-1",
                "configuration": "Long",
                "dependency": {
                    "status": "resolved",
                    "document": "plate.FCStd",
                    "external": True,
                },
            },
            {"id": "root/bad:1", "name": "Bad quantity", "quantity": "invalid"},
        ],
    }
    metadata["assembly"] = {"is_assembly": True, "instance_count": 3}
    metadata["quality"].update({"physical": "complete", "assembly": "complete"})

    result = fill_manufacturing(accept_part_metadata(metadata))

    assert result["source"]["system"] == source_system
    assert result["physical"]["material"] == {"name": "Aluminum 6061-T6"}
    assert result["manufacturing"] == {
        "process": "machining", "stock_form": "plate", "finish": "anodized",
    }  # fmt: skip
    assert [row.get("value") for row in result["parameters"]] == [12.5, None]
    plate, bad = assembly_rows(result)
    assert (plate["bom"]["quantity"], plate["status"]) == (2, "resolved")
    assert (plate["document"], plate["configuration"]) == ("plate.FCStd", "Long")
    assert "bom" not in bad
    assert build_derived_metadata(result)["instance_count"] == 3


def test_worker_components_are_kept_and_native_data_fills_the_gaps() -> None:
    metadata = valid_metadata()
    metadata["identity"]["kind"] = "assembly"
    metadata["assembly"] = {
        "is_assembly": True,
        "components": [
            {
                "occurrence_id": "sub",
                "name": "Sub",
                "quantity": 4,
                "is_bom_occurrence": True,
                "bom_occurrence_key": "slot-1",
                "bom_occurrence_aliases": ["old-slot"],
                "visible": False,
                "native_prototype_id": "sub.prt",
                "reference_set": "MODEL",
                "reference": None,
                "bom_structure": "PURCHASED",
                "dependency_status": "resolved",
                "dependency_document": "sub.prt",
                "material": None,
            }
        ],
    }
    metadata["native"] = {
        "occurrences": [
            {"id": "sub", "name": "Native name", "material": "Steel", "physical": {"mass_kg": 2.5}}
        ]
    }

    assert assembly_rows(accept_part_metadata(metadata)) == [
        {
            "id": "sub",
            "definition_id": "sub.prt",
            "name": "Sub",
            "visible": False,
            "reference_set": "MODEL",
            "bom": {
                "included": True,
                "structure": "PURCHASED",
                "quantity": 4,
                "key": "slot-1",
                "aliases": ["old-slot"],
            },
            "document": "sub.prt",
            "status": "resolved",
            "material": "Steel",
            "mass_kg": 2.5,
        }
    ]


def test_native_excluded_branches_are_left_out_of_the_bom() -> None:
    metadata = valid_metadata()
    metadata["identity"]["kind"] = "assembly"
    metadata["assembly"] = {"is_assembly": True}
    metadata["native"] = {
        "occurrences": [
            {"id": "child", "name": "Child", "parent_id": "jig"},
            {"id": "jig", "name": "Jig", "excluded": True},
            {"id": "bolt", "name": "Bolt", "excluded": False},
        ]
    }

    components = accept_part_metadata(metadata)["assembly"]["components"]

    assert [row.get("bom", {}).get("included") for row in components] == [None, False, None]
    # What is under an excluded component is left out with it.
    assert components[0]["parent_id"] == "jig"


@pytest.mark.parametrize(
    ("properties", "expected"),
    [
        ({"Vendor": 1234}, {"supplier": "1234"}),
        ({"Finish": 2.0}, {"finish": "2"}),
        ({"surface_roughness_ra_um": "3.2"}, {"surface_roughness_ra_um": 3.2}),
        ({"surface_roughness_ra_um": "N7"}, None),
        ({"surface_roughness_ra_um": -1}, None),
        ({"supplier": True}, None),
        ({"Manufacturer": "Acme"}, {"manufacturer": "Acme"}),
    ],
)
def test_manufacturing_properties_always_fit_the_contract(properties, expected) -> None:
    metadata = valid_metadata()
    metadata["properties"] = properties

    result = fill_manufacturing(accept_part_metadata(metadata))

    assert result.get("manufacturing") == expected
    assert accept_part_metadata(result) == result


def test_properties_do_not_replace_worker_manufacturing() -> None:
    metadata = valid_metadata()
    metadata["manufacturing"] = {"finish": "Anodized", "process": None}
    metadata["properties"] = {"Finish": "Black", "process": "Milling"}

    result = fill_manufacturing(accept_part_metadata(metadata))

    assert result["manufacturing"] == {"finish": "Anodized", "process": "Milling"}


@pytest.mark.parametrize("confidence", [-0.1, 1.1])
def test_rejects_out_of_range_section_confidence(confidence: float) -> None:
    metadata = valid_metadata()
    metadata["extraction"] = {
        "sections": {},
        "capabilities": {},
        "provenance": {
            "source_system": "freecad",
            "worker": "worker",
            "worker_version": "1",
            "method": "native",
            "section_confidence": {"geometry": confidence},
        },
    }
    with pytest.raises(MetadataSchemaError, match="section_confidence"):
        validate_part_metadata(metadata)


def drawing_document(**identity: str) -> dict:
    metadata = valid_metadata()
    metadata["identity"].update(identity)
    metadata["native"] = {"title_block": {"DRAWING_NO": "D-100"}}
    return accept_part_metadata(metadata)


def checked_against_a(metadata: dict) -> list[tuple[str, str]]:
    checked = add_drawing_identity_warnings(
        metadata,
        type("Item", (), {"part_number": "PF-100"})(),
        type("Revision", (), {"revision_code": "A"})(),
    )
    assert accept_part_metadata(checked) == checked
    return [
        (row["code"], row["text"])
        for row in checked["quality"]["warnings"]
        if row["code"] != "WORKER_WARNING"
    ]


def test_managed_part_type_overrides_converter_assembly_guess() -> None:
    metadata = valid_metadata()
    metadata["identity"]["kind"] = "assembly"
    metadata["assembly"] = {
        "is_assembly": True,
        "components": [{"occurrence_id": "a", "name": "A", "quantity": 1}],
    }
    metadata["quality"]["assembly"] = "complete"
    metadata = accept_part_metadata(metadata)

    canonical = canonicalize_item_kind(metadata, "PART")

    assert canonical["identity"]["kind"] == "part"
    assert section_status(canonical, "assembly") == "not_applicable"
    assert "instance_count" not in build_derived_metadata(canonical)
    assert metadata["identity"]["kind"] == "assembly"
    assert accept_part_metadata(canonical) == canonical


def test_a_drawing_stays_a_drawing_for_a_part_item() -> None:
    metadata = accept_part_metadata(valid_metadata())
    metadata["identity"]["kind"] = "drawing"
    assert canonicalize_item_kind(metadata, "PART")["identity"]["kind"] == "drawing"
    assert canonicalize_item_kind(metadata, "ASSEMBLY")["identity"]["kind"] == "assembly"


def test_drawing_title_block_mismatches_add_managed_identity_warnings() -> None:
    metadata = drawing_document(part_number="DWG-100", revision="B")
    before = len(metadata["quality"]["warnings"])

    assert checked_against_a(metadata) == [
        (
            "TITLE_BLOCK_MISMATCH",
            "Drawing title-block part number 'DWG-100' does not match Modelryx item 'PF-100'.",
        ),
        (
            "TITLE_BLOCK_MISMATCH",
            "Drawing title-block revision 'B' does not match Modelryx revision 'A'.",
        ),
    ]
    assert len(metadata["quality"]["warnings"]) == before


def test_drawing_title_block_matching_is_case_and_whitespace_insensitive() -> None:
    assert checked_against_a(drawing_document(part_number=" pf-100 ", revision="a")) == []


def test_drawing_title_block_missing_managed_fields_is_incomplete() -> None:
    assert checked_against_a(drawing_document()) == [
        (
            "TITLE_BLOCK_INCOMPLETE",
            "Drawing title block does not provide a mapped part number.",
        ),
        ("TITLE_BLOCK_INCOMPLETE", "Drawing title block does not provide a mapped revision."),
    ]


def test_accepts_normalized_feature_items() -> None:
    metadata = valid_metadata()
    metadata["features"] = {
        "source": "history",
        "summary": {"hole_count": 1},
        "items": [
            {
                "persistent_id": "Hole001",
                "name": "Mounting hole",
                "type": "HOLE",
                "properties": {"Diameter": 8.0, "Tags": ["mounting", "through"]},
            }
        ],
    }
    metadata["quality"]["features"] = "complete"

    assert validate_part_metadata(metadata) is metadata


def test_accepts_empty_native_feature_property_array() -> None:
    """Empty arrays have no element type and must not fail the property-value union."""
    metadata = valid_metadata()
    metadata["features"] = {
        "source": "history",
        "summary": {},
        "items": [
            {
                "persistent_id": "Body",
                "name": "Body",
                "type": "BODY",
                "properties": {"ExpressionEngine": []},
            }
        ],
    }

    assert validate_part_metadata(metadata) is metadata


def test_rejects_mixed_native_feature_property_array() -> None:
    metadata = valid_metadata()
    metadata["features"] = {
        "source": "history",
        "summary": {},
        "items": [
            {
                "persistent_id": "Body",
                "name": "Body",
                "type": "BODY",
                "properties": {"InvalidMixedValues": ["one", 2]},
            }
        ],
    }

    with pytest.raises(MetadataSchemaError, match=r"features\.items\.0\.properties"):
        validate_part_metadata(metadata)


def test_accepts_normalized_drawing_worker_contract() -> None:
    metadata = valid_metadata()
    metadata["drawings"] = [
        {
            "stable_id": "main-drawing",
            "filename": "bracket.pdf",
            "worker_contract_version": "drawing-v1",
            "page_count": 1,
            "sections": [
                {
                    "stable_id": "notes",
                    "kind": "NOTES",
                    "page": 1,
                    "text": "REMOVE ALL BURRS",
                    "bbox": [10, 20, 100, 40],
                }
            ],
            "entities": [
                {
                    "stable_id": "tol-1",
                    "type": "TOLERANCE",
                    "page": 1,
                    "value": 0.1,
                    "unit": "mm",
                }
            ],
        }
    ]

    assert validate_part_metadata(metadata) is metadata


def test_accepts_freecad_drawing_semantics() -> None:
    metadata = valid_metadata()
    metadata["drawings"] = [{
        "stable_id": "drawing",
        "filename": "drawing-previews.json",
        "worker_contract_version": "freecad-techdraw-v1",
        "entities": [
            {"stable_id": "dimension", "type": "DIMENSION", "page": 1,
             "dimension_kind": "diameter", "tolerance": {
                 "enabled": True, "upper": 0.2, "lower": -0.1, "format": None,
                 "symmetric": False, "arbitrary": True,
                 "upper_format": "+%.2f", "lower_format": "-%.2f",
             }, "drawing_references": [
                 {"object": "View", "document": "Part", "subelements": ["Edge0"]},
             ]},
            {"stable_id": "section", "type": "VIEW", "page": 1,
             "view_kind": "section", "scale": 2.0,
             "projection_direction": "Vector (0, 0, 1)",
             "model_references": [{"object": "Body", "document": "Part",
                                   "subelements": ["Face1"]}]},
            {"stable_id": "balloon", "type": "BALLOON", "page": 1,
             "item_reference": "12"},
            {"stable_id": "center", "type": "CENTERLINE", "page": 1},
            {"stable_id": "mark", "type": "CENTER_MARK", "page": 1},
            {"stable_id": "cosmetic", "type": "COSMETIC", "page": 1},
            {"stable_id": "weld", "type": "GDT", "page": 1,
             "symbol_kind": "weld_symbol", "weld_details": {
                 "field_weld": True, "all_around": False, "tail_text": "ISO 123"}},
        ],
    }]
    validate_part_metadata(metadata)


@pytest.mark.parametrize(
    ("mutate", "path"),
    [
        (lambda value: value.pop("source"), "$"),
        (
            lambda value: value["geometry"]["bounding_box"].__setitem__("x_mm", "120"),
            "geometry.bounding_box.x_mm",
        ),
        (
            lambda value: value["quality"].__setitem__("geometry", "good"),
            "quality.geometry",
        ),
        (
            lambda value: value["source"].__setitem__("extracted_at", "yesterday"),
            "source.extracted_at",
        ),
    ],
)
def test_rejects_invalid_part_metadata(mutate, path: str) -> None:
    metadata = deepcopy(valid_metadata())
    mutate(metadata)
    with pytest.raises(MetadataSchemaError, match=path.replace(".", r"\.")):
        validate_part_metadata(metadata)
