"""The converter with files that hide something. Needs OpenCascade, so it runs in the worker image."""

import gzip
import json
import re
import struct
import sys
from pathlib import Path

import numpy as np
import pytest
import trimesh
from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCC.Core.gp import gp_Dir, gp_Pln, gp_Pnt
from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Writer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

import step_to_glb  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "hidden" / "nist-ftc-06.stp.gz"


def convert(source: Path) -> tuple[dict, np.ndarray, np.ndarray]:
    """The metadata, and in millimeters the size of the surfaces and of the lines."""
    output = source.with_name("model.glb")
    step_to_glb.StepToGlbConverter().convert(source, output)
    scene = trimesh.load(output, force="scene")
    data = output.read_bytes()
    document = json.loads(data[20 : 20 + struct.unpack_from("<I", data, 12)[0]])
    known = [node.get("extras", {}).get("modelryx", {}) for node in document["nodes"]]
    lines = [part["edgeSegments"] for part in known if "edgeSegments" in part]
    lines = np.concatenate(lines).reshape(-1, 3)
    metadata = json.loads(source.with_name("part-metadata.json").read_text(encoding="utf-8"))
    return metadata, np.ptp(scene.bounds, axis=0) * 1000, np.ptp(lines, axis=0)


def box_with_surface(folder: Path, hide: bool) -> Path:
    """A box of 10 mm and a surface of 100 mm through it, as a CAD system writes a plane."""
    writer = STEPControl_Writer()
    writer.Transfer(BRepPrimAPI_MakeBox(10, 10, 10).Shape(), STEPControl_AsIs)
    plane = gp_Pln(gp_Pnt(5, 5, 5), gp_Dir(0, 0, 1))
    writer.Transfer(
        BRepBuilderAPI_MakeFace(plane, -50, 50, -50, 50).Face(), STEPControl_AsIs
    )
    path = folder / "box.step"
    writer.Write(str(path))
    text = path.read_text()
    surfaces = re.findall(r"#(\d+)\s*=\s*SHELL_BASED_SURFACE_MODEL", text)
    assert len(surfaces) == 1
    if hide:
        more = f"#90001=STYLED_ITEM('',(),#{surfaces[0]});\n#90002=INVISIBILITY((#90001));\nENDSEC;"
        path.write_text(more.join(text.rsplit("ENDSEC;", 1)))
    return path


def test_a_hidden_surface_is_neither_shown_nor_measured(tmp_path: Path) -> None:
    metadata, _, _ = convert(box_with_surface(tmp_path, hide=False))
    assert metadata["geometry"]["bounding_box"]["x_mm"] == pytest.approx(100, abs=0.01)
    metadata, surfaces, lines = convert(box_with_surface(tmp_path, hide=True))
    assert surfaces == pytest.approx([10, 10, 10], abs=0.01)
    assert lines == pytest.approx([10, 10, 10], abs=0.01)
    geometry = metadata["geometry"]
    assert geometry["bounding_box"] == pytest.approx({"x_mm": 10, "y_mm": 10, "z_mm": 10}, abs=0.01)
    assert geometry["shape"]["surface_area_mm2"] == pytest.approx(600, abs=0.01)
    assert geometry["topology"]["face_count"] == 6


def test_an_annotation_can_apply_to_a_hidden_surface(tmp_path: Path) -> None:
    source = box_with_surface(tmp_path, hide=True)
    face = re.findall(r"OPEN_SHELL\('[^']*',\(#(\d+)\)\)", source.read_text())[0]
    converter = step_to_glb.StepToGlbConverter()
    converter.convert(source, tmp_path / "model.glb")
    corners, _ = converter.annotated_faces({"pmi-1": [int(face)]}, source)["pmi-1"]
    assert np.ptp(corners, axis=0) == pytest.approx([100, 100, 0], abs=0.01)


def test_hidden_lines_of_a_real_file(tmp_path: Path) -> None:
    source = tmp_path / "model.stp"
    source.write_bytes(gzip.decompress(FIXTURE.read_bytes()))
    metadata, surfaces, lines = convert(source)
    # With its hidden lines the part would be 106.7 mm deep.
    box = metadata["geometry"]["bounding_box"]
    assert [box[f"{axis}_mm"] for axis in "xyz"] == pytest.approx([304.8, 97.8, 247.7], abs=0.1)
    assert surfaces == pytest.approx([304.8, 97.8, 247.7], abs=0.5)
    assert lines == pytest.approx([304.8, 97.8, 247.7], abs=0.5)
    assert metadata["identity"]["name"] == "model"


def test_a_failure_still_gives_the_whole_file(tmp_path: Path, monkeypatch) -> None:
    def fail(*_):
        raise ValueError("broken")

    monkeypatch.setattr(step_to_glb, "write_visible", fail)
    metadata, _, _ = convert(box_with_surface(tmp_path, hide=True))
    assert metadata["geometry"]["topology"]["face_count"] == 7


def test_each_file_is_prepared_once(tmp_path: Path, monkeypatch) -> None:
    seen = []
    original = step_to_glb.write_visible
    monkeypatch.setattr(
        step_to_glb, "write_visible", lambda path, copy: seen.append(copy) or original(path, copy)
    )
    source = box_with_surface(tmp_path, hide=True)
    converter = step_to_glb.StepToGlbConverter()
    copy = Path(converter.visible_file(source))
    assert converter.visible_file(source) == str(copy) and len(seen) == 1
    assert copy.exists() and copy != source
    # The next file of a package replaces it.
    other = tmp_path / "other.step"
    other.write_text("ISO-10303-21;")
    assert converter.visible_file(other) == str(other)
    assert not copy.exists()
