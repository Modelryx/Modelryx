"""The views that a CAD system saved with its annotations, see fixtures/pmi/README.md."""

import gzip
import re
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

from step_annotations import Annotations, read_annotations  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "pmi"
CORNER = [0.57735, -0.57735, 0.57735]


@pytest.fixture(scope="module")
def inventor() -> str:
    return gzip.decompress((FIXTURES / "inventor-views.stp.gz").read_bytes()).decode("utf-8")


def read(tmp_path: Path, text: str) -> Annotations:
    path = tmp_path / "model.stp"
    path.write_bytes(text.encode("utf-8"))
    return read_annotations(path)


def with_line(text: str, line: str) -> str:
    return line.join(text.rsplit("ENDSEC;", 1)[:1]) + line + "\nENDSEC;\nEND-ISO-10303-21;\n"


def summary(annotations: Annotations) -> dict[str, list[str]]:
    names = {entry["stable_id"]: entry["name"] for entry in annotations.entries}
    return {view["name"]: [names[i] for i in view["annotations"]] for view in annotations.views}


def test_published_views_of_inventor(tmp_path: Path, inventor: str) -> None:
    annotations = read(tmp_path, inventor)
    # Without "[Primary]", which shows everything.
    assert summary(annotations) == {
        "Holes": [
            "Diameter Dimension 1", "Diameter Dimension 2", "Feature Control Frame 3",
            "Feature Control Frame 2", "Feature Control Frame 1",
        ],
        "Datums from below": [
            "Datum Identifier 1 (A)", "Datum Identifier 2 (B)", "Datum Identifier 3 (C)",
        ],
        "Cut": ["Linear Dimension 2", "Linear Dimension 1"],
    }
    holes, below, side = annotations.views
    assert holes["direction"] == pytest.approx(CORNER, abs=1e-3)
    assert (below["direction"], below["up"]) == ([0, 0, -1], "y")
    assert (side["direction"], side["up"]) == ([1, 0, 0], "z")
    assert len({view["stable_id"] for view in annotations.views}) == 3
    # Inventor does not write the cut.
    assert not any("section" in view for view in annotations.views)
    assert annotations.warnings == []


def test_a_datum_has_its_own_label_not_the_frame_above_it(tmp_path: Path, inventor: str) -> None:
    annotations = read(tmp_path, inventor)
    assert len(annotations.entries) == 13
    [datum] = [entry for entry in annotations.entries if entry.get("text") == "A"]
    assert datum["name"] == "Datum Identifier 1 (A)"
    flatness = next(e for e in annotations.entries if e.get("subtype") == "flatness")
    assert flatness["picture"] != datum["picture"]
    # The only symbol without values is the surface finish.
    assert [e["name"] for e in annotations.entries if e["type"] == "OTHER"] == ["Surface Texture 1"]


def test_views_of_another_cad_system(tmp_path: Path) -> None:
    text = gzip.decompress((FIXTURES / "nist-ctc-05.stp.gz").read_bytes()).decode("utf-8")
    annotations = read(tmp_path, text)
    views = [(v["name"], len(v["annotations"]), v["up"]) for v in annotations.views]
    assert views == [("MBD_A", 13, "y"), ("MBD_B", 10, "y")]
    assert annotations.views[1]["direction"] == pytest.approx([-0.58, 0.40, -0.71], abs=0.01)


@pytest.fixture(scope="module")
def assembly() -> str:
    file = FIXTURES / "inventor-assembly-views.stp.gz"
    return gzip.decompress(file.read_bytes()).decode("utf-8")


def hidden_parts(annotations: Annotations) -> dict[str, list]:
    names = {view["stable_id"]: view["name"] for view in annotations.views}
    return {names[number]: paths for number, paths in annotations.hidden_parts.items()}


def test_a_view_of_an_assembly_hides_a_part(tmp_path: Path, assembly: str) -> None:
    annotations = read(tmp_path, assembly)
    assert [view["name"] for view in annotations.views] == ["Both parts", "One part"]
    # The part is hidden in the saved assembly as well, which is not a matter of the view.
    assert hidden_parts(annotations) == {"One part": [[["inv_mm:2"]]]}
    assert annotations.warnings == []


def test_a_hidden_part_in_a_subassembly(tmp_path: Path, assembly: str) -> None:
    # The part becomes a part of a subassembly "Frame:1", whose placement comes last in the file.
    text, count = re.subn(
        r"(#39=NEXT_ASSEMBLY_USAGE_OCCURRENCE\('inv_mm:2',)'inv_mm:2','inv_mm:2',#1070,",
        r"\1'','',#90010,",
        assembly,
    )
    text, contexts = re.subn(r"(#1066,#651,\(#215,\s*#35)\)\);", r"\1,#90001));", text)
    assert (count, contexts) == (1, 1)
    lines = (
        "#90001=(REPRESENTATION_RELATIONSHIP($,$,#1066,#1065)"
        "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#33)SHAPE_REPRESENTATION_RELATIONSHIP());\n"
        "#90002=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#90001,#90003);\n"
        "#90003=PRODUCT_DEFINITION_SHAPE($,$,#90004);\n"
        "#90004=NEXT_ASSEMBLY_USAGE_OCCURRENCE('Frame:1','Frame:1','',#1070,#90010,$);\n"
        "#90010=PRODUCT_DEFINITION('Frame','',#1073,#1067);\n"
    )
    annotations = read(tmp_path, with_line(text, lines))
    assert hidden_parts(annotations) == {"One part": [[["Frame:1"], ["inv_mm:2"]]]}
    # If the subassembly is hidden as well, its parts need no mention.
    whole = (
        "#90011=CONTEXT_DEPENDENT_OVER_RIDING_STYLED_ITEM('',(#1094),#1065,#651,(#215,#90001));\n"
        "#90012=INVISIBILITY((#90011));\n"
    )
    more = re.sub(r"(DRAUGHTING_MODEL\('One part',\()", r"\1#90011,", text)
    annotations = read(tmp_path, with_line(more, lines + whole))
    assert hidden_parts(annotations) == {"One part": [[["Frame:1"]]]}
    # Without the way to it, no part is hidden instead of a wrong one.
    annotations = read(tmp_path, with_line(text, lines.replace("$,$,#90004", "$,$,#90005")))
    assert hidden_parts(annotations) == {}
    assert annotations.warnings == ["PMI: 1 × hidden part of a view could not be read."]
    assert [view["name"] for view in annotations.views] == ["Both parts", "One part"]


@pytest.mark.parametrize(
    "planes, normal, section",
    [
        ("#90001", "1.,0.,0.", {"axis": "x", "position_mm": 30, "removed": "above"}),
        ("#90001", "-1.,0.,0.", {"axis": "x", "position_mm": 30, "removed": "below"}),
        ("#90001", "0.,0.,1.", {"axis": "z", "position_mm": 5, "removed": "above"}),
        # The viewer cannot show these.
        ("#90001", "1.,1.,0.", None),
        ("#90001,#90001", "1.,0.,0.", None),
    ],
)
def test_a_cut(tmp_path: Path, inventor: str, planes: str, normal: str, section) -> None:
    camera = r"CAMERA_MODEL_D3\('Cut',(#\d+),(#\d+)\)"
    clipped = rf"CAMERA_MODEL_D3_MULTI_CLIPPING('Cut',\1,\2,({planes}))"
    text, count = re.subn(camera, clipped, inventor)
    assert count == 1
    plane = (
        "#90001=PLANE('',#90002);\n#90002=AXIS2_PLACEMENT_3D('',#90003,#90004,$);\n"
        f"#90003=CARTESIAN_POINT('',(30.,10.,5.));\n#90004=DIRECTION('',({normal}));\n"
    )
    annotations = read(tmp_path, with_line(text, plane))
    view = annotations.views[-1]
    assert view["name"] == "Cut" and view.get("section") == section
    problems = [] if section else ["PMI: 1 × cut of a view could not be read."]
    assert annotations.warnings == problems


def test_copies_and_equal_names(tmp_path: Path, inventor: str) -> None:
    model = re.search(r"DRAUGHTING_MODEL\('Cut',(\([^)]*\)),(#\d+)\)", inventor)
    holes = re.search(r"DRAUGHTING_MODEL\('Holes',(\([^)]*\)),(#\d+)\)", inventor)
    lines = (
        # A copy, and the same picture under a name of its own.
        f"#90001=DRAUGHTING_MODEL('Cut(Work)',{model[1]},{model[2]});\n"
        f"#90004=DRAUGHTING_MODEL('Side',{model[1]},{model[2]});\n"
        # Another picture under the same name, and one without annotations.
        f"#90002=DRAUGHTING_MODEL('Cut',{holes[1].replace('#23', '#24')},{holes[2]});\n"
        f"#90003=DRAUGHTING_MODEL('Front',(#23),{holes[2]});\n"
    )
    names = [view["name"] for view in read(tmp_path, with_line(inventor, lines)).views]
    assert names == ["Holes", "Datums from below", "Cut", "Side", "Cut (2)"]


def test_the_default_view_is_better_than_none(tmp_path: Path, inventor: str) -> None:
    only = re.sub(r"#(23|24|25)=CAMERA_MODEL_D3", r"#\1=PLANE", inventor)
    [view] = read(tmp_path, only).views
    assert view["name"] == "[Primary]" and len(view["annotations"]) == 13


def test_a_broken_view_does_not_cost_the_others(tmp_path: Path, inventor: str) -> None:
    broken = re.sub(r"CAMERA_MODEL_D3\('Holes',#\d+", "CAMERA_MODEL_D3('Holes',$", inventor)
    annotations = read(tmp_path, broken)
    assert list(summary(annotations)) == ["Datums from below", "Cut"]
    assert len(annotations.entries) == 13
    assert annotations.warnings == ["PMI: 1 × view could not be read."]


def sides(annotations: Annotations) -> dict[str, float]:
    """How much each annotation of the view "Holes" faces the reader."""
    view = annotations.views[0]
    pictures = {e["stable_id"]: e["picture"] for e in annotations.entries}
    names = {e["stable_id"]: e["name"] for e in annotations.entries}
    result = {}
    for identifier in view["annotations"]:
        normal = annotations.pictures[pictures[identifier]].normal
        result[names[identifier]] = float(np.dot(normal, view["direction"])) if normal else 0.0
    return result


def reverse_planes(text: str, wanted: int) -> tuple[str, int]:
    """Turns the planes of the first annotations over: their text is then read from behind."""
    step = {int(n): body for n, body in re.findall(r"#(\d+)=\s*([^;]*);", text)}
    changed, extra = 0, []
    for number, body in step.items():
        if not body.startswith("ANNOTATION_PLANE") or changed == wanted:
            continue
        plane = int(re.search(r"\),\s*#(\d+)", body)[1])
        place = int(re.search(r"#(\d+)", step[plane])[1])
        origin, axis, reference = re.findall(r"#(\d+)", step[place])
        x, y, z = (-float(v) for v in re.search(r"\(([^()]*)\)", step[int(axis)])[1].split(","))
        first = 91000 + 10 * changed
        extra.append(
            f"#{first}=PLANE('',#{first + 1});\n"
            f"#{first + 1}=AXIS2_PLACEMENT_3D('',#{origin},#{first + 2},#{reference});\n"
            f"#{first + 2}=DIRECTION('',({x},{y},{z}));\n"
        )
        head = re.escape(f"#{number}=") + r"[^;]*?\),\s*"
        text = re.sub(rf"({head})#{plane}\b", rf"\g<1>#{first}", text, count=1)
        changed += 1
    return with_line(text, "".join(extra)), changed


def test_a_file_whose_planes_have_the_wrong_side(tmp_path: Path, inventor: str) -> None:
    right = sides(read(tmp_path, inventor))
    assert min(right.values()) > 0.5
    # Most of them reversed: that is how the file is written, so it is put right.
    text, count = reverse_planes(inventor, 100)
    assert count == 13
    assert sides(read(tmp_path, text)) == pytest.approx(right, abs=1e-3)
    # A single one was placed like that by the designer.
    text, _ = reverse_planes(inventor, 1)
    annotations = read(tmp_path, text)
    normals = [p.normal for p in annotations.pictures.values()]
    before = [p.normal for p in read(tmp_path, inventor).pictures.values()]
    assert sum(a != b for a, b in zip(normals, before, strict=True)) == 1


def test_a_camera_behind_its_annotations_is_turned_round(tmp_path: Path, inventor: str) -> None:
    text = re.sub(r"CAMERA_MODEL_D3\('Holes',#\d+", "CAMERA_MODEL_D3('Holes',#90001", inventor)
    # It looks at the holes from below. Everything that it shows is written on the other side.
    place = (
        "#90001=AXIS2_PLACEMENT_3D('',#90002,#90003,#90004);\n"
        "#90002=CARTESIAN_POINT('',(0.,0.,-500.));\n#90003=DIRECTION('',(0.,0.,1.));\n"
        "#90004=DIRECTION('',(1.,0.,0.));\n"
    )
    annotations = read(tmp_path, with_line(text, place))
    assert annotations.views[0]["direction"] == [0, 0, 1]
    # The frame of the flatness is read from the front, so it says nothing about above or below.
    assert sorted(sides(annotations).values()) == pytest.approx([0, 1, 1, 1, 1])
