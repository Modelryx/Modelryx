"""What a CAD system hides is left out of the STEP file that the library reads."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

import step_visibility  # noqa: E402
from step_text import StepText  # noqa: E402
from step_visibility import write_visible  # noqa: E402

# A solid, a surface body of two shells, a surface with one shell, and a set of lines.
MODEL = {
    1: "SHAPE_REPRESENTATION('part; #30',(#9,#10,#20,#30,#40),#99)",
    2: "SHAPE_REPRESENTATION('a saved view',( #10, #31 ),#99)",
    9: "AXIS2_PLACEMENT_3D('',#90,$,$)",
    10: "MANIFOLD_SOLID_BREP('body',#11)",
    11: "CLOSED_SHELL('',(#12,#13))",
    12: "ADVANCED_FACE('',(),#14,.T.)",
    13: "ADVANCED_FACE('',(),#14,.T.)",
    14: "PLANE('',#9)",
    20: "SHELL_BASED_SURFACE_MODEL('two',(#21,#22))",
    21: "OPEN_SHELL('',(#23))",
    22: "OPEN_SHELL('',(#24))",
    23: "ADVANCED_FACE('',(),#14,.T.)",
    24: "ADVANCED_FACE('',(),#14,.T.)",
    30: "SHELL_BASED_SURFACE_MODEL('one',(#31))",
    31: "OPEN_SHELL('',(#32))",
    32: "ADVANCED_FACE('',(),#14,.T.)",
    40: "GEOMETRIC_CURVE_SET('it''s; (#41)',(#41,#42))",
    41: "TRIMMED_CURVE('',#43,(),(),.T.,.CARTESIAN.)",
    42: "LINE('',#90,#91)",
    90: "CARTESIAN_POINT('',(0.,0.,0.))",
}
STYLED = {number + 100: f"STYLED_ITEM('',(#98),#{number})" for number in MODEL}


def write(folder: Path, hidden: str, more: dict[int, str] | None = None) -> Path:
    entities = {**MODEL, **STYLED, 300: hidden, **(more or {})}
    lines = "".join(f"#{number} = {text};\r\n" for number, text in entities.items())
    path = folder / "part.step"
    path.write_bytes(
        f"ISO-10303-21;\r\nHEADER;\r\nENDSEC;\r\nDATA;\r\n{lines}ENDSEC;\r\n".encode("latin-1")
    )
    return path


def changes(folder: Path, hidden: str, more: dict[int, str] | None = None) -> dict[int, str]:
    """The entities that are different in the copy."""
    path = write(folder, hidden, more)
    (folder / "copy.step").unlink(missing_ok=True)
    if not write_visible(path, folder / "copy.step"):
        assert not (folder / "copy.step").exists()
        return {}
    before, after = StepText.read(path), StepText.read(folder / "copy.step")
    assert before.types() == after.types()
    numbers = [*MODEL, *STYLED, *(more or {})]
    return {n: after.raw(n) for n in numbers if after.raw(n) != before.raw(n)}


def test_a_hidden_surface_goes_with_its_shell_in_saved_views(tmp_path: Path) -> None:
    assert changes(tmp_path, "INVISIBILITY((#130))") == {
        1: "SHAPE_REPRESENTATION('part; #30',(#9,#10,#20,#40),#99)",
        2: "SHAPE_REPRESENTATION('a saved view',(#10),#99)",
    }


def test_parts_of_a_body_or_a_set_can_be_hidden(tmp_path: Path) -> None:
    assert changes(tmp_path, "INVISIBILITY((#122,#141))") == {
        20: "SHELL_BASED_SURFACE_MODEL('two',(#21))",
        40: "GEOMETRIC_CURVE_SET('it''s; (#41)',(#42))",
    }


def test_all_hidden_faces_or_lines_hide_the_whole(tmp_path: Path) -> None:
    assert changes(tmp_path, "INVISIBILITY((#123,#124,#141,#142))") == {
        1: "SHAPE_REPRESENTATION('part; #30',(#9,#10,#30),#99)",
    }
    # Some faces of a surface are not enough.
    assert changes(tmp_path, "INVISIBILITY((#123))", {21: "OPEN_SHELL('',(#23,#24))"}) == {}


@pytest.mark.parametrize("item", ["#30", "#130"])
def test_a_layer_can_be_hidden(tmp_path: Path, item: str) -> None:
    layer = {200: f"PRESENTATION_LAYER_ASSIGNMENT('REF','',({item},#10,#200))"}
    found = changes(tmp_path, "INVISIBILITY((#200))", layer)
    assert found[1] == "SHAPE_REPRESENTATION('part; #30',(#9,#10,#20,#40),#99)"


@pytest.mark.parametrize(
    "hidden",
    [
        # A solid, one of its faces, and a coordinate system.
        "INVISIBILITY((#110,#112,#109,#111))",
        # Only in one view of the CAD system.
        "(CONTEXT_DEPENDENT_INVISIBILITY(#2)INVISIBILITY((#130)))",
        "INVISIBILITY((#777))",
        "INVISIBILITY(())",
    ],
)
def test_the_rest_stays(tmp_path: Path, hidden: str) -> None:
    assert changes(tmp_path, hidden) == {}


def test_an_entity_that_cannot_be_read_does_not_bring_back_the_others(tmp_path: Path) -> None:
    broken = {120: "STYLED_ITEM('',(#98),#20", 12: "ADVANCED_FACE('',((),#14,.T.)"}
    found = changes(tmp_path, "INVISIBILITY((#120,#130))", broken)
    assert found[1] == "SHAPE_REPRESENTATION('part; #30',(#9,#10,#20,#40),#99)"


def test_a_model_of_hidden_surfaces_only_stays(tmp_path: Path) -> None:
    surfaces = {
        1: "SHAPE_REPRESENTATION('',(#9,#20,#30,#40),#99)",
        2: "SHAPE_REPRESENTATION('',(#9),#99)",
    }
    # Its lines are hidden all the same.
    assert changes(tmp_path, "INVISIBILITY((#120,#130,#140))", surfaces) == {
        1: "SHAPE_REPRESENTATION('',(#9,#20,#30),#99)"
    }
    assert changes(tmp_path, "INVISIBILITY((#130))", surfaces) == {
        1: "SHAPE_REPRESENTATION('',(#9,#20,#40),#99)"
    }


def test_files_that_hide_nothing_are_not_read(tmp_path: Path, monkeypatch) -> None:
    def fail(_):
        raise AssertionError("the whole file was read")

    path = write(tmp_path, "PLANE('',#9)")
    monkeypatch.setattr(StepText, "read", fail)
    assert not write_visible(path, tmp_path / "copy.step")
    path = write(tmp_path, "INVISIBILITY((#130))")
    monkeypatch.setattr(step_visibility, "MAX_BYTES", 100)
    assert not write_visible(path, tmp_path / "copy.step")
    path.write_bytes(b"")
    assert not write_visible(path, tmp_path / "copy.step")
