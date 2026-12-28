"""Native checks of new parts from a form, run by production_fixture_test.py."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import FreeCAD  # type: ignore
from automatic_drawing_fixtures import RESAVE_SCRIPT
from execute_cad_plan import execute
from modelryx_freecad_shared import close_document_safely
from worker_io import sha256_file

FORMS = {
    "plate": {
        "shape": "plate", "sizes": {"width": 120, "depth": 80, "thickness": 10},
        "corner_radius": 8, "material": "S235JR",
        "holes": [
            {"name": "mounting", "diameter": 6.6, "positions": [[12, 12], [108, 12], [12, 68], [108, 68]]},
            {"thread": "M6", "depth": 8, "positions": [[60, 65]]},
        ],
        "pockets": [{"width": 50, "height": 30, "depth": 4, "corner_radius": 5, "center": [60, 35]}],
        "slots": [{"width": 6, "length": 20, "center": [20, 40], "angle": 90}],
    },
    "block": {
        "shape": "block", "sizes": {"width": 60, "depth": 40, "height": 30},
        "holes": [
            {"face": "front", "diameter": 8, "depth": 12, "positions": [[20, 15]]},
            {"face": "right", "thread": "M8", "depth": 15, "positions": [[10, 15]]},
            {"diameter": 5, "positions": [[40, 30]]},
        ],
        "slots": [{"width": 5, "length": 25, "angle": 30, "depth": 3, "center": [20, 28]}],
    },
    "bracket": {
        "shape": "l_bracket", "sizes": {"width": 50, "height": 50, "depth": 40, "thickness": 5},
        "holes": [
            {"name": "base", "face": "base", "diameter": 6.6, "positions": [[30, 10], [30, 30]]},
            {"name": "wall", "face": "wall", "diameter": 9, "positions": [[20, 30]]},
        ],
    },
    "channel": {
        "shape": "u_channel", "sizes": {"width": 60, "height": 40, "depth": 100, "thickness": 4},
        "holes": [
            {"name": "left", "face": "left", "diameter": 8, "positions": [[20, 25], [80, 25]]},
            {"name": "right", "face": "right", "thread": "M5", "positions": [[50, 25]]},
            {"name": "base", "face": "base", "diameter": 5, "positions": [[30, 50]]},
        ],
    },
    "flange": {
        "shape": "disc", "sizes": {"diameter": 100, "thickness": 15},
        "holes": [
            {"name": "bore", "diameter": 30, "positions": [[0, 0]]},
            {
                "name": "bolt", "diameter": 9, "counterbore": {"diameter": 15, "depth": 8},
                "bolt_circle": {"diameter": 75, "count": 6, "start_angle": 30},
            },
            {"name": "pin", "diameter": 4, "depth": 6, "positions": [[-25, 0]]},
        ],
    },
    "nested": {
        "shape": "plate", "sizes": {"width": 100, "depth": 60, "thickness": 12},
        "pockets": [{"width": 60, "height": 40, "depth": 5}],
        "holes": [
            {"diameter": 6, "positions": [[40, 30], [60, 30]]},
            {"diameter": 4, "depth": 9, "positions": [[50, 20]]},
        ],
        "slots": [{"width": 5, "length": 15, "center": [50, 40]}],
    },
}
VOLUMES = {"bracket": 18339.794304, "channel": 52263.91863, "nested": 59066.449165}
# A size of the shape, and what its change does to the volume of an otherwise plain part.
CHANGES = {
    "plate": [("Width", 150), ("CornerRadius", 12), ("PocketCornerRadius", 8)],
    "bracket": [("Thickness", 6), ("Width", 80)],
    "channel": [("Thickness", 6), ("Height", 50)],
    "flange": [("Diameter", 120), ("BoltHoleCircleDiameter", 80)],
}


def verify_new_parts(root: Path, extract_metadata: Callable) -> None:
    def make(name: str, form: object) -> tuple[Path, dict]:
        source, output = root / f"new-{name}.json", root / f"new-{name}.FCStd"
        plan, report = root / f"new-{name}-plan.json", root / f"new-{name}-report.json"
        source.write_text(json.dumps(form))
        plan.write_text(json.dumps({
            "operation": "part.create", "target_id": "document", "parameter": "part",
            "expected_value": {}, "new_value": {}, "source_sha256": sha256_file(source),
        }))
        execute(plan, source, output, report)
        return output, json.loads(report.read_text())

    for name, form in FORMS.items():
        output, report = make(name, form)
        measured = report["requested_postconditions"]
        assert report["requested_postconditions_passed"] is True, name
        assert report["output_sha256"] == sha256_file(output), name
        assert measured["holes"] == sum(
            len(hole.get("positions", ())) or hole["bolt_circle"]["count"] for hole in form["holes"]
        ), name
        assert measured["volume_checked"] is (name != "block"), name
        if name in VOLUMES:
            assert abs(measured["volume_mm3"] - VOLUMES[name]) < 1e-3, (name, measured)

        # Every size that Modelryx offers for editing has a name of its own.
        extracted = root / f"new-{name}-metadata.json"
        extract_metadata(str(output), str(extracted))
        metadata = json.loads(extracted.read_text())
        constraints = [
            item for sketch in metadata["native"]["sketches"] for item in sketch["constraints"]
            # As Modelryx decides what the edit panel offers.
            if item.get("value") is not None and item.get("unit") in {"mm", "deg"}
            and item.get("driving") is True and item.get("active") is True
            and item.get("expression") is None
        ]
        names = [item.get("name") for item in constraints]
        assert names and all(names) and len(set(names)) == len(names), (name, names)
        assert all(
            sketch["fully_constrained"] and not sketch["redundant_constraints"]
            and not sketch["conflicting_constraints"] for sketch in metadata["native"]["sketches"]
        ), name

        document = FreeCAD.openDocument(str(output))
        try:
            for size, value in CHANGES.get(name, ()):
                sketch, index = next(
                    (item, number) for item in document.Objects
                    if item.TypeId == "Sketcher::SketchObject"
                    for number, constraint in enumerate(item.Constraints) if constraint.Name == size
                )
                before = document.Body.Shape.Volume
                sketch.setDatum(index, FreeCAD.Units.Quantity(f"{value} mm"))
                document.recompute()
                shape = document.Body.Shape
                assert not [item.Label for item in document.Objects if "Invalid" in item.State], (name, size)
                assert shape.isValid() and len(shape.Solids) == 1, (name, size)
                # Moving the bolt circle changes nothing but the place of its holes.
                assert (abs(shape.Volume - before) < 1e-3) is (size == "BoltHoleCircleDiameter"), (name, size)
        finally:
            close_document_safely(document, FreeCAD)

    material = json.loads((root / "new-plate-metadata.json").read_text())["physical"]["material"]
    assert (material.get("name") if isinstance(material, dict) else material) == "S235JR"

    # A designer opens the file and sees the part, not its sketches.
    output = subprocess.run(
        [sys.executable, "-c", RESAVE_SCRIPT, str(root / "new-plate.FCStd"), "keep"],
        check=True, timeout=120, capture_output=True, text=True,
    ).stdout
    shown = {
        words[1] for line in output.splitlines()
        if (words := line.split())[:1] == ["SHOWN"] and words[2] == "True"
    }
    assert "Body" in shown and "MountingHole" not in shown and not any("Sketch" in item for item in shown), shown

    for name, form, reason in (
        ("wrong", {**FORMS["plate"], "corner_radius": 60}, "corner radius must be less"),
        ("script", {**FORMS["plate"], "script": "import os"}, "unknown fields: script"),
        ("text", "plate", "The form must be an object"),
    ):
        try:
            make(name, form)
        except ValueError as error:
            assert reason in str(error), (name, error)
        else:
            raise AssertionError(f"Made a part from a wrong form: {name}")
        assert not (root / f"new-{name}.FCStd").exists(), name
