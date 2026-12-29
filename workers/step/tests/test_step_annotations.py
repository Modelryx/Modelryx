"""Dimensions, tolerances and notes from STEP files, see fixtures/pmi/README.md."""

import gzip
import json
import struct
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

from annotation_glb import write_annotation_glb  # noqa: E402
from step_annotations import Annotations, Picture, has_annotations, read_annotations  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "pmi"


def read(tmp_path: Path, name: str) -> Annotations:
    path = tmp_path / f"{name}.stp"
    path.write_bytes(gzip.decompress((FIXTURES / f"{name}.stp.gz").read_bytes()))
    return read_annotations(path)


def without(entry: dict, *names: str) -> dict:
    return {k: v for k, v in entry.items() if k not in ("id", "picture", *names)}


def by_name(annotations: Annotations) -> dict[str, dict]:
    return {entry["name"]: without(entry, "name") for entry in annotations.entries}


def test_reads_everything_that_inventor_writes(tmp_path: Path) -> None:
    annotations = read(tmp_path, "inventor-part-mm")
    mm = {"unit": "mm", "decimals": 2}
    assert by_name(annotations) == {
        "Linear Dimension 1": {
            "type": "DIMENSION", "subtype": "linear_distance", "value": 100, **mm,
            "lower": -0.2, "upper": 0.2,
        },
        "Linear Dimension 2": {
            "type": "DIMENSION", "subtype": "linear_distance", "value": 20, **mm, "basic": True,
        },
        "Diameter Dimension 1": {
            "type": "DIMENSION", "subtype": "diameter", "value": 12, **mm, "fit": "H7",
        },
        # Both limits are above the size. The STEP library reads +0.05/-0.02.
        "Diameter Dimension 2": {
            "type": "DIMENSION", "subtype": "diameter", "value": 20, **mm,
            "lower": 0.02, "upper": 0.05,
        },
        "Feature Control Frame 1": {
            "type": "GDT", "subtype": "position", "value": 0.2, **mm, "zone": "diameter",
            "modifiers": ["maximum_material_requirement"],
            "datums": [{"label": "A"}, {"label": "B"}, {"label": "C"}],
        },
        "Feature Control Frame 2": {
            "type": "GDT", "subtype": "perpendicularity", "value": 0.1, **mm, "zone": "diameter",
            "datums": [{"label": "A"}],
        },
        "Feature Control Frame 3": {
            "type": "GDT", "subtype": "flatness", "value": 0.05, **mm,
        },
        "Datum Identifier 1 (A)": {"type": "DATUM", "subtype": "feature", "text": "A"},
        "Datum Identifier 2 (B)": {"type": "DATUM", "subtype": "feature", "text": "B"},
        "Datum Identifier 3 (C)": {"type": "DATUM", "subtype": "feature", "text": "C"},
        "Leader Text 1": {"type": "NOTE", "text": "Mark part number here"},
        "General Note 1": {
            "type": "NOTE", "subtype": "general", "text": "Remove sharp edges 0.3 max.",
        },
        # A surface finish symbol has no values in the file.
        "Surface Texture 1": {"type": "OTHER"},
    }
    assert annotations.warnings == []
    assert len({entry["id"] for entry in annotations.entries}) == 13
    assert len(annotations.pictures) == 13
    # A distance has two faces, a hole one, and a general note none.
    faces = {
        entry["name"]: len(annotations.faces.get(entry["id"], ()))
        for entry in annotations.entries
    }
    assert (faces["Linear Dimension 1"], faces["Diameter Dimension 1"]) == (2, 1)
    assert faces["General Note 1"] == 0


def test_pictures_are_in_millimeters_and_know_how_they_are_read(tmp_path: Path) -> None:
    places = []
    for name in ("inventor-part-mm", "inventor-part-inch"):
        annotations = read(tmp_path, name)
        entry = next(e for e in annotations.entries if e.get("name") == "Linear Dimension 1")
        picture = annotations.pictures[entry["picture"]]
        # It is written at the height of the upper face, 20 mm, to be read from above.
        low, high = picture.bounds()
        assert (low[2], high[2]) == pytest.approx((20, 20), abs=0.01)
        assert (low[0], high[0]) == pytest.approx((0, 100), abs=0.01)
        assert picture.normal == [0, 0, 1]
        assert picture.right == [1, 0, 0]
        assert picture.lines and picture.triangles
        places.append((low, high))
    # Inventor draws the two standards a little differently.
    assert np.allclose(places[0], places[1], atol=3)


def test_inches_become_millimeters_and_stay_known(tmp_path: Path) -> None:
    entries = by_name(read(tmp_path, "inventor-part-inch"))
    boss = entries["Diameter Dimension 2"]
    assert (boss["value"], boss["unit"], boss["source_unit"]) == (20, "mm", "in")
    assert boss["source_value"] == pytest.approx(20 / 25.4)
    assert (boss["lower"], boss["upper"]) == pytest.approx((0.02, 0.05))


def test_an_assembly_has_only_its_own_annotations(tmp_path: Path) -> None:
    annotations = read(tmp_path, "inventor-assembly")
    assert [without(entry) for entry in annotations.entries] == [{
        "type": "DIMENSION", "subtype": "linear_distance", "value": 250, "unit": "mm",
        "decimals": 2, "lower": -0.5, "upper": 0.5, "name": "Linear Dimension 1",
    }]
    low, high = annotations.pictures[annotations.entries[0]["picture"]].bounds()
    assert (low[0], high[0]) == pytest.approx((0, 250), abs=0.01)


def test_reads_the_values_of_nist_test_case_1(tmp_path: Path) -> None:
    """As they are drawn in the definition of the test case, CTC 01."""
    annotations = read(tmp_path, "nist-ctc-01")
    sizes = sorted(
        (e["value"], e.get("lower"), e.get("upper"))
        for e in annotations.entries
        if e["type"] == "DIMENSION" and "lower" in e
    )
    assert sizes == [
        (20, -0.1, 0.05), (20, -0.05, 0.1), (25, -0.15, 0.15), (35, -0.2, 0), (35, 0, 0.2),
        (60, -0.5, 0.5),
    ]
    assert next(e["unit"] for e in annotations.entries if e.get("subtype") == "angle") == "deg"
    tolerances = sorted(
        (e["subtype"], e["value"], "".join(d["label"] for d in e.get("datums", ())))
        for e in annotations.entries
        if e["type"] == "GDT"
    )
    assert tolerances == [
        ("flatness", 0.2, ""), ("perpendicularity", 1.5, "A"), ("position", 0.75, "ABC"),
        ("position", 0.75, "ABC"), ("surface_profile", 0.5, "A"), ("surface_profile", 1.25, "ABC"),
    ]
    assert len(annotations.pictures) == 23


def test_draws_curves_and_reads_datum_targets(tmp_path: Path) -> None:
    annotations = read(tmp_path, "nist-ctc-05")
    # This file draws with polylines, not with triangles.
    assert len(annotations.pictures) == 22
    assert all(p.lines and not p.triangles for p in annotations.pictures.values())
    targets = {e["text"] for e in annotations.entries if e.get("subtype") == "target"}
    assert targets == {"C1", "D1"}
    assert {e["subtype"] for e in annotations.entries if e["type"] == "GDT"} == {
        "circular_runout", "total_runout", "perpendicularity", "straightness", "concentricity",
        "roundness",
    }


# A model in inches: one frame with two rows, whose picture is placed with a turn and a shift.
COMPOSITE = """
#1=(CONVERSION_BASED_UNIT('INCH',#2)LENGTH_UNIT()NAMED_UNIT(#4));
#2=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#3);
#3=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));
#5=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT((#1))
REPRESENTATION_CONTEXT('',''));
#6=PRODUCT_DEFINITION('','',$,$);
#7=PRODUCT_DEFINITION_SHAPE('','',#6);
#8=SHAPE_ASPECT('','',#7,.T.);
#10=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.05),#1);
#11=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.02),#1);
#12=DATUM('','',#7,.F.,'H');
#13=DATUM('','',#7,.F.,'J');
#14=DATUM_REFERENCE_ELEMENT('',$,#7,.F.,#12,
(SIMPLE_DATUM_REFERENCE_MODIFIER(.MAXIMUM_MATERIAL_REQUIREMENT.)));
#15=DATUM_REFERENCE_ELEMENT('',$,#7,.F.,#13,
(SIMPLE_DATUM_REFERENCE_MODIFIER(.MAXIMUM_MATERIAL_REQUIREMENT.)));
#16=DATUM_REFERENCE_COMPARTMENT('',$,#7,.F.,COMMON_DATUM_LIST((#14,#15)),$);
#17=DATUM_SYSTEM('',$,#7,.F.,(#16));
#20=(GEOMETRIC_TOLERANCE('','',#10,#8)GEOMETRIC_TOLERANCE_WITH_DATUM_REFERENCE((#17))
POSITION_TOLERANCE());
#21=(GEOMETRIC_TOLERANCE('','',#11,#8)GEOMETRIC_TOLERANCE_WITH_DATUM_REFERENCE((#17))
POSITION_TOLERANCE());
#22=GEOMETRIC_TOLERANCE_RELATIONSHIP('composite','',#20,#21);
#30=DRAUGHTING_MODEL('',(#31),#5);
#31=DRAUGHTING_CALLOUT('Frame',(#32));
#32=TESSELLATED_ANNOTATION_OCCURRENCE('Frame',(),#33);
#33=(GEOMETRIC_REPRESENTATION_ITEM()REPOSITIONED_TESSELLATED_ITEM(#34)REPRESENTATION_ITEM('')
TESSELLATED_GEOMETRIC_SET((#38,#39))TESSELLATED_ITEM());
#34=AXIS2_PLACEMENT_3D('',#35,#36,#37);
#35=CARTESIAN_POINT('',(10.,0.,0.));
#36=DIRECTION('',(0.,0.,-1.));
#37=DIRECTION('',(0.,1.,0.));
#38=TESSELLATED_CURVE_SET('',#40,((1,2)));
#39=COMPLEX_TRIANGULATED_SURFACE_SET('',#40,4,((0.,0.,1.)),(),((1,2,3,4)),((1,2,3)));
#40=COORDINATES_LIST('',4,((0.,0.,0.),(1.,0.,0.),(0.,1.,0.),(1.,1.,0.)));
#41=DRAUGHTING_MODEL_ITEM_ASSOCIATION('','',#20,#30,#31);
"""


def read_text(tmp_path: Path, text: str) -> Annotations:
    path = tmp_path / "model.stp"
    path.write_text(text, encoding="utf-8")
    return read_annotations(path)


def test_places_pictures_and_shares_them_between_the_rows_of_a_frame(tmp_path: Path) -> None:
    annotations = read_text(tmp_path, COMPOSITE)
    datums = [{"label": "H-J", "modifiers": ["maximum_material_requirement"]}]
    assert [(e["source_value"], e["source_unit"], e["datums"], e["picture"]) for e in annotations.entries] == [
        (0.05, "in", datums, "picture-31"), (0.02, "in", datums, "picture-31"),
    ]
    picture = annotations.pictures["picture-31"]
    # The x axis of the picture is y in the model, and its y axis is x. 10 in are 254 mm.
    assert np.allclose(picture.lines[0], [[254, 0, 0], [254, 25.4, 0]])
    assert np.allclose(picture.vertices[0][2], [279.4, 0, 0])
    assert picture.triangles[0].tolist() == [[0, 1, 2], [2, 1, 3], [0, 1, 2]]


def test_one_bad_annotation_does_not_cost_the_others(tmp_path: Path) -> None:
    broken = COMPOSITE.replace("LENGTH_MEASURE(0.05)", "LENGTH_MEASURE('?')")
    annotations = read_text(tmp_path, broken)
    assert [entry["source_value"] for entry in annotations.entries] == [0.02]
    assert annotations.warnings == ["PMI: 1 × annotation could not be read."]
    # Nor does a link that leads nowhere.
    links = "#50=PLUS_MINUS_TOLERANCE();\n#51=TOLERANCE_ZONE('');"
    annotations = read_text(tmp_path, COMPOSITE + links)
    assert [entry["source_value"] for entry in annotations.entries] == [0.05, 0.02]
    assert annotations.warnings == ["PMI: 2 × link could not be read."]
    unreadable = COMPOSITE.replace("COORDINATES_LIST('',4,((0.,0.,0.),", "COORDINATES_LIST('',4,((")
    annotations = read_text(tmp_path, unreadable)
    assert [entry["source_value"] for entry in annotations.entries] == [0.05, 0.02]
    assert "picture" not in annotations.entries[0]


def test_equal_annotations_without_a_picture_are_one_with_a_count(tmp_path: Path) -> None:
    text = COMPOSITE.replace("#41=", "#99=").replace("DRAUGHTING_MODEL_ITEM_ASSOCIATION", "OTHER")
    text = text.replace("LENGTH_MEASURE(0.02)", "LENGTH_MEASURE(0.05)")
    entries = read_text(tmp_path, text).entries
    assert [(e["type"], e.get("count")) for e in entries] == [("GDT", 2), ("OTHER", None)]


def test_pictures_away_from_the_model_are_left_out() -> None:
    def picture(name: str, at: float) -> Picture:
        return Picture(name, lines=[np.array([[at, 0, 0], [at + 10, 0, 0]], dtype=float)])

    annotations = Annotations(
        entries=[
            {"id": "1", "type": "NOTE", "picture": "near"},
            {"id": "2", "type": "NOTE", "picture": "corner of the window"},
            {"id": "3", "type": "GDT", "picture": "elsewhere"},
        ],
        pictures={
            p.id: p
            for p in (picture("near", 150), picture("corner of the window", 400),
                      picture("elsewhere", 9000))
        },
    )
    annotations.keep_near(np.zeros(3), np.array([100.0, 0, 0]))
    assert list(annotations.pictures) == ["near"]
    assert ["picture" in entry for entry in annotations.entries] == [True, False, False]
    # A note in the corner of the window is nothing to worry about.
    assert annotations.warnings == ["PMI: 1 × picture is not at the model."]


def test_files_without_annotations_are_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "plain.stp"
    path.write_text("ISO-10303-21;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\n", encoding="utf-8")
    assert not has_annotations(path)
    assert read_annotations(path) == Annotations()
    path.write_bytes(b"")
    assert not has_annotations(path)


def test_writes_pictures_and_faces_as_glb(tmp_path: Path) -> None:
    annotations = read_text(tmp_path, COMPOSITE)
    triangle = (np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=float), np.array([[0, 1, 2]]))
    path = tmp_path / "pmi.glb"
    faces = {"pmi-20": triangle, "pmi-21": triangle}
    assert write_annotation_glb(annotations.pictures.values(), faces, path)
    data = path.read_bytes()
    magic, version, length, size, kind = struct.unpack_from("<4sIII4s", data)
    assert (magic, version, length, kind) == (b"glTF", 2, len(data), b"JSON")
    document = json.loads(data[20 : 20 + size])
    root, *nodes = document["nodes"]
    assert root["scale"] == [0.001, 0.001, 0.001]
    extras = [node["extras"]["modelryx"] for node in nodes if "extras" in node]
    assert extras[0] == {"picture": "picture-31", "center": [266.7, 12.7, 0]}
    assert extras[1:] == [{"faces": "pmi-20"}, {"faces": "pmi-21"}]
    # Lines and triangles; the two annotations share their face.
    assert [mesh["primitives"][0]["mode"] for mesh in document["meshes"]] == [1, 4, 4]
    assert document["buffers"][0]["byteLength"] == len(data) - 28 - size
    assert not write_annotation_glb([], {}, tmp_path / "nothing.glb")
    assert not (tmp_path / "nothing.glb").exists()
