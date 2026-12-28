"""Native checks of automatic drawings, run by production_fixture_test.py."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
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


def _flange(document) -> None:
    shape = _cylinder(50, 15).cut(_cylinder(15, 15))
    for x in (30, -30):
        shape = shape.cut(_cylinder(3, 15, x))
    for index in range(6):
        angle = math.pi / 6 + index * math.pi / 3
        shape = shape.cut(_cylinder(4, 15, 40 * math.cos(angle), 40 * math.sin(angle)))
    _solid(document, shape)


def _grid(document) -> None:
    holes = [_cylinder(4, 10, 15 + 30 * x, 20 + 40 * y) for x in range(5) for y in range(4)]
    _solid(document, Part.makeBox(150, 160, 10).cut(Part.makeCompound(holes)))


def _rounded_ends(document) -> None:
    """It has no point at its left end to measure from."""
    shape = Part.makeBox(80, 40, 8)
    for x in (0, 80):
        shape = shape.fuse(_cylinder(20, 8, x, 20))
    shape = shape.removeSplitter()
    for x in (0, 80):
        shape = shape.cut(_cylinder(6, 8, x, 20))
    _solid(document, shape)


def _scattered(document) -> None:
    holes = [_cylinder(3, 12, 12 + 15.3 * index, 10 + (37 * index) % 130) for index in range(12)]
    _solid(document, Part.makeBox(200, 150, 12).cut(Part.makeCompound(holes)))


def _pocket(x, y, z, width, height, depth, radius=0.0):
    box = Part.makeBox(width, height, depth, FreeCAD.Vector(x, y, z))
    upright = [edge for edge in box.Edges if abs(edge.Vertexes[0].Z - edge.Vertexes[1].Z) > 0.5]
    return box.makeFillet(radius, upright) if radius else box


def _slot(x, y, z, distance, radius, depth, angle=0.0):
    shape = Part.makeBox(distance, 2 * radius, depth, FreeCAD.Vector(0, -radius, 0))
    for end in (0, distance):
        shape = shape.fuse(_cylinder(radius, depth, end))
    shape = shape.removeSplitter()
    shape.Placement = FreeCAD.Placement(
        FreeCAD.Vector(x, y, z), FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), angle)
    )
    return shape


def _housing(document) -> None:
    """A pocket with round corners and a hole in its floor, slots, and rounded corners."""
    shape = _pocket(0, 0, 0, 160, 100, 30, 12).cut(_pocket(15, 15, 10, 70, 60, 20, 5))
    for x in (105, 125):
        shape = shape.cut(_slot(x, 25, 0, 30, 4, 30, 90))
    _solid(document, shape.cut(_cylinder(3, 10, 50, 45)))


def _pockets(document) -> None:
    """Two equal pockets, a cutout, and a slot at an angle."""
    shape = Part.makeBox(150, 90, 20).cut(_pocket(100, 45, 0, 40, 30, 20))
    for x in (10, 60):
        shape = shape.cut(_pocket(x, 10, 12, 30, 25, 8))
    _solid(document, shape.cut(_slot(15, 60, 12, 40, 5, 8, 25)))


def _unusual(document) -> None:
    """A six-sided pocket, one with a step in its floor, a raised shape, and a keyway."""
    corners = [
        FreeCAD.Vector(30 + 10 * math.cos(i * math.pi / 3), 30 + 10 * math.sin(i * math.pi / 3), 10)
        for i in range(7)
    ]
    six_sided = Part.Face(Part.makePolygon(corners)).extrude(FreeCAD.Vector(0, 0, 10))
    shape = Part.makeBox(160, 60, 20).cut(six_sided)
    shape = shape.fuse(_pocket(80, 20, 20, 20, 20, 6)).removeSplitter()
    shape = shape.cut(_pocket(55, 15, 12, 15, 30, 8)).cut(_pocket(55, 15, 8, 7, 30, 4))
    shape = shape.cut(_cylinder(8, 20, 130, 30)).cut(_pocket(128, 30, 0, 4, 11, 20))
    _solid(document, shape)


# Where the holes are: the text of these dimensions per view, first the horizontal ones.
POSITIONS = {
    "plate": {"front": ["60", "40"]},
    "drilled": {"front": ["20", "50", "60", "80", "15", "45"], "right": ["20", "45"]},
    "below": {"front": ["20", "80", "20"]},
    "turned": {"front": ["20", "20"]},
    "tapped": {"front": ["15", "40", "45", "75", "80", "105", "15", "55"]},
    "flange": {"front": ["60"]},
    "grid": {"front": ["3x 40 = 120", "4x 30 = 120", "20", "15"]},
    "rounded": {"front": ["80", "20"]},
    "housing": {"front": ["15", "50", "70", "105", "125", "15", "25", "45", "60"]},
    "pockets": {
        "front": [
            "10", "15", "2x 30", "40", "51.252", "60", "100",
            "10", "2x 25", "30", "45", "60", "76.905",
        ],
    },
    "unusual": {"front": ["15", "55", "130", "15", "30", "30"]},
}

CASES = [
    # name, builder, the text of the dimensions per view, what is missing
    (
        "plate", _plate,
        {"front": ["120", "80", "⌀16 through", "6x ⌀5.5 through on ⌀40 circle"], "right": ["10"]},
        0,
    ),
    (
        "flange", _flange,
        {
            "front": ["⌀100", "⌀30 through", "6x ⌀8 through on ⌀80 circle", "2x ⌀6 through"],
            "right": ["15"],
        },
        0,
    ),
    ("grid", _grid, {"front": ["160", "150", "20x ⌀8 through"], "right": ["10"]}, 0),
    (
        "rounded", _rounded_ends,
        {"front": ["120", "40", "2x ⌀12 through", "2x R20"], "right": ["8"]},
        0,
    ),
    (
        "housing", _housing,
        {
            "front": [
                "160", "100", "⌀6 through", "2x slot 8 x 38 through", "4x R12", "4x R5", "20 deep",
            ],
            "right": ["30"],
        },
        0,
    ),
    (
        "pockets", _pockets,
        {
            "front": ["150", "90", "slot 10 x 50, 8 deep", "8 deep", "8 deep", "through"],
            "right": ["20"],
        },
        0,
    ),
    # The six-sided pocket and the hole with the keyway, the step, and the raised shape.
    ("unusual", _unusual, {"front": ["160", "60", "⌀16"], "right": ["26"]}, 3),
    ("scattered", _scattered, {"front": ["200", "150", "12x ⌀6 through"], "right": ["12"]}, 1),
    (
        "drilled", _drilled,
        {
            "front": [
                "100", "60", "⌀11, 6 deep", "⌀8, 12 deep", "⌀6.6 through", "⌀6 through",
                "slot 6 x 26 through",
            ],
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
        positions: dict[str, list[str]] = {}
        for dimension in drawing["dimensions"]:
            found = positions if dimension.get("position") else shown
            found.setdefault(dimension["view"], []).append(dimension["text"])
        assert {view: sorted(texts) for view, texts in positions.items()} == {
            view: sorted(texts) for view, texts in POSITIONS.get(name, {}).items()
        }, (name, positions)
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
        ("diameter", 5.5), ("diameter", 16), ("linear", 10), ("linear", 40), ("linear", 60),
        ("linear", 80), ("linear", 120),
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


# A FreeCAD with its window opens the file and saves it, as a designer does.
RESAVE_SCRIPT = """
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import FreeCAD, FreeCADGui
import sys
FreeCADGui.showMainWindow()
document = FreeCAD.openDocument(sys.argv[1])
if sys.argv[2] == "show":
    for obj in document.Objects:
        obj.ViewObject.show()
for obj in document.Objects:
    print("SHOWN", obj.Name, obj.ViewObject.Visibility)
document.recompute()
document.save()
sys.stdout.flush()
os._exit(0)
"""


def _with_window(path: Path, mode: str) -> dict[str, bool]:
    output = subprocess.run(
        [sys.executable, "-c", RESAVE_SCRIPT, str(path), mode],
        check=True, timeout=120, capture_output=True, text=True,
    ).stdout
    rows = [line.split() for line in output.splitlines() if line.startswith("SHOWN")]
    return {
        name: shown == "True" for _word, name, shown in rows
        if name.startswith(("Automatic", "DimExtent", "ProjItem"))
    }


def _pocketed(document) -> None:
    """A plate with two holes, 6 mm deep, and a configuration of its thickness."""
    sheet = document.addObject("Spreadsheet::Sheet", "Table")
    for cell, value in {"A2": "Thin", "B2": "10 mm", "A3": "Thick", "B3": "30 mm"}.items():
        sheet.set(cell, value)
    document.recompute()
    sheet.setAlias("B1", "Thickness")
    body = document.addObject("PartDesign::Body", "Body")
    body.addProperty("App::PropertyEnumeration", "Size", "Configuration")
    body.setExpression("Size.Enum", "Table.cells[<<A2:|>>]")
    row = "str(hiddenref(Body.Size) + 2)"
    sheet.setExpression(".cells.Bind.B1.ZZ1", f"tuple(.cells; <<B>> + {row}; <<ZZ>> + {row})")
    document.recompute()
    plate = body.newObject("PartDesign::AdditiveBox", "Plate")
    plate.Length, plate.Width = 120, 80
    plate.setExpression("Height", "Table.Thickness")
    sketch = body.newObject("Sketcher::SketchObject", "Circles")
    for x in (20, 100):
        sketch.addGeometry(Part.Circle(FreeCAD.Vector(x, 40, 0), FreeCAD.Vector(0, 0, 1), 5), False)
    pocket = body.newObject("PartDesign::Pocket", "Pocket")
    pocket.Profile, pocket.Length, pocket.Reversed = sketch, 6, True


def verify_redrawing(root: Path, save_document: Callable) -> None:
    def edit(source: Path, name: str, *change) -> tuple[Path, dict]:
        operation, target, parameter, expected, value = change
        plan, output = root / f"redraw-{name}.json", root / f"redraw-{name}.FCStd"
        report = root / f"redraw-{name}-report.json"
        plan.write_text(json.dumps({
            "operation": operation, "target_id": target, "parameter": parameter,
            "expected_value": expected, "new_value": value, "source_sha256": sha256_file(source),
        }))
        execute(plan, source, output, report)
        return output, json.loads(report.read_text())["drawing"]

    def draw(source: Path, name: str) -> tuple[Path, dict]:
        return edit(source, name, "drawing.create", "document", "drawing", {}, VALUES)

    def change(source: Path, name: str, action: Callable) -> Path:
        document, copy = FreeCAD.openDocument(str(source)), root / f"redraw-{name}.FCStd"
        try:
            action(document)
            document.recompute()
            document.saveAs(str(copy))
        finally:
            close_document_safely(document, FreeCAD)
        return copy

    def texts(drawing: dict) -> list[str]:
        return sorted(
            dimension["text"] for dimension in drawing["dimensions"] if not dimension.get("position")
        )

    def drawing_objects(path: Path) -> list[str]:
        document = FreeCAD.openDocument(str(path))
        try:
            return [obj.TypeId for obj in document.Objects if obj.TypeId.startswith("TechDraw::")]
        finally:
            close_document_safely(document, FreeCAD)

    deeper = ("feature.parameter.set_value", "Pocket", "depth_mm", 6, 8)
    source = root / "redraw-source.FCStd"
    save_document(source, _pocketed)
    _with_window(source, "show")
    drawn, drawing = draw(source, "drawn")
    assert drawing["status"] == "created"
    assert texts(drawing) == ["10", "120", "2x ⌀10, 6 deep", "80"], drawing

    # Opening and saving the file in FreeCAD is no change of the drawing.
    shown = _with_window(drawn, "keep")
    assert shown[PAGE_NAME] and all(shown.values()), shown
    edited, drawing = edit(drawn, "deeper", *deeper)
    assert drawing["status"] == "redrawn", drawing
    assert texts(drawing) == ["10", "120", "2x ⌀10, 8 deep", "80"], drawing
    # The new page takes the place of the old one, and FreeCAD shows all of it.
    assert drawing_objects(edited).count("TechDraw::DrawPage") == 1
    assert len(drawing_objects(edited)) == len(drawing_objects(drawn))
    shown = _with_window(edited, "keep")
    assert shown[PAGE_NAME] and all(shown.values()), shown

    # FreeCAD itself moves a position with its hole, also when the part gets another one.
    def move_hole(document) -> None:
        sketch = document.getObject("Circles")
        # Newer versions of FreeCAD have another name for it.
        move = getattr(sketch, "moveGeometry", None) or sketch.movePoint
        move(0, 3, FreeCAD.Vector(30, 40, 0))
        sketch.addGeometry(Part.Circle(FreeCAD.Vector(60, 60, 0), FreeCAD.Vector(0, 0, 1), 3), False)

    def positions(path: Path) -> list[float]:
        document = FreeCAD.openDocument(str(path))
        try:
            return sorted(
                round(obj.getRawValue(), 3) for obj in document.Objects
                if obj.Name.startswith("AutomaticPosition")
            )
        finally:
            close_document_safely(document, FreeCAD)

    assert positions(drawn) == [20, 40, 100]
    # The holes open at the bottom, so the front view shows the plate from there.
    assert positions(change(drawn, "hole-moved", move_hole)) == [20, 40, 90]

    # The title block follows the material, also in an edit after an edit.
    painted, drawing = edit(edited, "material", "material.set", "document", "material", None, "Brass")
    assert drawing["status"] == "redrawn" and "2x ⌀10, 8 deep" in texts(drawing), drawing
    document = FreeCAD.openDocument(str(painted))
    try:
        fields = document.getObject(PAGE_NAME).Template.EditableTexts
        assert fields["part_material"] == "Brass" and fields["drawing_number"] == "PART-000123"
        assert fields["date_of_issue"] == "2026-12-27"
    finally:
        close_document_safely(document, FreeCAD)
    again, drawing = draw(edited, "again")
    assert drawing["status"] == "created"
    assert drawing_objects(again).count("TechDraw::DrawPage") == 1

    # What a designer changed on the drawing stays.
    def approve(document) -> None:
        template = document.getObject(PAGE_NAME).Template
        template.EditableTexts = {**template.EditableTexts, "approval_person": "A Designer"}

    def move(document) -> None:
        document.getObject("AutomaticDiameter").Y = 33

    def annotate(document) -> None:
        note = document.addObject("TechDraw::DrawViewAnnotation", "OwnNote")
        note.Text = ["Deburr"]
        document.getObject(PAGE_NAME).addView(note)

    for name, action in (("approved", approve), ("moved", move), ("noted", annotate)):
        by_hand = change(drawn, name, action)
        kept, drawing = edit(by_hand, f"{name}-edited", *deeper)
        assert drawing["status"] == "kept" and "by hand" in drawing["message"], (name, drawing)
        assert drawing_objects(kept) == drawing_objects(by_hand), name
        try:
            draw(by_hand, f"{name}-again")
        except ValueError as error:
            assert "changed by hand" in str(error)
        else:
            raise AssertionError("A drawing that was changed by hand was replaced")

    # A drawing that cannot be made again does not stay with old values.
    two = change(drawn, "two", lambda document: _solid(document, Part.makeBox(5, 5, 5), "Second"))
    single, drawing = edit(two, "removed", *deeper)
    assert drawing["status"] == "removed" and "this one has 2" in drawing["message"], drawing
    assert not drawing_objects(single)

    # Another configuration is shown with its own values.
    chosen = root / "redraw-configuration.FCStd"
    chosen.write_bytes(drawn.read_bytes())
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("apply_configuration.py")), str(chosen), "Thick"],
        check=True, timeout=120, capture_output=True,
    )
    document = FreeCAD.openDocument(str(chosen))
    try:
        values = [
            round(obj.getRawValue(), 3) for obj in document.Objects
            if obj.TypeId == "TechDraw::DrawViewDimExtent"
        ]
        assert sorted(values) == [30, 80, 120], values
    finally:
        close_document_safely(document, FreeCAD)
