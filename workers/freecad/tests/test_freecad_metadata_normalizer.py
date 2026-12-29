import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest


def load_normalizer_module():
    path = Path(__file__).resolve().parents[1] / "converter/part_metadata_normalizer.py"
    spec = importlib.util.spec_from_file_location("part_metadata_normalizer", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BOX = {
    "document_label": "Box",
    "bounding_box": {"x": 10, "y": 20, "z": 30},
    "center": {"x": -5, "y": 0, "z": 15},
    "shape_volume": 6000,
    "shape_area": 2200,
    "topology": {"solid_count": 1, "face_count": 6},
}


def normalize(**changes) -> dict:
    """The document of a box with these changes. It must keep the contract."""
    from metadata_contract import validate_part_metadata

    raw = {**deepcopy(BOX), **changes}
    before = deepcopy(raw)
    result = load_normalizer_module().normalize_freecad_metadata(raw)
    assert raw == before
    return validate_part_metadata(json.loads(json.dumps(result)))


def occurrence(identity: str, parent: str | None = "document", **fields) -> dict:
    source = {"objectName": identity, "document": "root.FCStd", "typeId": "Part::Feature"}
    return {
        "occurrenceId": identity,
        "parentOccurrenceId": parent,
        "partId": f"part-{identity}",
        "nodeType": "part",
        "name": identity,
        "properties": {},
        **fields,
        "source": source | fields.get("source", {}),
    }


def link(identity: str, parent: str = "document", **source) -> dict:
    return occurrence(
        identity,
        parent,
        partId="part-pin",
        source={
            "typeId": "App::Link",
            "linkedObjectName": "Pin",
            "linkedDocument": "parts/pin.FCStd",
            "externalDocument": True,
            **source,
        },
    )


def assembly(*rows: dict, others: tuple = (), **native) -> dict:
    result = normalize(
        kind="assembly",
        native={
            "occurrences": [occurrence("document", None, nodeType="assembly"), *others, *rows],
            "component_occurrence_ids": [row["occurrenceId"] for row in rows],
            **native,
        },
    )
    return result["assembly"]


def test_writes_the_facts_of_a_part_once() -> None:
    result = normalize(
        freecad_version="1.1.3",
        worker_version="7",
        extracted_at="2026-08-20T22:30:00Z",
        source_document={"format": "FCStd", "authoring_freecad_version": "1.0.2"},
        properties={
            "Part Number": " BRK-1042 ",
            "RevisionNumber": "C",
            "Description": "Motor mounting bracket",
            "Classification": "mounting; fabricated",
            "Keywords": ["motor", "bracket"],
            "Empty": None,
        },
        physical={"material": {"name": "Steel"}, "density_kg_m3": 7850, "mass_kg": 0.0471},
        quality={"geometry": "complete", "physical": "complete", "warnings": []},
    )

    assert result["schema_version"] == "2.0"
    assert result["source"] == {
        "system": "freecad",
        "system_version": "1.1.3",
        "saved_version": "1.0.2",
        "worker": "modelryx-freecad-worker",
        "worker_version": "7",
        "extracted_at": "2026-08-20T22:30:00Z",
    }
    assert result["identity"] == {
        "name": "Box",
        "kind": "part",
        "description": "Motor mounting bracket",
        "part_number": "BRK-1042",
        "revision": "C",
        "classification": ["mounting", "fabricated"],
        "tags": ["motor", "bracket"],
    }
    assert result["geometry"] == {
        "bounding_box": {"x_mm": 10, "y_mm": 20, "z_mm": 30},
        "center": {"x_mm": -5, "y_mm": 0, "z_mm": 15},
        "volume_mm3": 6000,
        "surface_area_mm2": 2200,
        "topology": {"solid_count": 1, "face_count": 6},
    }
    assert result["physical"]["mass_source"] == "calculated"
    assert result["properties"]["RevisionNumber"] == "C"
    assert "Empty" not in result["properties"]
    assert result["quality"] == {
        "sections": {"geometry": {"status": "complete"}, "physical": {"status": "complete"}},
        "warnings": [],
    }


def test_leaves_out_what_was_not_measured() -> None:
    surface = normalize(shape_volume=0, topology={"solid_count": 0, "face_count": 1})
    assert "volume_mm3" not in surface["geometry"]
    assert surface["geometry"]["surface_area_mm2"] == 2200

    empty = normalize(
        shape_volume=0, shape_area=0, topology={"solid_count": 0, "face_count": 0}, physical={}
    )
    assert "geometry" not in empty and "physical" not in empty
    assert empty["quality"]["sections"]["geometry"] == {"status": "unavailable"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"shape_volume": -1}, "shape_volume must be a non-negative"),
        ({"bounding_box": {"x": 1, "y": 2}}, "bounding_box.z must be a non-negative"),
        ({"quality": {"geometry": "good"}}, "quality must be one of"),
        ({"document_label": " "}, "document_label is required"),
        ({"kind": "drawing"}, "kind must be part or assembly"),
    ],
)
def test_rejects_invalid_engineering_values(change: dict, message: str) -> None:
    module = load_normalizer_module()
    with pytest.raises(module.PartMetadataNormalizationError, match=message):
        module.normalize_freecad_metadata({**BOX, **change})


def test_reads_features_holes_and_counts() -> None:
    def item(name, kind, source, **properties):
        return {
            "persistent_id": name, "name": name, "type": kind,
            "properties": {"sourceType": source, **properties},
        }  # fmt: skip

    hole = {"diameter_mm": 6, "through": True, "count": 2, "kind": "simple", "depth_mm": None}
    features = normalize(
        features={
            "source": "history",
            "summary": {"hole_count": 2, "pocket_count": 0, "thread_count": 0},
            "items": [
                item("Pad", "EXTRUSION", "PartDesign::Pad", length_mm=5),
                item("Cut", "POCKET", "PartDesign::Pocket", suppressed=True),
                item("Groove", "REVOLVE", "PartDesign::Groove"),
                item("Odd", "UNKNOWN_FEATURE", "PartDesign::New"),
            ],
            "holes": [hole],
        }
    )["features"]

    assert features["counts"] == {"hole": 2, "pocket": 0}
    assert features["holes"] == [{"diameter_mm": 6, "through": True, "count": 2, "kind": "simple"}]
    assert features["items"] == [
        {
            "id": "Pad", "name": "Pad", "type": "EXTRUSION", "operation": "add",
            "native_type": "PartDesign::Pad", "properties": {"length_mm": 5},
        },
        {
            "id": "Cut", "name": "Cut", "type": "EXTRUSION", "operation": "cut",
            "suppressed": True, "native_type": "PartDesign::Pocket",
        },
        {
            "id": "Groove", "name": "Groove", "type": "REVOLUTION", "operation": "cut",
            "native_type": "PartDesign::Groove",
        },
        {"id": "Odd", "name": "Odd", "type": "OTHER", "native_type": "PartDesign::New"},
    ]  # fmt: skip


def test_parameters_have_the_names_that_their_links_use() -> None:
    nodes = [
        {"id": "Sheet.A1", "name": "Thickness", "display_name": "Thickness", "value": 1,
         "unit": "in", "is_user": True, "is_key": True, "feature_id": "Sheet"},
        {"id": "Box.Length", "name": "Box.Length", "display_name": "Length", "value": 25.4,
         "unit": "mm", "expression": "Sheet.Thickness", "is_user": False, "is_key": True},
        {"id": "Box.Force", "name": "Box.Force", "display_name": "Force", "value": 3, "unit": "G"},
        {"id": "Box.Angle", "name": "Box.Angle", "display_name": "Angle", "value": None},
    ]  # fmt: skip
    edges = [{"source": "Sheet.A1", "target": "Box.Length", "reference": "Sheet.Thickness"}]
    result = normalize(
        parameters=nodes, native={"parameter_graph": {"nodes": nodes, "edges": edges, "cycles": []}}
    )

    assert result["parameters"] == [
        {"name": "Sheet.A1", "label": "Thickness", "value": 25.4, "unit": "mm", "source_value": 1,
         "source_unit": "in", "role": "user", "key": True, "feature_id": "Sheet"},
        {"name": "Box.Length", "label": "Length", "value": 25.4, "unit": "mm",
         "expression": "Sheet.Thickness", "role": "model", "key": True},
        {"name": "Box.Force", "label": "Force", "source_value": 3, "source_unit": "G"},
        {"name": "Box.Angle", "label": "Angle"},
    ]  # fmt: skip
    assert result["parameter_links"] == {"edges": edges}
    assert "native" not in result


def test_a_configuration_has_one_place() -> None:
    selector = {"object": "Table", "property": "Size", "active": "Large", "options": ["Large"]}
    choices = {"active": "Large", "variants": ["Large"], "selectors": [selector]}
    properties = {"configuration": "Large", "Size": "Large"}

    result = normalize(
        properties=properties,
        native={
            "configurations": choices,
            "available_model_states": ["Small", "Large"],
            "active_model_state": "Large",
        },
    )
    assert result["configurations"] == [
        {
            "kind": "model_state",
            "active": "Large",
            "available": ["Small", "Large"],
            "selectors": [selector],
        }
    ]
    assert result["properties"] == {"Size": "Large"}
    assert normalize(properties=properties)["configurations"] == [
        {"kind": "configuration", "active": "Large"}
    ]


def test_drawings_hold_their_sheets_title_block_and_entities() -> None:
    drawing = {
        "stable_id": "freecad-techdraw",
        "filename": "drawing-previews.json",
        "mime_type": "application/json",
        "page_count": 1,
        "worker_contract_version": "freecad-techdraw-v1",
        "sections": [{"stable_id": "s", "kind": "TITLE_BLOCK", "page": 1, "text": "title: Box"}],
        "entities": [
            {
                "stable_id": "D1", "type": "DIMENSION", "page": 1, "dimension_kind": "linear",
                "value": 10, "unit": "mm", "tolerance": {"symmetric": True, "upper": 0.1},
                "drawing_references": [{"object": "View", "document": "root"}], "properties": {},
            },
            {
                "stable_id": "D2", "type": "DIMENSION", "page": 1,
                "tolerance": {"upper": "H7", "lower": None},
            },
            {"stable_id": "W", "type": "GDT", "page": 1, "symbol_kind": "weld_symbol",
             "weld_details": {"field_weld": True}},
            {"stable_id": "V", "type": "VIEW", "page": 1, "view_kind": "section", "scale": "0.5"},
            {"stable_id": "N", "type": "ANNOTATION", "page": 1, "text": "Deburr"},
        ],
    }  # fmt: skip
    changes = {
        "drawings": [drawing],
        "properties": {"title": "Box", "Company": "ACME"},
        "native": {
            "drawing_sheets": [{"stable_id": "Page", "name": "Page", "page": 1, "width_mm": 420.0,
                                "height_mm": 297.0, "view_count": 1, "is_model_space": False}],
            "title_block": {"title": "Box"},
        },
        "extraction": {"capabilities": {"drawing_dimensions": "complete", "gdt": "not_applicable"}},
    }  # fmt: skip
    result = normalize(**changes)

    assert result["identity"]["kind"] == "part"
    assert result["identity"]["display_name"] == "Box"
    assert result["properties"] == {"Company": "ACME"}
    (row,) = result["drawings"]
    assert row["sheets"][0] == {
        "id": "Page", "name": "Page", "page": 1, "width_mm": 420.0, "height_mm": 297.0,
        "view_count": 1, "model_space": False,
    }  # fmt: skip
    assert row["title_block"] == {"title": "Box"}
    assert row["tolerances_complete"] is True
    assert row["entities"] == [
        {
            "id": "D1", "type": "DIMENSION", "subtype": "linear", "page": 1, "value": 10,
            "lower": -0.1, "upper": 0.1, "unit": "mm",
            "references": [{"object": "View", "document": "root", "target": "drawing"}],
        },
        {"id": "D2", "type": "DIMENSION", "tolerance_text": "H7", "page": 1},
        {"id": "W", "type": "WELD", "subtype": "weld_symbol", "page": 1,
         "properties": {"weld_field_weld": True}},
        {"id": "V", "type": "VIEW", "subtype": "section", "page": 1, "scale": 0.5},
        {"id": "N", "type": "NOTE", "text": "Deburr", "page": 1},
    ]  # fmt: skip

    alone = normalize(
        **changes, shape_volume=0, shape_area=0, topology={}, quality={"geometry": "unavailable"}
    )
    assert alone["identity"]["kind"] == "drawing"
    assert alone["quality"]["sections"]["geometry"] == {"status": "not_applicable"}


def test_a_part_has_no_components() -> None:
    rows = [occurrence("document", None), occurrence("Body"), occurrence("Sketch", "Body")]
    assert "assembly" not in normalize(native={"occurrences": rows})


def test_components_share_the_definition_of_their_part() -> None:
    transform = [1, 0, 0, 5, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    first = {**link("Left"), "transform": transform, "suppressed": False,
             "display": {"visible": True}, "material": "Steel",
             "properties": {"PartNumber": "PIN-1", "Side": "left"}}  # fmt: skip
    second = {**link("Right"), "material": "Steel",
              "properties": {"PartNumber": "PIN-1", "Side": "right"}}  # fmt: skip
    long = {**link("Long"), "material": "Steel", "configuration": "Long",
            "properties": {"PartNumber": "PIN-1"}}  # fmt: skip
    result = assembly(first, second, long, others=(occurrence("Sketch"),))

    definition = {
        "id": "part-pin", "kind": "part", "name": "Pin", "part_number": "PIN-1",
        "material": "Steel", "document": "parts/pin.FCStd", "external": True, "status": "resolved",
        "properties": {"PartNumber": "PIN-1"},
    }  # fmt: skip
    assert result["definitions"] == [
        definition,
        {**definition, "id": "part-pin#2", "configuration": "Long"},
    ]
    assert result["components"][0] == {
        "id": "Left", "definition_id": "part-pin", "name": "Left", "transform": transform,
        "suppressed": False, "visible": True, "bom": {"key": "root.FCStd::Left.LinkedObject"},
    }  # fmt: skip
    assert [row["definition_id"] for row in result["components"]] == [
        "part-pin", "part-pin", "part-pin#2",
    ]  # fmt: skip


def test_the_group_that_holds_everything_is_the_assembly_itself() -> None:
    group = occurrence("Assembly", nodeType="assembly")
    inner = occurrence("Inner", "Assembly", nodeType="assembly")
    result = assembly(group, inner, occurrence("Plate", "Assembly"), link("Pin", "Inner"))

    rows = {row["id"]: row for row in result["components"]}
    assert set(rows) == {"Inner", "Plate", "Pin"}
    assert "parent_id" not in rows["Inner"] and "parent_id" not in rows["Plate"]
    assert rows["Pin"]["parent_id"] == "Inner"
    # The managed BOM of the file has the link at its top level, and no line for the group.
    assert rows["Pin"]["bom"] == {"key": "root.FCStd::Pin.LinkedObject", "parent_id": None}
    assert rows["Inner"]["bom"] == rows["Plate"]["bom"] == {"included": False}
    assert {row["id"]: row["kind"] for row in result["definitions"]} == {
        "part-Inner": "assembly", "part-Plate": "part", "part-pin": "part",
    }  # fmt: skip

    pair = assembly(group, occurrence("Plate", "Assembly"), link("Pin"))
    assert [row["id"] for row in pair["components"]] == ["Assembly", "Plate", "Pin"]


def test_elements_stand_for_their_link_array() -> None:
    container = link("Pins")
    collapsed = link("e0", "Pins", objectName="Pins", arrayObjectName="Pins", arrayIndex=0)
    expanded = link(
        "e1", "Pins", objectName="Pins_i1", arrayObjectName="Pins", arrayIndex=1,
        typeId="App::LinkElement",
    )  # fmt: skip
    summary = {"unknown_inspected_count": 0, "uninspected_count": 0}
    arrays = [{"name": "Pins", "suppression_summary": summary}]
    result = assembly(collapsed, expanded, others=(container,), link_arrays=arrays)

    assert [(row["id"], row["bom"]["key"]) for row in result["components"]] == [
        ("e0", "root.FCStd::Pins_i0.LinkedObject"),
        ("e1", "root.FCStd::Pins_i1.LinkedObject"),
    ]
    assert all("parent_id" not in row for row in result["components"])

    unknown = assembly(container, link_arrays=arrays)
    assert unknown["components"][0]["bom"] == {"included": False}


def test_bom_keys_are_those_of_the_dependency_check() -> None:
    from test_dependency_packager import module as preprocessor

    for document in ("assembly/root.FCStd", f"{'long/' * 60}root.FCStd"):
        result = assembly(link("Pin", document=document))
        assert result["components"][0]["bom"]["key"] == preprocessor.occurrence_key(
            document, "Pin.LinkedObject"
        )


def test_quality_names_every_section_once_and_codes_every_warning() -> None:
    def issue(code, message, section="geometry"):
        return {"section": section, "code": code, "message": message}

    warning = {"code": "PHYSICAL_INCOMPLETE", "section": "physical", "text": "No material."}
    result = normalize(
        quality={"geometry": "partial", "warnings": [warning]},
        extraction={
            "sections": {
                "geometry": {
                    "status": "partial", "records_found": 2, "records_skipped": 1,
                    "method": "native_shape", "confidence": 0.65,
                },
                "dependencies": {"status": "complete"},
            },
            "capabilities": {
                "geometry": "partial", "external_dependencies": "complete", "gdt": "unavailable",
            },
        },
        native={
            "extraction_diagnostics": [
                issue("HIDDEN", "Hidden component 'A'."), issue("HIDDEN", "Hidden component 'B'."),
                issue("LINK_ARRAY_ELEMENT_ACTIVITY_UNKNOWN", "Unknown.", "assembly"),
            ],
        },
    )  # fmt: skip

    assert result["quality"]["sections"] == {
        "geometry": {
            "status": "partial", "method": "native_shape", "found": 2, "skipped": 1,
            "confidence": 0.65,
        },
        "dependencies": {"status": "complete"},
        "gdt": {"status": "unavailable"},
    }  # fmt: skip
    assert result["quality"]["warnings"][:2] == [
        warning,
        {
            "code": "HIDDEN",
            "section": "geometry",
            "text": "Hidden component 'A'. (1 more like this)",
        },
    ]
    assert [row["code"] for row in result["quality"]["warnings"][2:]] == [
        "LINK_ARRAY_ELEMENT_ACTIVITY_UNKNOWN", "ARRAY_GEOMETRY_UNVERIFIED",
    ]  # fmt: skip


def test_native_data_is_for_diagnosis_and_has_a_limit() -> None:
    native = {"document_health": {"objects_checked": 3}, "sketches": [{"name": "Sketch"}]}
    result = normalize(native=native, object_count=3)
    assert result["native"] == {"document_health": {"objects_checked": 3}, "object_count": 3}
    assert result["sketches"] == [{"name": "Sketch"}]

    large = normalize(native={"spreadsheets": ["x" * 300_000]})
    assert "native" not in large
    assert [row["code"] for row in large["quality"]["warnings"]] == ["NATIVE_TOO_LARGE"]


@pytest.mark.parametrize(
    ("type_id", "expected"),
    [
        ("PartDesign::Hole", "hole"),
        ("PartDesign::Pad", "extrusion"),
        ("PartDesign::AdditiveBox", "boss"),
        ("PartDesign::SubtractiveCylinder", "pocket"),
        ("PartDesign::SubtractivePrism", "pocket"),
        ("PartDesign::AdditiveWedge", "boss"),
        ("PartDesign::SubtractiveEllipsoid", "pocket"),
        ("PartDesign::AdditiveHelix", "sweep"),
        ("PartDesign::SubtractiveHelix", "sweep"),
        ("PartDesign::Revolution", "revolution"),
        ("PartDesign::Pocket", "pocket"),
        ("PartDesign::AdditiveLoft", "loft"),
        ("PartDesign::SubtractivePipe", "sweep"),
        ("PartDesign::Mirrored", "pattern"),
        ("PartDesign::Thickness", "shell"),
        ("PartDesign::Boolean", "boolean"),
        ("Part::Extrusion", "extrusion"),
        ("Part::Box", "boss"),
        ("Part::Cylinder", "boss"),
        ("Part::Prism", "boss"),
        ("Part::Wedge", "boss"),
        ("Part::Ellipsoid", "boss"),
        ("Part::Cut", "boolean"),
        ("Part::Loft", "loft"),
        ("Sketcher::SketchObject", None),
    ],
)
def test_maps_freecad_history_to_engineering_features(type_id: str, expected: str | None) -> None:
    module = load_normalizer_module()
    assert module.normalized_freecad_feature_name(type_id) == expected


def test_maps_draft_array_proxy_to_pattern_without_classifying_generic_feature_python() -> None:
    module = load_normalizer_module()

    assert module.normalized_freecad_feature_name("Part::FeaturePython", "Array") == "pattern"
    assert module.normalized_freecad_feature_name("Part::FeaturePython", "PathArray") == "pattern"
    assert module.normalized_freecad_feature_name("Part::FeaturePython", "PointArray") == "pattern"
    assert module.normalized_freecad_feature_name("Part::FeaturePython", "CustomFeature") is None


@pytest.mark.parametrize(
    "type_id", ["PartDesign::PocketHelper", "PartDesign::HoleReference", "Other::Pad"]
)
def test_unknown_types_do_not_inherit_feature_semantics_from_their_names(type_id: str) -> None:
    assert load_normalizer_module().normalized_freecad_feature_name(type_id) is None


@pytest.mark.parametrize(
    ("type_id", "expected"),
    [
        ("PartDesign::Plane", "plane"),
        ("PartDesign::Line", "axis"),
        ("PartDesign::Point", "point"),
        ("PartDesign::CoordinateSystem", "coordinate_system"),
        ("PartDesign::ShapeBinder", "shape_binder"),
        ("PartDesign::SubShapeBinder", "shape_binder"),
        ("PartDesign::OriginFeature", "origin"),
        ("PartDesign::Pad", None),
    ],
)
def test_classifies_reference_geometry_outside_feature_history(
    type_id: str, expected: str | None
) -> None:
    module = load_normalizer_module()

    assert module.freecad_reference_geometry_kind(type_id) == expected


def test_counts_circular_pocket_profiles_as_physical_holes() -> None:
    module = load_normalizer_module()

    assert module.normalized_freecad_feature_names(
        "PartDesign::Pocket", ("Part::GeomCircle",), closed_profile_count=1
    ) == ["hole"]
    assert module.normalized_freecad_feature_names(
        "PartDesign::Pocket", ("Part::GeomCircle",) * 4, closed_profile_count=4
    ) == ["pocket"]
    assert module.normalized_freecad_feature_names(
        "PartDesign::Pocket",
        ("Part::GeomLineSegment",) * 4,
    ) == ["pocket"]


def test_counts_native_hole_profile_occurrences() -> None:
    module = load_normalizer_module()

    assert (
        module.normalized_freecad_feature_names(
            "PartDesign::Hole",
            ("Part::GeomPoint", "Part::GeomCircle") * 4,
        )
        == ["hole"] * 4
    )
    assert (
        module.normalized_freecad_feature_names(
            "PartDesign::Hole",
            ("Part::GeomPoint",) * 3,
        )
        == ["hole"] * 3
    )


def test_counts_separate_closed_pocket_profiles() -> None:
    module = load_normalizer_module()

    assert (
        module.normalized_freecad_feature_names(
            "PartDesign::Pocket",
            ("Part::GeomLineSegment",) * 16,
            closed_profile_count=4,
        )
        == ["pocket"] * 4
    )
    assert module.normalized_freecad_feature_names(
        "PartDesign::Pocket",
        ("Part::GeomCircle", "Part::GeomLineSegment", "Part::GeomLineSegment"),
        closed_profile_count=2,
    ) == ["pocket"]


@pytest.mark.parametrize(
    ("properties", "expected"),
    [
        ({"Suppressed": True}, True),
        ({"is_suppressed": False}, False),
        ({"Visibility": False}, None),
        ({"Suppressed": "true"}, None),
        ({}, None),
    ],
)
def test_reads_only_explicit_boolean_feature_suppression(
    properties: dict[str, object], expected: bool | None
) -> None:
    module = load_normalizer_module()

    assert module.freecad_feature_suppressed(properties) is expected


def test_suppressed_features_do_not_contribute_effective_feature_counts() -> None:
    module = load_normalizer_module()

    assert (
        module.normalized_freecad_feature_names(
            "PartDesign::Pocket",
            ("Part::GeomCircle",),
            closed_profile_count=1,
            suppressed=True,
        )
        == []
    )
