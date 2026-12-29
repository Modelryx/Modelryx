"""The converter with annotations. Needs OpenCascade, so it runs in the worker image."""

import gzip
import json
import struct
import sys
from pathlib import Path

import numpy as np
import pytest
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

import step_to_glb  # noqa: E402
from step_annotations import Annotations  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "pmi"


def convert(tmp_path: Path, name: str) -> dict:
    source = tmp_path / "model.stp"
    source.write_bytes(gzip.decompress((FIXTURES / f"{name}.stp.gz").read_bytes()))
    step_to_glb.StepToGlbConverter().convert(source, tmp_path / "model.glb")
    return json.loads((tmp_path / "part-metadata.json").read_text(encoding="utf-8"))


def face_of(tmp_path: Path, identifier: str) -> np.ndarray:
    """The corners of the faces that an annotation applies to, in millimeters."""
    data = (tmp_path / "pmi.glb").read_bytes()
    size = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20 : 20 + size])
    node = next(
        node for node in document["nodes"]
        if node.get("extras", {}).get("modelryx", {}).get("faces") == identifier
    )
    primitive = document["meshes"][node["mesh"]]["primitives"][0]
    accessor = document["accessors"][primitive["attributes"]["POSITION"]]
    start = 28 + size + document["bufferViews"][accessor["bufferView"]]["byteOffset"]
    return np.frombuffer(data, "<f4", accessor["count"] * 3, start).reshape(-1, 3)


@pytest.mark.parametrize("name", ["inventor-part-mm", "inventor-part-inch"])
def test_annotations_know_their_faces(tmp_path: Path, name: str) -> None:
    metadata = convert(tmp_path, name)
    entries = {entry["name"]: entry for entry in metadata["pmi"]}
    assert len(entries) == 13
    # The hole of 12 mm at (30, 30), through the block of 20 mm.
    hole = face_of(tmp_path, entries["Diameter Dimension 1"]["id"])
    assert np.allclose(np.hypot(hole[:, 0] - 30, hole[:, 1] - 30), 6, atol=0.01)
    assert (hole[:, 2].min(), hole[:, 2].max()) == pytest.approx((0, 20), abs=0.01)
    # A length has the faces at both ends.
    length = face_of(tmp_path, entries["Linear Dimension 1"]["id"])
    assert set(length[:, 0].round(2)) == {0, 100}
    # The note in the corner of Inventor's window is not at the part.
    assert "picture" not in entries["General Note 1"]
    assert metadata["quality"]["sections"]["geometry"] == {"status": "complete"}
    assert metadata["quality"]["sections"]["pmi"] == {"status": "complete"}
    assert {entry["unit"] for entry in metadata["pmi"] if "unit" in entry} == {"mm"}


def test_views_are_in_the_metadata(tmp_path: Path) -> None:
    metadata = convert(tmp_path, "inventor-views")
    known = {entry["id"] for entry in metadata["pmi"]}
    assert [view["name"] for view in metadata["pmi_views"]] == ["Holes", "Datums from below", "Cut"]
    assert all(set(view["annotations"]) <= known for view in metadata["pmi_views"])
    assert "pmi_views" not in convert(tmp_path, "inventor-part-mm")


def test_a_view_hides_a_part_of_the_preview(tmp_path: Path) -> None:
    both, one = convert(tmp_path, "inventor-assembly-views")["pmi_views"]
    assert "hidden_parts" not in both
    assert one["hidden_parts"] == [{"id": "step-root/2", "path": ["inv_mm:2"]}]


def test_only_a_part_that_is_certain_is_hidden() -> None:
    children = {
        "step-root": [("Frame:1", "step-root/1"), ("Pin", "step-root/2"), ("Pin", "step-root/3")],
        "step-root/1": [("Pin", "step-root/1/1")],
    }
    paths = [[["Frame:1"], ["", "Pin"]], [["Pin"]], [["Frame:1"], ["Gone"]]]
    found = Annotations(views=[{"id": "v", "name": "A"}], hidden_parts={"v": paths})
    step_to_glb.add_hidden_parts(found, children)
    assert found.views[0]["hidden_parts"] == [{"id": "step-root/1/1", "path": ["Frame:1", "Pin"]}]
    assert found.warnings == ['PMI: 2 × part that the view "A" hides could not be found.']


def test_an_assembly_shows_its_own_dimension(tmp_path: Path) -> None:
    metadata = convert(tmp_path, "inventor-assembly")
    assert [entry["value"] for entry in metadata["pmi"]] == [250]
    scene = trimesh.load(tmp_path / "pmi.glb", process=False)
    assert scene.bounds[1][0] == pytest.approx(0.25, abs=1e-5)


def test_a_model_without_annotations_has_no_such_output(tmp_path: Path) -> None:
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(BRepPrimAPI_MakeBox(10, 20, 30).Shape(), STEPControl_AsIs)
    writer.Write(str(tmp_path / "box.step"))
    step_to_glb.StepToGlbConverter().convert(tmp_path / "box.step", tmp_path / "model.glb")
    metadata = json.loads((tmp_path / "part-metadata.json").read_text(encoding="utf-8"))
    assert "pmi" not in metadata
    assert (tmp_path / "model.glb").is_file()
    assert not (tmp_path / "pmi.glb").exists()


def test_a_model_survives_when_its_annotations_fail(tmp_path: Path, monkeypatch) -> None:
    def fail(*_):
        raise RuntimeError("broken")

    monkeypatch.setattr(step_to_glb.StepToGlbConverter, "annotated_faces", fail)
    metadata = convert(tmp_path, "inventor-part-mm")
    assert "pmi" not in metadata
    assert (tmp_path / "model.glb").is_file()
    assert not (tmp_path / "pmi.glb").exists()
