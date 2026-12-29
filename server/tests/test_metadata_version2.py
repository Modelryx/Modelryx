"""PartMetadata v2: the contract, its examples and the conversion from v1."""

import copy
import json
from pathlib import Path

import pytest
from modelryx.metadata import MetadataSchemaError
from modelryx.metadata.upgrade import upgrade_part_metadata
from modelryx.metadata.validator import validate_part_metadata
from modelryx.metadata.version2 import part_metadata_v2_validator, validate_part_metadata_v2

FIXTURES = sorted((Path(__file__).parent / "fixtures/part_metadata_v1").glob("*.json"))
DOCS = next(
    parent / "docs/architecture/partmetadata-v2"
    for parent in Path(__file__).resolve().parents
    if (parent / "docs/architecture/partmetadata-v2").is_dir()
)


def load(name: str) -> dict:
    path = Path(__file__).parent / f"fixtures/part_metadata_v1/{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def example(name: str) -> dict:
    return json.loads((DOCS / f"{name}.json").read_text(encoding="utf-8"))


def upgraded(metadata: dict) -> dict:
    validate_part_metadata(metadata)
    result = upgrade_part_metadata(metadata)
    # Nothing in the converted document may be unknown to the contract.
    assert validate_part_metadata_v2(result) == result
    return result


@pytest.mark.parametrize("name", ["part", "assembly", "drawing"])
def test_examples_follow_the_contract(name) -> None:
    assert not list(part_metadata_v2_validator().iter_errors(example(name)))
    assert validate_part_metadata_v2(example(name)) == example(name)


def test_a_later_2_x_worker_is_understood() -> None:
    document = example("part") | {"schema_version": "2.7", "future": 1}
    result = validate_part_metadata_v2(document)
    assert result["schema_version"] == "2.0" and "future" not in result
    with pytest.raises(MetadataSchemaError, match="schema_version"):
        validate_part_metadata_v2(document | {"schema_version": "3.0"})


def test_an_unknown_field_is_a_warning_and_a_wrong_type_is_an_error() -> None:
    document = example("assembly")
    document["future"] = 1
    document["assembly"]["components"][0]["bom"]["future"] = {"a": 1}
    result = validate_part_metadata_v2(document)
    assert "future" in document and "future" not in result
    assert "future" not in result["assembly"]["components"][0]["bom"]
    texts = [w["text"] for w in result["quality"]["warnings"] if w["code"] == "UNKNOWN_FIELD"]
    assert len(texts) == 2 and any("assembly.components.bom.future" in text for text in texts)

    document["physical"]["mass_kg"] = "3"
    with pytest.raises(MetadataSchemaError, match="physical.mass_kg"):
        validate_part_metadata_v2(document)
    for section in ("source", "identity", "quality"):
        broken = example("part")
        del broken[section]
        with pytest.raises(MetadataSchemaError, match=section):
            validate_part_metadata_v2(broken)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"definition_id": "nowhere"}, "unknown definition_id"),
        ({"parent_id": "nowhere"}, "unknown parent_id"),
        ({"parent_id": "1"}, "inside itself"),
        ({"id": "2"}, "same component id twice"),
    ],
)
def test_component_references_must_exist(change, message) -> None:
    document = example("assembly")
    document["assembly"]["components"][0].update(change)
    with pytest.raises(MetadataSchemaError, match=message):
        validate_part_metadata_v2(document)


@pytest.mark.parametrize("path", FIXTURES, ids=lambda path: path.stem)
def test_every_worker_document_converts(path) -> None:
    metadata = json.loads(path.read_text(encoding="utf-8"))
    original = copy.deepcopy(metadata)
    result = upgraded(metadata)
    assert metadata == original
    assert result["identity"]["name"] == metadata["identity"]["name"]
    kind = path.stem.split("-")[1]
    assert result["identity"]["kind"] == (kind if kind in {"assembly", "drawing"} else "part")
    assert ("geometry" in result) is (kind != "drawing")
    # The server added its own facts to a 1.0 document before it was stored. That converts too.
    stored = path.parent.with_name("part_metadata_v1_stored") / path.name
    kept = upgraded(json.loads(stored.read_text(encoding="utf-8")))
    assert kept["identity"] == result["identity"]
    assert kept.get("geometry") == result.get("geometry")


@pytest.mark.parametrize("worker", ["inventor", "solidedge", "solidworks", "nx"])
def test_equal_components_share_one_definition(worker) -> None:
    assembly = upgraded(load(f"{worker}-assembly"))["assembly"]
    assert len(assembly["definitions"]) == 1
    assert [row["id"] for row in assembly["components"]] == ["1", "2", "3"]
    assert len({row["definition_id"] for row in assembly["components"]}) == 1
    if worker != "solidworks":
        assert assembly["components"][2]["bom"]["included"] is False


def test_placements_with_different_facts_keep_their_own_definition() -> None:
    metadata = load("solidworks-assembly")
    metadata["assembly"]["components"][1]["material"] = "Brass"
    assembly = upgraded(metadata)["assembly"]
    assert [row["material"] for row in assembly["definitions"]] == ["6061", "Brass"]
    first, second, third = (row["definition_id"] for row in assembly["components"])
    assert first == third != second


def test_placements_are_kept_only_when_the_worker_says_how_to_read_them() -> None:
    known = upgraded(load("solidedge-assembly"))
    assert len(known["assembly"]["components"][0]["transform"]) == 16
    unknown = upgraded(load("inventor-assembly"))
    assert "transform" not in unknown["assembly"]["components"][0]
    assert [row["code"] for row in unknown["quality"]["warnings"]] == ["PLACEMENT_UNKNOWN"]


def test_solidworks_bom_identity_survives() -> None:
    metadata = load("solidworks-assembly")
    sent = metadata["assembly"]["components"][0]
    bom = upgraded(metadata)["assembly"]["components"][0]["bom"]
    assert bom["key"] == sent["bom_occurrence_key"]
    assert bom["aliases"] == sent["bom_occurrence_aliases"]


def test_parameters_use_one_unit_system_and_keep_the_edit_value() -> None:
    creo = {row["name"]: row for row in upgraded(load("creo-part"))["parameters"]}
    assert creo["L"]["value"] == 50.8 and creo["L"]["unit"] == "mm"
    assert (creo["L"]["source_value"], creo["L"]["source_unit"]) == (2, "in")
    assert creo["PART_NUMBER"]["text"] == "P-1" and "value" not in creo["PART_NUMBER"]
    inventor = upgraded(load("inventor-part"))["parameters"]
    assert inventor == [
        {
            "name": "d0",
            "value": 10,
            "unit": "mm",
            "expression": "10 mm",
            "role": "model",
            "key": True,
            "editable": True,
        }
    ]


def test_an_unknown_parameter_unit_is_not_taken_for_a_number() -> None:
    metadata = load("nx-part")
    metadata["parameters"][0]["unit"] = "furlong"
    row = upgraded(metadata)["parameters"][0]
    assert "value" not in row and (row["source_value"], row["source_unit"]) == (10, "furlong")


def test_nx_annotations_and_sheet_bodies_get_their_place() -> None:
    metadata = load("nx-part")
    metadata["geometry"]["topology"] = {"solid_count": 1, "shell_count": 2}
    metadata["native"]["bodies"] = [{"kind": kind} for kind in ("solid", "sheet", "sheet")]
    result = upgraded(metadata)
    assert result["pmi"] == [
        {"id": "pmi1", "type": "DIMENSION", "text": "10", "value": 10, "unit": "mm"}
    ]
    assert result["geometry"]["topology"] == {"solid_count": 1, "sheet_body_count": 2}


def drawing_with(*entities: dict, **drawing) -> dict:
    metadata = load("inventor-drawing")
    metadata["drawings"][0]["entities"] = [
        {"stable_id": f"e{index}", "page": 1, **entity} for index, entity in enumerate(entities)
    ]
    metadata["drawings"][0].update(drawing)
    return upgraded(metadata)["drawings"][0]


def test_tolerances_become_one_record() -> None:
    drawing = drawing_with(
        {
            "type": "DIMENSION", "value": "1", "unit": "in", "dimension_kind": "linear",
            "tolerance": {"enabled": True, "upper": "0.1", "lower": -0.2},
        },
        {"type": "DIMENSION", "tolerance": {"enabled": True, "symmetric": True, "upper": 0.5}},
        {"type": "DIMENSION", "tolerance": {"enabled": False, "upper": 0, "lower": 0}},
        {"type": "DIMENSION", "tolerance": "H7"},
        {"type": "GDT", "symbol_kind": "geometric_tolerance"},
        {"type": "GDT", "symbol_kind": "datum_feature"},
        {"type": "TOLERANCE", "text": "Position 0.1"},
        tolerance_coverage_complete=True,
    )  # fmt: skip
    inch, symmetric, none, fit, frame, datum, old = drawing["entities"]
    assert (inch["value"], inch["upper"], inch["lower"]) == (25.4, 2.54, -5.08)
    assert (symmetric["upper"], symmetric["lower"]) == (0.5, -0.5)
    assert not {"upper", "lower", "tolerance_text"} & none.keys()
    assert fit["tolerance_text"] == "H7"
    assert [frame["type"], datum["type"], old["type"]] == ["GDT", "DATUM", "GDT"]
    assert drawing["tolerances_complete"] is True


@pytest.mark.parametrize(
    "entity",
    [
        {"type": "GDT"},
        {"type": "DIMENSION", "tolerance": {"format": "?"}},
        {"type": "DIMENSION", "tolerance": True},
    ],
)
def test_an_unclear_tolerance_makes_the_coverage_incomplete(entity) -> None:
    drawing = drawing_with(entity, tolerance_coverage_complete=True)
    assert drawing["tolerances_complete"] is False


def test_sheets_and_title_block_belong_to_the_drawing() -> None:
    metadata = load("solidedge-drawing")
    metadata["properties"]["title_block_part_number"] = "P-1"
    result = upgraded(metadata)
    drawing = result["drawings"][0]
    assert [sheet["id"] for sheet in drawing["sheets"]] == ["s1"]
    assert drawing["title_block"] == {"PartNumber": "P-1"}
    assert "properties" not in result
    assert "drawing_sheets" not in result["native"]


def test_related_drawings_keep_their_own_sheets() -> None:
    from modelryx.services.processing import merge_related_drawing_metadata

    result = merge_related_drawing_metadata(
        upgraded(load("inventor-part")),
        {
            "drawings": [
                {"source": "a.idw", "file": "a.pdf", "sheets": [{"id": "x", "name": "A"}]},
                {"source": "b.idw", "file": "b.pdf", "sheets": [{"name": "B"}]},
            ]
        },
    )
    assert result["identity"]["kind"] == "part"
    assert [[s["name"] for s in d["sheets"]] for d in result["drawings"]] == [["A"], ["B"]]


def test_freecad_data_that_modelryx_uses_leaves_native() -> None:
    metadata = load("creo-part")
    metadata["source"]["system"] = "freecad"
    metadata["features"]["items"].append(
        {
            "type": "POCKET",
            "persistent_id": "Pocket",
            "properties": {"native_type": "PartDesign::Pocket"},
        }
    )
    metadata["native"] = {
        "configurations": {"active": "Long", "variants": ["Long", "Short"]},
        "sketches": [{"name": "Sketch", "constraints": [{"index": 0, "value": 5.0}]}],
        "parameter_graph": {"edges": [{"source": "a", "target": "b"}], "cycles": []},
        "reference_geometry": [{"name": "Plane", "kind": "plane"}],
        "link_arrays": [{"status": "unavailable"}],
        "document_health": {"state": "ok"},
    }  # fmt: skip
    result = upgraded(metadata)
    assert result["configurations"] == [
        {"kind": "configuration", "active": "Long", "available": ["Long", "Short"]}
    ]
    assert result["sketches"][0]["constraints"] == [{"index": 0, "value": 5.0}]
    assert result["parameter_links"] == {"edges": [{"source": "a", "target": "b"}]}
    assert result["reference_geometry"] == [{"name": "Plane", "kind": "plane"}]
    assert result["features"]["items"][1] == {
        "id": "Pocket",
        "type": "EXTRUSION",
        "operation": "cut",
        "native_type": "PartDesign::Pocket",
    }
    assert "ARRAY_GEOMETRY_UNVERIFIED" in {row["code"] for row in result["quality"]["warnings"]}
    assert set(result["native"]) == {"link_arrays", "document_health"}


def tree_row(identity, parent, node, name, role="structural") -> dict:
    return {
        "occurrenceId": identity, "parentOccurrenceId": parent, "partId": f"part-{identity}",
        "nodeType": node, "name": name, "source": {"occurrenceRole": role},
    }  # fmt: skip


def test_the_model_tree_is_not_taken_for_components() -> None:
    metadata = load("creo-part")
    metadata["identity"]["kind"] = "assembly"
    metadata["assembly"] = {"is_assembly": True, "instance_count": 3}
    metadata["native"] = {
        "occurrences": [
            tree_row("file", None, "assembly", "drive"),
            tree_row("drive", "file", "assembly", "Drive"),
            tree_row("body", "drive", "body", "Housing"),
            tree_row("sketch", "body", "part", "Sketch", "navigation"),
            tree_row("group", "drive", "assembly", "Bolts"),
            tree_row("bolt", "group", "part", "Bolt"),
            tree_row("joints", "drive", "assembly", "Joints"),
            tree_row("joint", "joints", "joint", "Fixed"),
            tree_row("plane", "drive", "reference", "XY"),
        ]
    }

    assembly = upgraded(metadata)["assembly"]

    assert [(row["name"], row.get("parent_id")) for row in assembly["components"]] == [
        ("Housing", None),
        ("Bolts", None),
        ("Bolt", "group"),
    ]

    metadata["identity"]["kind"] = "part"
    metadata["assembly"] = {"is_assembly": False}
    assert "assembly" not in upgraded(metadata)


def test_parameters_of_different_objects_can_have_the_same_native_name() -> None:
    metadata = load("creo-part")
    rows = [
        {"name": "Pad.Length", "native_name": "Length", "value": 5, "unit": "mm"},
        {"name": "Box.Length", "native_name": "Length", "value": 7, "unit": "mm"},
        {"name": "Thickness", "native_name": "Sheet.A1", "value": 2, "unit": "mm"},
    ]
    rows = [{**row, "is_key": True, "is_user": True} for row in rows]
    metadata["parameters"] = rows
    metadata["native"] = {"parameters": rows}

    parameters = upgraded(metadata)["parameters"]

    assert [(row["name"], row["value"]) for row in parameters] == [
        ("Pad.Length", 5),
        ("Box.Length", 7),
        ("Sheet.A1", 2),
    ]


def test_large_diagnostic_data_is_left_out_with_a_warning() -> None:
    metadata = load("inventor-part")
    metadata["native"]["dump"] = "x" * 300_000
    result = upgraded(metadata)
    assert "native" not in result
    assert result["quality"]["warnings"][-1]["code"] == "NATIVE_TOO_LARGE"


def test_only_version_1_can_be_converted() -> None:
    with pytest.raises(ValueError, match="1.0"):
        upgrade_part_metadata(example("part"))
