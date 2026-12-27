"""Native checks of automatic drawings, run by production_fixture_test.py."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import FreeCAD  # type: ignore
import Part  # type: ignore
from create_drawing import PAGE_NAME, PROJECTION_SETTING
from execute_cad_plan import execute
from modelryx_freecad_shared import close_document_safely
from worker_io import sha256_file

VALUES = {
    "number": "PART-000123", "revision": "B", "title": "A name that is much too long for the title block",
    "material": "S235JR", "created_by": "Test User", "date": "2026-12-27",
}


def _cylinder(radius, height, x=0.0, y=0.0, z=0.0, direction=(0, 0, 1)):
    return Part.makeCylinder(radius, height, FreeCAD.Vector(x, y, z), FreeCAD.Vector(*direction))


def _solid(document, shape, name="Part"):
    feature = document.addObject("Part::Feature", name)
    feature.Shape = shape
    return feature


def _plate(document) -> None:
    shape = Part.makeBox(120, 80, 10).cut(_cylinder(8, 10, 60, 40))
    for index in range(6):
        angle = index * math.pi / 3
        shape = shape.cut(_cylinder(2.75, 10, 60 + 20 * math.cos(angle), 40 + 20 * math.sin(angle)))
    _solid(document, shape)


def _drilled(document) -> None:
    """Depths next to a cone, a step and a slope, and holes from three sides."""
    shape = Part.makeBox(100, 60, 40)
    shape = shape.cut(_cylinder(4, 12, 20, 15, 28)).cut(
        Part.makeCone(0, 4, 2.4, FreeCAD.Vector(20, 15, 25.6))  # A drilled hole.
    )
    shape = shape.cut(_cylinder(3.3, 40, 50, 15)).cut(_cylinder(5.5, 6, 50, 15, 34))  # Counterbore.
    shape = shape.cut(_cylinder(3, 40, 80, 15)).cut(
        Part.makeCone(3, 6, 3, FreeCAD.Vector(80, 15, 37))  # Countersink.
    )
    shape = shape.cut(_cylinder(2, 9, 100, 45, 20, (-1, 0, 0)))
    shape = shape.cut(_cylinder(1, 90, 30, 45, -10, (0.5, 0, 1)))  # At an angle.
    # A slot and a rounded corner are no holes.
    shape = shape.cut(Part.makeBox(20, 6, 40, FreeCAD.Vector(60, 42, 0)))
    shape = shape.cut(_cylinder(3, 40, 60, 45)).cut(_cylinder(3, 40, 80, 45))
    _solid(document, shape)


def _from_below(document) -> None:
    shape = Part.makeBox(100, 60, 20)
    for x in (20, 80):
        shape = shape.cut(_cylinder(5, 8, x, 20))
    _solid(document, shape)


def _shaft(document) -> None:
    along = (1, 0, 0)
    shape = _cylinder(15, 100, direction=along).fuse(_cylinder(10, 60, 100, direction=along))
    _solid(document, shape.removeSplitter())


def _turned(document) -> None:
    group = document.addObject("App::Part", "Group")
    part = _solid(document, Part.makeBox(100, 60, 10).cut(_cylinder(5, 6, 20, 20, 4)))
    group.addObject(part)
    part.Placement.Base = FreeCAD.Vector(7, 8, 9)
    group.Placement = FreeCAD.Placement(
        FreeCAD.Vector(30, 40, 50), FreeCAD.Rotation(FreeCAD.Vector(1, 0, 0), 90)
    )


def _tapped(document) -> None:
    """Four tapped holes by a pattern, and two counterbores."""
    body = document.addObject("PartDesign::Body", "Body")
    plate = body.newObject("PartDesign::AdditiveBox", "Plate")
    plate.Length, plate.Width, plate.Height = 120, 80, 16
    document.recompute()

    def hole(name, centers, **properties):
        sketch = body.newObject("Sketcher::SketchObject", f"{name}Sketch")
        sketch.Placement.Base = FreeCAD.Vector(0, 0, 16)
        for x, y in centers:
            sketch.addGeometry(
                Part.Circle(FreeCAD.Vector(x, y, 0), FreeCAD.Vector(0, 0, 1), 2), False
            )
        feature = body.newObject("PartDesign::Hole", name)
        feature.Profile = sketch
        for key, value in properties.items():
            setattr(feature, key, value)
        document.recompute()
        return feature

    tapped = hole(
        "Tapped", [(15, 15)], ThreadType="ISOMetricProfile", ThreadSize="M6x1.0", Threaded=True,
        DepthType="Dimension", Depth=12,
    )
    pattern = body.newObject("PartDesign::LinearPattern", "Copies")
    pattern.Originals = [tapped]
    edge = next(
        index for index, item in enumerate(plate.Shape.Edges, 1)
        if abs(item.Vertexes[0].X - item.Vertexes[1].X) > 1
    )
    pattern.Direction = (plate, [f"Edge{edge}"])
    pattern.Length, pattern.Occurrences = 90, 4
    body.Tip = pattern
    document.recompute()
    hole(
        "Screws", [(40, 55), (80, 55)], DepthType="ThroughAll", Diameter=6.6,
        HoleCutType="Counterbore", HoleCutDiameter=11, HoleCutDepth=6,
    )


def _two_solids(document) -> None:
    _solid(document, Part.makeBox(10, 10, 10))
    _solid(document, Part.makeBox(10, 10, 10, FreeCAD.Vector(30, 0, 0)), "Second")


def _drawing_only(document) -> None:
    document.addObject("TechDraw::DrawPage", "Page")
    _solid(document, Part.makeBox(10, 10, 10))


CASES = [
    # name, builder, the text of the dimensions per view, what is missing
    ("plate", _plate, {"front": ["120", "80", "⌀16 through", "6x ⌀5.5 through"], "right": ["10"]}, 0),
    (
        "drilled", _drilled,
        {
            "front": ["100", "60", "⌀11, 6 deep", "⌀8, 12 deep", "⌀6.6 through", "⌀6 through"],
            "right": ["40", "⌀4, 9 deep"],
        },
        2,
    ),
    ("below", _from_below, {"front": ["100", "60", "2x ⌀10, 8 deep"], "right": ["20"]}, 0),
    ("shaft", _shaft, {"front": ["160"], "right": ["⌀30", "⌀20"]}, 0),
    ("turned", _turned, {"front": ["100", "60", "⌀10, 6 deep"], "right": ["10"]}, 0),
    (
        "tapped", _tapped,
        {
            "front": ["120", "80", "2x ⌀11, 6 deep", "2x ⌀6.6 through", "4x M6x1.0, 12 deep"],
            "right": ["16"],
        },
        0,
    ),
]


def verify_automatic_drawings(
    root: Path, save_document: Callable, extract_metadata: Callable
) -> None:
    def draw(name: str, values: dict) -> tuple[Path, dict]:
        source = root / f"draw-{name}.FCStd"
        plan, output = root / f"draw-{name}.json", root / f"drawn-{name}.FCStd"
        report = root / f"draw-{name}-report.json"
        plan.write_text(json.dumps({
            "operation": "drawing.create", "target_id": "document", "parameter": "drawing",
            "expected_value": {}, "new_value": values, "source_sha256": sha256_file(source),
        }))
        before = sha256_file(source)
        execute(plan, source, output, report)
        assert sha256_file(source) == before
        return output, json.loads(report.read_text())

    for name, builder, expected, missing in CASES:
        save_document(root / f"draw-{name}.FCStd", builder)
        output, report = draw(name, VALUES)
        drawing = report["requested_postconditions"]
        shown: dict[str, list[str]] = {}
        for dimension in drawing["dimensions"]:
            shown.setdefault(dimension["view"], []).append(dimension["text"])
        assert {view: sorted(texts) for view, texts in shown.items()} == {
            view: sorted(texts) for view, texts in expected.items()
        }, (name, shown)
        assert len(drawing["not_dimensioned"]) == missing, (name, drawing["not_dimensioned"])
        assert drawing["projection"] == "third"
        assert report["geometry"] == report["geometry_before"], name

    # The saved page has the values of the item and nothing of the example in the template.
    document = FreeCAD.openDocument(str(root / "drawn-plate.FCStd"))
    try:
        page = document.getObject(PAGE_NAME)
        texts = page.Template.EditableTexts
        assert {name: text for name, text in texts.items() if text} == {
            "drawing_number": "PART-000123", "revision_index": "B", "part_material": "S235JR",
            "title": "A name that is much too long for the t…"[:37] + "…", "creator": "Test User",
            "date_of_issue": "2026-12-27", "document_type": "Part drawing (draft)",
            "scale": "1 : 1", "sheet_number": "1 / 1",
        }, texts
    finally:
        close_document_safely(document, FreeCAD)

    # Modelryx reads the values of the drawing, for questions and search.
    extracted = root / "drawn-plate-metadata.json"
    extract_metadata(str(root / "drawn-plate.FCStd"), str(extracted))
    metadata = json.loads(extracted.read_text())
    values = sorted(
        (entity["dimension_kind"], entity["value"])
        for drawing in metadata["drawings"]
        for entity in drawing["entities"]
        if entity["type"] == "DIMENSION"
    )
    assert values == [
        ("diameter", 5.5), ("diameter", 16), ("linear", 10), ("linear", 80), ("linear", 120),
    ], values

    # A second drawing, and files that are not one part.
    save_document(root / "draw-two.FCStd", _two_solids)
    save_document(root / "draw-page.FCStd", _drawing_only)
    for name, values, reason in (
        ("two", VALUES, "this one has 2"),
        ("page", VALUES, "already has a drawing page"),
        ("plate", {**VALUES, "approved_by": "Nobody"}, "unsupported fields"),
        ("plate", {**VALUES, "title": "Two\nlines"}, "single lines"),
        ("plate", {**VALUES, "projection": "second"}, "must be first or third"),
    ):
        try:
            draw(name, values)
        except ValueError as error:
            assert reason in str(error), (name, error)
        else:
            raise AssertionError(f"Made a drawing of an unsuitable file: {name}, {reason}")

    # First angle: the view from above goes below, and the one from the right to the left.
    with mock.patch.dict(os.environ, {PROJECTION_SETTING: "first"}):
        output, report = draw("plate", VALUES)
    assert report["requested_postconditions"]["projection"] == "first"
    document = FreeCAD.openDocument(str(output))
    try:
        views = {view.Type: view for view in document.getObject("AutomaticViews").Views}
        assert views["Top"].Y.Value < 0 and views["Right"].X.Value < 0
    finally:
        close_document_safely(document, FreeCAD)
