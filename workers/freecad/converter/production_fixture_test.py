"""Native production-release fixtures for the supported FreeCAD runtime."""

# FreeCAD must initialize before most standard-library imports in its bundled runtime.
# ruff: noqa: I001

import FreeCAD  # type: ignore
import Mesh  # type: ignore
import Part  # type: ignore
import Sketcher  # type: ignore

import argparse
import json
import re
import subprocess
import sys
import tempfile
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import trimesh
from pypdf import PdfReader
from automatic_drawing_fixtures import verify_automatic_drawings, verify_redrawing
from metadata_contract import validate_part_metadata
from new_part_fixtures import verify_new_parts
from fcstd_to_modelryx_glb import convert_fcstd_to_modelryx_package, extract_fcstd_part_metadata
from execute_cad_plan import execute, sha256_file
from document_health import recompute_for_extraction
from modelryx_freecad_shared import close_document_safely, wait_for_techdraw_tasks


SUPPORTED_FREECAD_VERSIONS = {("1", "1", "3"), ("26", "3", "0")}


def save_document(path: Path, builder) -> None:
    document = FreeCAD.newDocument(path.stem.replace("-", "_"))
    try:
        builder(document)
        document.recompute()
        wait_for_techdraw_tasks(document)
        document.saveAs(str(path))
    finally:
        close_document_safely(document, FreeCAD)


def convert(root: Path, name: str) -> tuple[dict, dict, trimesh.Scene]:
    source = root / f"{name}.FCStd"
    package_path = root / f"{name}.pfg"
    convert_fcstd_to_modelryx_package(str(source), str(package_path))
    with zipfile.ZipFile(package_path) as package:
        preview = json.loads(package.read("model-preview.json"))
        diagnostics = json.loads(package.read("diagnostics.json"))
        glb = root / f"{name}.glb"
        glb.write_bytes(package.read("model.glb"))
    return preview, diagnostics, trimesh.load_scene(glb)


def multi_body(document) -> None:
    for index, offset in enumerate((0, 25), start=1):
        body = document.addObject("PartDesign::Body", f"Body{index}")
        feature = body.newObject("PartDesign::Feature", f"Feature{index}")
        feature.Shape = Part.makeBox(10, 10, 10)
        body.Placement.Base = FreeCAD.Vector(offset, 0, 0)


def sketch_edit_fixture(document) -> None:
    document.addObject("Part::Box", "Solid")
    sketch = document.addObject("Sketcher::SketchObject", "Sketch")
    circle = sketch.addGeometry(Part.Circle(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 5), False)
    sketch.addConstraint(Sketcher.Constraint("Radius", circle, 5))


def controlled_pad_fixture(document) -> None:
    body = document.addObject("PartDesign::Body", "Body")
    profile = body.newObject("Sketcher::SketchObject", "Profile")
    points = [FreeCAD.Vector(x, y, 0) for x, y in ((0, 0), (10, 0), (10, 10), (0, 10))]
    for index in range(4):
        profile.addGeometry(Part.LineSegment(points[index], points[(index + 1) % 4]), False)
    pad = body.newObject("PartDesign::Pad", "Pad")
    pad.Profile = profile
    pad.Length = 10


def rewrite_document_xml(source: Path, target: Path, *replacements: tuple[str, str]) -> None:
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w") as changed:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename == "Document.xml":
                text = data.decode()
                for old, new in replacements:
                    assert old in text, old
                    text = text.replace(old, new)
                data = text.encode()
            changed.writestr(entry, data)


def verify_edits_keep_what_freecad_cannot_load(root: Path) -> None:
    """An edit is refused if saving would lose an object or its link to an add-on."""
    add_on = types.ModuleType("modelryx_test_addon")

    class Screw:
        def __init__(self, obj):
            obj.Proxy = self

        def execute(self, obj):
            obj.Shape = Part.makeCylinder(2, 10)

        def dumps(self):
            return {"size": "M4"}

        def loads(self, state):
            self.state = state

    Screw.__module__ = add_on.__name__
    add_on.Screw = Screw
    sys.modules[add_on.__name__] = add_on

    def pad_and_screw(document):
        controlled_pad_fixture(document)
        Screw(document.addObject("Part::FeaturePython", "Screw"))

    source = root / "add-on.FCStd"
    save_document(source, pad_and_screw)
    program = f'ProgramVersion="{".".join(FreeCAD.Version()[:2])}'
    cases = {
        "supported": ((), None),
        "newer": (((program, 'ProgramVersion="99.1'),), "saved with FreeCAD 99.1"),
        "unknown-type": (
            (('type="PartDesign::Pad"', 'type="PartDesign::FutureFeature"'),),
            "Pad (PartDesign::FutureFeature)",
        ),
        "missing-add-on": (
            (('module="modelryx_test_addon"', 'module="modelryx_absent_addon"'),),
            "modelryx_absent_addon (used by Screw)",
        ),
    }
    for name, (replacements, reason) in cases.items():
        candidate, output = root / f"load-{name}.FCStd", root / f"load-{name}-edited.FCStd"
        rewrite_document_xml(source, candidate, *replacements)
        plan, report = root / f"load-{name}-plan.json", root / f"load-{name}-report.json"
        plan.write_text(json.dumps({
            "operation": "material.set", "target_id": "document", "parameter": "material",
            "expected_value": None, "new_value": "Steel", "source_sha256": sha256_file(candidate),
        }))
        try:
            execute(plan, candidate, output, report)
        except ValueError as error:
            assert reason is not None and reason in str(error), (name, str(error))
            assert not output.exists() and not report.exists()
        else:
            assert reason is None, f"The edit of the {name} fixture was accepted"
            with zipfile.ZipFile(output) as archive:
                assert b'module="modelryx_test_addon"' in archive.read("Document.xml")


# Runs in a FreeCAD with its window, which is where display settings are saved and used.
GUI_SCRIPT = """
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import FreeCAD, FreeCADGui
import sys, json
FreeCADGui.showMainWindow()
mode, path = sys.argv[1:]
document = FreeCAD.openDocument(path)
if mode == "color":
    # A file saved without the window opens with every object hidden.
    for name in ("Body", "Pad", "RedBox"):
        document.getObject(name).ViewObject.show()
    document.getObject("Body").ViewObject.ShapeColor = (0.0, 1.0, 0.0)
    box = document.getObject("RedBox").ViewObject
    box.DiffuseColor = [(1.0, 0.0, 0.0)] + [(0.0, 0.0, 1.0)] * 5
    document.getObject("HiddenBox").ViewObject.hide()
    document.getObject("Profile").ViewObject.hide()
    document.save()
else:
    print("STATE" + json.dumps({
        obj.Name: [obj.ViewObject.Visibility, [
            [round(value, 2) for value in color[:3]] for color in obj.ViewObject.DiffuseColor
        ] if hasattr(obj.ViewObject, "DiffuseColor") else None]
        for obj in document.Objects if hasattr(obj, "Shape")
    }))
sys.stdout.flush()
os._exit(0)
"""


def with_window(mode: str, path: Path) -> str:
    return subprocess.run(
        [sys.executable, "-c", GUI_SCRIPT, mode, str(path)],
        check=True, timeout=120, capture_output=True, text=True,
    ).stdout


def verify_edits_keep_display_settings(root: Path) -> None:
    def colored_part(document):
        controlled_pad_fixture(document)
        document.getObject("Pad").Reversed = True
        document.addObject("Part::Box", "RedBox").Placement.Base = FreeCAD.Vector(30, 0, 0)
        document.addObject("Part::Box", "HiddenBox").Placement.Base = FreeCAD.Vector(60, 0, 0)

    source = root / "colored.FCStd"
    save_document(source, colored_part)
    with_window("color", source)
    hole = {"feature_id": "NewHole", "plane": "XY", "x_mm": 5, "y_mm": 5,
            "diameter_mm": 2, "depth_mm": 3}
    for index, (operation, target, parameter, expected, value) in enumerate((
        ("feature.parameter.set_value", "Pad", "length_mm", 10, 12),
        ("feature.create_hole", "Body", "feature", {}, hole),
    )):
        plan, output = root / f"colored-plan-{index}.json", root / f"colored-{index}.FCStd"
        plan.write_text(json.dumps({
            "operation": operation, "target_id": target, "parameter": parameter,
            "expected_value": expected, "new_value": value, "source_sha256": sha256_file(source),
        }))
        execute(plan, source, output, root / f"colored-report-{index}.json")
        state = json.loads(with_window("read", output).split("STATE")[1])
        assert state["Body"] == [True, [[0, 1, 0]]], state
        assert state["RedBox"] == [True, [[1, 0, 0]] + [[0, 0, 1]] * 5], state
        assert state["HiddenBox"][0] is False and state["Profile"][0] is False, state
        if operation == "feature.create_hole":
            assert state["Pad"][0] is False and state["NewHole_Profile"][0] is False, state
            assert state["NewHole"] == [True, [[0, 1, 0]]], state
        else:
            assert state["Pad"][0] is True, state
        _preview, _diagnostics, scene = convert(root, output.stem)
        # The hidden box at x = 60 mm is not part of the preview.
        assert 0.039 < scene.bounds[1][0] < 0.041, scene.bounds


def verify_step_export(root: Path) -> None:
    """The STEP file has the parts of the preview, with their names and positions."""
    from golden_integration_test import make_external_link_fixture, make_link_array_fixture

    def mixed_visibility(document) -> None:
        def box(name, x, *, hidden=False, parent=None):
            item = document.addObject("Part::Box", name)
            item.Placement.Base = FreeCAD.Vector(x, 0, 0)
            item.Visibility = not hidden
            if parent is not None:
                parent.addObject(item)

        controlled_pad_fixture(document)
        document.getObject("Pad").Visibility = document.getObject("Profile").Visibility = False
        box("ShownBox", 30)
        box("SecretBox", 60, hidden=True)
        assembly = document.addObject("App::Part", "Frame")
        box("FrameBox", 90, parent=assembly)
        box("SecretFrameBox", 120, hidden=True, parent=assembly)
        # The usual way to build with links: the original is hidden, its copies are shown.
        box("Bolt", 150, hidden=True)
        link = document.addObject("App::Link", "BoltCopy")
        link.LinkedObject = document.getObject("Bolt")
        link.Placement.Base = FreeCAD.Vector(180, 0, 0)

    mixed = root / "step-mixed.FCStd"
    save_document(mixed, mixed_visibility)
    # Keep the visibility in the file as the FreeCAD window does.
    providers = "".join(
        f'<ViewProvider name="{name}"><Properties><Property name="Visibility">'
        f'<Bool value="false"/></Property></Properties></ViewProvider>'
        for name in ("Pad", "Profile", "SecretBox", "SecretFrameBox", "Bolt")
    )
    with zipfile.ZipFile(mixed, "a") as archive:
        archive.writestr(
            "GuiDocument.xml",
            f"<Document><ViewProviderData>{providers}</ViewProviderData></Document>",
        )
    links = root / "step-links"
    links.mkdir()
    linked = make_external_link_fixture(links)
    array = root / "step-array.FCStd"
    make_link_array_fixture(
        array, expanded=True, explicit_element_states=True, extra_link=True
    )
    scaled = root / "step-scaled.FCStd"
    save_document(scaled, scaled_link_assembly)
    surface = root / "step-surface.FCStd"
    save_document(surface, open_surface)
    mesh = root / "step-mesh.FCStd"
    save_document(mesh, mesh_only)

    def export(source: Path) -> Path:
        output = root / f"{source.stem}.step"
        subprocess.run(
            [sys.executable, str(Path(__file__).with_name("export_step.py")),
             str(source), str(output)],
            check=True, timeout=120,
        )
        return output

    # Without display data, the preview and the STEP file also show the original of the links.
    for source, solids in ((mixed, 4), (linked, 2), (array, None), (scaled, 4), (surface, 0)):
        original = sha256_file(source)
        step = export(source)
        assert sha256_file(source) == original
        text = step.read_text()
        assert str(root) not in text, "The STEP file contains a local path."
        shape = Part.Shape()
        shape.read(str(step))
        assert shape.isValid()
        assert solids is None or len(shape.Solids) == solids, (source.name, len(shape.Solids))
        metadata_path = root / f"{source.stem}-step-metadata.json"
        extract_fcstd_part_metadata(str(source), str(metadata_path))
        geometry = json.loads(metadata_path.read_text())["geometry"]
        assert abs(shape.Volume - geometry.get("volume_mm3", 0)) < 1e-3, (
            source.name, shape.Volume, geometry.get("volume_mm3")
        )
        assert abs(shape.Area - geometry.get("surface_area_mm2", 0)) < 1e-3, source.name
        bounds = shape.BoundBox
        for axis, length in (("x", bounds.XLength), ("y", bounds.YLength), ("z", bounds.ZLength)):
            assert abs(length - geometry["bounding_box"][f"{axis}_mm"]) < 1e-3, source.name
        if source == mixed:
            for name in ("Body", "ShownBox", "Frame", "FrameBox"):
                assert f"PRODUCT('{name}'" in text, name
            assert "Secret" not in text
    assert not export(mesh).exists()


def configured_plate(document) -> None:
    """A plate with FreeCAD's configuration table, as its dialog makes it."""
    sheet = document.addObject("Spreadsheet::Sheet", "Table")
    for cell, value in {
        "A2": "Small", "B2": "100 mm", "C2": "5 mm",
        "A3": "Large", "B3": "180 mm", "C3": "9 mm",
        "A4": "Broken", "B4": "0 mm", "C4": "9 mm",
    }.items():
        sheet.set(cell, value)
    document.recompute()
    sheet.setAlias("B1", "Length")
    sheet.setAlias("C1", "Thickness")
    body = document.addObject("PartDesign::Body", "Body")
    body.addProperty("App::PropertyEnumeration", "Size", "Configuration")
    body.setExpression("Size.Enum", "Table.cells[<<A2:|>>]")
    row = "str(hiddenref(Body.Size) + 2)"
    sheet.setExpression(".cells.Bind.B1.ZZ1", f"tuple(.cells; <<B>> + {row}; <<ZZ>> + {row})")
    document.recompute()
    plate = body.newObject("PartDesign::AdditiveBox", "Plate")
    plate.Width = 60
    plate.setExpression("Length", "Table.Length")
    plate.setExpression("Height", "Table.Thickness")
    document.recompute()
    page = document.addObject("TechDraw::DrawPage", "Page")
    template = document.addObject("TechDraw::DrawSVGTemplate", "Template")
    template.Template = str(
        Path(FreeCAD.getResourceDir())
        / "Mod/TechDraw/Templates/Default_Template_A4_Landscape.svg"
    )
    page.Template = template
    view = document.addObject("TechDraw::DrawViewPart", "View")
    view.Source = [body]
    page.addView(view)


def verify_configurations(root: Path) -> None:
    source = root / "configured.FCStd"
    save_document(source, configured_plate)
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("GuiDocument.xml", "<Document><ViewProviderData/></Document>")
    original = sha256_file(source)
    script = Path(__file__).with_name("apply_configuration.py")

    def choose(name: str) -> tuple[Path, subprocess.CompletedProcess]:
        copy = root / f"configured-{name}.FCStd"
        copy.write_bytes(source.read_bytes())
        return copy, subprocess.run(
            [sys.executable, str(script), str(copy), name],
            check=False, timeout=120, capture_output=True, text=True,
        )

    for name, length, thickness in (("Small", 100, 5), ("Large", 180, 9)):
        copy, result = choose(name)
        assert result.returncode == 0, result.stderr
        # Nothing to change: keep the file as it was sent.
        assert (sha256_file(copy) == original) is (name == "Small")
        metadata_path = root / f"configured-{name}.json"
        extract_fcstd_part_metadata(str(copy), str(metadata_path))
        metadata = json.loads(metadata_path.read_text())
        validate_part_metadata(metadata)
        states = metadata["configurations"][0]
        assert states["kind"] == "model_state"
        assert states["available"] == ["Small", "Large", "Broken"]
        assert states["active"] == name
        volume = metadata["geometry"]["volume_mm3"]
        assert abs(volume - length * 60 * thickness) < 1e-6, (name, volume)
        with zipfile.ZipFile(copy) as archive:
            assert "GuiDocument.xml" in archive.namelist()
    for name, reason in (("Broken", "fail to rebuild"), ("Huge", "It has: Small, Large, Broken")):
        copy, result = choose(name)
        assert result.returncode != 0 and reason in result.stderr, (name, result.stderr)
        assert sha256_file(copy) == original


def verify_reliability_fixtures(root: Path) -> None:
    source = root / "controlled-pad.FCStd"
    save_document(source, controlled_pad_fixture)
    source_hash = sha256_file(source)
    reversed_source = root / "controlled-reversed-pad.FCStd"
    def reversed_pad(document):
        controlled_pad_fixture(document)
        document.getObject("Pad").Reversed = True

    save_document(reversed_source, reversed_pad)
    reversed_hash = sha256_file(reversed_source)
    operations = [
        ("feature.parameter.set_value", "Pad", "length_mm", 10, 12),
        ("material.set", "document", "material", None, "Steel"),
        ("sketch.create", "Body", "feature", {}, {
            "feature_id": "NewSketch", "geometry": "circle", "plane": "XY", "radius_mm": 2,
        }),
        ("feature.create_pad", "Profile", "feature", {}, {
            "feature_id": "NewPad", "length_mm": 12,
        }),
        ("feature.create_pocket", "Profile", "feature", {}, {
            "feature_id": "NewPocket", "depth_mm": 3,
        }),
        ("feature.create_hole", "Body", "feature", {}, {
            "feature_id": "NewHole", "plane": "XY", "x_mm": 5, "y_mm": 5,
            "diameter_mm": 2, "depth_mm": 3,
        }),
        ("feature.create_fillet", "Pad", "feature", {}, {
            "feature_id": "NewFillet", "edge_indices": [1], "radius_mm": 1,
        }),
    ]
    for index, (operation, target, parameter, expected, value) in enumerate(operations):
        native_source = reversed_source if operation in {
            "feature.create_pocket", "feature.create_hole",
        } else source
        plan = root / f"reliability-plan-{index}.json"
        output, report = root / f"reliability-{index}.FCStd", root / f"reliability-{index}.json"
        plan.write_text(json.dumps({
            "operation": operation, "target_id": target, "parameter": parameter,
            "expected_value": expected, "new_value": value, "source_sha256": sha256_file(native_source),
        }))
        try:
            execute(plan, native_source, output, report)
        except (ValueError, RuntimeError) as error:
            raise AssertionError(f"Native reliability fixture failed: {operation}: {error}") from error
        assert json.loads(report.read_text())["requested_postconditions_passed"] is True
        assert sha256_file(source) == source_hash
        assert sha256_file(reversed_source) == reversed_hash

    original_open = FreeCAD.openDocument
    def incorrect_saved_value(path):
        native_document = original_open(path)
        native_document.getObject("Pad").Length = 999
        return native_document

    rejected_report = root / "rejected-saved-result.json"
    rejected_plan = root / "rejected-saved-plan.json"
    rejected_plan.write_text(json.dumps({
        "operation": "feature.parameter.set_value", "target_id": "Pad", "parameter": "length_mm",
        "expected_value": 10, "new_value": 12, "source_sha256": source_hash,
    }))
    FreeCAD.openDocument = incorrect_saved_value
    try:
        try:
            execute(rejected_plan, source, root / "rejected-saved.FCStd", rejected_report)
        except ValueError as error:
            assert "Saved native parameter postcondition failed" in str(error)
        else:
            raise AssertionError("An incorrect reopened parameter produced a success report")
        assert not rejected_report.exists()
    finally:
        FreeCAD.openDocument = original_open

    document = FreeCAD.openDocument(str(source))
    try:
        def observed_recompute():
            document.recompute()
            document.getObject("Body").Placement.Base = FreeCAD.Vector(10, 0, 0)
            return True

        # Use native placement matrices with a controlled recompute side effect;
        # this does not claim availability of a native assembly solver-status API.
        succeeded, error, diagnostics = recompute_for_extraction(SimpleNamespace(
            Objects=document.Objects, recompute=observed_recompute,
        ))
        assert succeeded and error is None
        assert any(d["code"] == "RECOMPUTE_CHANGED_PLACEMENTS" for d in diagnostics)
    finally:
        close_document_safely(document, FreeCAD)
    assert sha256_file(source) == source_hash

    import fcstd_to_modelryx_glb as converter

    original_recompute = converter.recompute_for_extraction
    def moved_recompute(native_document):
        def recompute():
            native_document.recompute()
            native_document.getObject("Body").Placement.Base = FreeCAD.Vector(10, 0, 0)
            return True

        return recompute_for_extraction(SimpleNamespace(
            Objects=native_document.Objects, recompute=recompute,
        ))

    converter.recompute_for_extraction = moved_recompute
    try:
        metadata_path = root / "moved-metadata.json"
        extract_fcstd_part_metadata(str(source), str(metadata_path))
        metadata = json.loads(metadata_path.read_text())
        assert metadata["quality"]["sections"]["geometry"]["status"] == "partial"
        assert any("Recompute changed" in row["text"] for row in metadata["quality"]["warnings"])
        package_path = root / "moved.pfg"
        convert_fcstd_to_modelryx_package(str(source), str(package_path))
        with zipfile.ZipFile(package_path) as package:
            diagnostics = json.loads(package.read("diagnostics.json"))
        assert any(w["code"] == "RECOMPUTE_CHANGED_PLACEMENTS" for w in diagnostics["warnings"])
    finally:
        converter.recompute_for_extraction = original_recompute
    assert sha256_file(source) == source_hash


def sketch_angle_edit_fixture(document) -> None:
    document.addObject("Part::Box", "Solid")
    sketch = document.addObject("Sketcher::SketchObject", "Sketch")
    line = sketch.addGeometry(
        Part.LineSegment(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(5, 5, 0)), False
    )
    sketch.addConstraint(Sketcher.Constraint("Angle", line, 0.7853981633974483))


def open_surface(document) -> None:
    surface = document.addObject("Part::Feature", "OpenSurface")
    surface.Shape = Part.makePlane(30, 20)


def open_face_compound(document) -> None:
    surface = document.addObject("Part::Feature", "OpenFaces")
    surface.Shape = Part.makeCompound(Part.makeBox(30, 20, 10).Faces[:5])
    assert surface.Shape.Volume > 0 and not surface.Shape.Solids


def mixed_solid_surface(document) -> None:
    feature = document.addObject("Part::Feature", "MixedGeometry")
    box = Part.makeBox(1, 2, 3)
    surface = Part.makePlane(30, 20, FreeCAD.Vector(0, 0, 10))
    feature.Shape = Part.makeCompound([box, surface])
    assert abs(feature.Shape.Volume - 6) > 1


def subtractive_prism(document) -> None:
    body = document.addObject("PartDesign::Body", "Body")
    base = body.newObject("PartDesign::AdditiveBox", "Base")
    base.Length = base.Width = base.Height = 20
    document.recompute()
    cut = body.newObject("PartDesign::SubtractivePrism", "PrismCut")
    cut.Circumradius = 2
    cut.Height = 20
    cut.Placement.Base = FreeCAD.Vector(10, 10, 0)


def wire_only(document) -> None:
    wire = document.addObject("Part::Feature", "WireOnly")
    wire.Shape = Part.makePolygon(
        [
            FreeCAD.Vector(0, 0, 0),
            FreeCAD.Vector(10, 0, 0),
            FreeCAD.Vector(10, 10, 0),
        ]
    )


def mesh_only(document) -> None:
    feature = document.addObject("Mesh::Feature", "ScanMesh")
    mesh = Mesh.Mesh()
    mesh.addFacet(
        FreeCAD.Vector(0, 0, 0),
        FreeCAD.Vector(20, 0, 0),
        FreeCAD.Vector(0, 10, 5),
    )
    feature.Mesh = mesh


def techdraw_page(document) -> None:
    feature = document.addObject("Part::Feature", "DrawingSource")
    feature.Shape = Part.makeBox(20, 10, 5)
    page = document.addObject("TechDraw::DrawPage", "Page")
    template = document.addObject("TechDraw::DrawSVGTemplate", "Template")
    template.Template = str(
        Path(FreeCAD.getResourceDir())
        / "Mod"
        / "TechDraw"
        / "Templates"
        / "Default_Template_A4_Landscape.svg"
    )
    page.Template = template
    view = document.addObject("TechDraw::DrawViewPart", "DrawingView")
    view.Source = [feature]
    page.addView(view)
    document.recompute()
    dimension = document.addObject("TechDraw::DrawViewDimension", "LengthDimension")
    dimension.Type = "DistanceX"
    dimension.References2D = [(view, ["Edge0"])]
    dimension.EqualTolerance = False
    dimension.OverTolerance = 0.1
    dimension.UnderTolerance = -0.05
    page.addView(dimension)
    angular = document.addObject("TechDraw::DrawViewDimension", "AngleDimension")
    angular.Type = "Angle"
    angular.EqualTolerance = False
    angular.OverTolerance = 1.25
    angular.UnderTolerance = -0.5
    angular.References2D = [(view, ["Edge0", "Edge2"])]
    page.addView(angular)


def empty_techdraw_page(document) -> None:
    techdraw_page(document)
    for name in ("LengthDimension", "AngleDimension", "DrawingView"):
        document.removeObject(name)


def framed_techdraw_page(document) -> None:
    empty_techdraw_page(document)
    template = document.getObject("Template")
    template.Template = str(Path(template.Template).parent / "ISO" / "A4_Landscape_TD.svg")


def export_pdf(source: Path) -> list[int]:
    """Export the drawing as the worker does; return the number of straight lines per page."""
    pdf = source.with_suffix(".pdf")
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("export_techdraw_pdf.py")),
         str(source), str(pdf)],
        check=True, timeout=120,
    )
    return [
        page.get_contents().get_data().split().count(b"l") for page in PdfReader(str(pdf)).pages
    ]


def two_techdraw_pages(document) -> None:
    techdraw_page(document)
    page = document.addObject("TechDraw::DrawPage", "SecondPage")
    template = document.addObject("TechDraw::DrawSVGTemplate", "SecondTemplate")
    template.Template = document.getObject("Template").Template
    page.Template = template
    view = document.addObject("TechDraw::DrawViewPart", "SecondView")
    view.Source = [document.getObject("DrawingSource")]
    page.addView(view)


def techdraw_circular_dimensions(document) -> None:
    cylinder = document.addObject("Part::Feature", "Cylinder")
    cylinder.Shape = Part.makeCylinder(5, 10)
    page = document.addObject("TechDraw::DrawPage", "Page")
    template = document.addObject("TechDraw::DrawSVGTemplate", "Template")
    template.Template = str(
        Path(FreeCAD.getResourceDir())
        / "Mod"
        / "TechDraw"
        / "Templates"
        / "Default_Template_A4_Landscape.svg"
    )
    page.Template = template
    view = document.addObject("TechDraw::DrawViewPart", "CircleView")
    view.Source = [cylinder]
    view.Direction = FreeCAD.Vector(0, 0, 1)
    page.addView(view)
    document.recompute()
    for name, dimension_type in (("Radius", "Radius"), ("Diameter", "Diameter")):
        dimension = document.addObject("TechDraw::DrawViewDimension", name)
        dimension.Type = dimension_type
        dimension.References2D = [(view, ["Edge0"])]
        if name == "Radius":
            dimension.EqualTolerance = True
            dimension.OverTolerance = 0.25
        page.addView(dimension)
    for name, type_id in (
        ("Section", "TechDraw::DrawViewSection"),
        ("Detail", "TechDraw::DrawViewDetail"),
    ):
        derived = document.addObject(type_id, name)
        derived.BaseView = view
        page.addView(derived)
    balloon = document.addObject("TechDraw::DrawViewBalloon", "Balloon")
    balloon.SourceView = view
    balloon.Text = "42"
    page.addView(balloon)
    weld = document.addObject("TechDraw::DrawWeldSymbol", "Weld")
    weld.FieldWeld = True
    weld.AllAround = True
    weld.AlternatingWeld = True
    weld.TailText = "WELD SPEC"
    page.addView(weld)
    symbol = document.addObject("TechDraw::DrawViewSymbol", "GenericSymbol")
    symbol.Symbol = '<svg xmlns="http://www.w3.org/2000/svg"><text>Ra 3.2</text></svg>'
    page.addView(symbol)
    symbols = Path(FreeCAD.getResourceDir()) / "Mod" / "TechDraw" / "Symbols"
    for name, path in (("DatumSymbol", "misc/Datum_Right.svg"),
                       ("SurfaceSymbol", "surface-roughness-symbols/Roughness.svg"),
                       ("ToleranceFrame", "gd-and-t/FlatnessFrame.svg"),
                       ("ToleranceSymbol", "gd-and-t/position.svg")):
        native_symbol = document.addObject("TechDraw::DrawViewSymbol", name)
        native_symbol.Symbol = (symbols / path).read_text(encoding="utf-8")
        page.addView(native_symbol)
    tiles = [obj for obj in document.Objects if getattr(obj, "TileParent", None) == weld]
    assert tiles
    tiles[0].LeftText = "8"


def large_assembly(document) -> None:
    source = document.addObject("Part::Feature", "SharedFastener")
    source.Shape = Part.makeCylinder(2, 8)
    source.Label = "Shared fastener source"
    assembly = document.addObject("App::Part", "LargeAssembly")
    assembly.Label = "Large assembly"
    for index in range(300):
        link = document.addObject("App::Link", f"Fastener{index:04d}")
        link.LinkedObject = source
        link.Label = f"Fastener {index + 1}"
        link.Placement.Base = FreeCAD.Vector((index % 30) * 6, (index // 30) * 6, 0)
        assembly.addObject(link)


def scaled_link_assembly(document) -> None:
    source = document.addObject("Part::Feature", "Source")
    source.Shape = Part.makeBox(2, 3, 4)
    assembly = document.addObject("App::Part", "ScaledAssembly")
    for index in range(3):
        link = document.addObject("App::Link", f"Link{index}")
        link.LinkedObject = source
        link.Placement.Base = FreeCAD.Vector(index * 10, 0, 0)
        if index == 2:
            link.Scale = 2
        assembly.addObject(link)


def workbench_marker(model: str):
    def build(document) -> None:
        assembly = document.addObject("App::Part", f"{model}Assembly")
        assembly.Label = f"{model} fixture"
        component = document.addObject("Part::Feature", f"{model}Component")
        component.Shape = Part.makeBox(5, 5, 5)
        assembly.addObject(component)

    return build


def rounded_block(document) -> None:
    box = document.addObject("Part::Box", "Box")
    box.Length, box.Width, box.Height = 40, 30, 20
    drill = document.addObject("Part::Cylinder", "Drill")
    drill.Radius, drill.Height = 6, 20
    drill.Placement.Base = FreeCAD.Vector(20, 15, 0)
    cut = document.addObject("Part::Cut", "Cut")
    cut.Base, cut.Tool = box, drill
    document.recompute()
    fillet = document.addObject("Part::Fillet", "Rounded")
    fillet.Base = cut
    fillet.Edges = [
        (index, 4, 4)
        for index, edge in enumerate(cut.Shape.Edges, start=1)
        if edge.Curve.TypeId == "Part::GeomLine"
    ]
    for item in (box, drill, cut):
        item.Visibility = False


def verify_files_for_printing(root: Path) -> None:
    """STL and 3MF have closed solids with the volume and position of the part."""
    for builder, solids in ((multi_body, 2), (rounded_block, 1), (open_surface, 0), (mesh_only, 0)):
        source = root / f"print-{builder.__name__}.FCStd"
        save_document(source, builder)
        original = sha256_file(source)
        outputs = [source.with_suffix(suffix) for suffix in (".stl", ".3mf")]
        subprocess.run(
            [sys.executable, str(Path(__file__).with_name("export_mesh.py")),
             str(source), *map(str, outputs)],
            check=True, timeout=120,
        )
        assert sha256_file(source) == original
        assert [output.exists() for output in outputs] == [solids > 0] * 2, builder.__name__
        if not solids:
            continue
        step = source.with_suffix(".step")
        subprocess.run(
            [sys.executable, str(Path(__file__).with_name("export_step.py")), str(source), str(step)],
            check=True, timeout=120,
        )
        shape = Part.read(str(step))
        assert len(shape.Solids) == solids
        for output in outputs:
            mesh = Mesh.read(str(output))
            assert mesh.countComponents() == solids and mesh.isSolid(), output.name
            assert abs(mesh.Volume / shape.Volume - 1) < 2e-3, (output.name, mesh.Volume)
            for name in ("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"):
                difference = getattr(mesh.BoundBox, name) - getattr(shape.BoundBox, name)
                assert abs(difference) < 0.05, (output.name, name)
        with zipfile.ZipFile(outputs[1]) as archive:
            model = archive.read("3D/3dmodel.model").decode()
        assert 'unit="millimeter"' in model and model.count("<object ") == solids


def verify_sizes(root: Path) -> None:
    """Every size has its own measurements and files. A size that does not rebuild says why."""
    source = root / "sizes.FCStd"
    save_document(source, configured_plate)
    script = Path(__file__).with_name("export_sizes.py")

    def export(path: Path) -> Path:
        output = path.with_suffix(".zip")
        subprocess.run(
            [sys.executable, str(script), str(path), str(output)], check=True, timeout=120
        )
        return output

    original = sha256_file(source)
    with zipfile.ZipFile(export(source)) as archive:
        archive.extractall(root / "sizes")
    assert sha256_file(source) == original
    found = json.loads((root / "sizes/sizes.json").read_text(encoding="utf-8"))
    assert (found["active"], found["total"], found["notSaved"]) == ("Small", 3, None)
    assert found["parameters"] == ["Length", "Thickness"]
    small, large, broken = found["sizes"]
    assert broken["name"] == "Broken" and "fail to rebuild" in broken["error"]
    assert broken["files"] == broken["parameters"] == {}
    for size, name, length, thickness in ((small, "Small", 100, 5), (large, "Large", 180, 9)):
        assert (size["name"], size["error"]) == (name, None)
        assert size["parameters"] == {"Length": f"{length} mm", "Thickness": f"{thickness} mm"}
        assert size["overall_mm"] == [length, 60, thickness]
        assert abs(size["volume_mm3"] - length * 60 * thickness) < 1e-6
        for entry in size["files"].values():
            file = root / "sizes" / entry["path"]
            assert sha256_file(file) == entry["sha256"]
            assert file.stat().st_size == entry["byte_size"]
        step = Part.read(str(root / "sizes" / size["files"]["step"]["path"]))
        assert abs(step.Volume - size["volume_mm3"]) < 1e-3
        # The file of a size opens in that size, and still has the whole table.
        part = root / "sizes" / size["files"]["source"]["path"]
        metadata_path = root / "size.json"
        extract_fcstd_part_metadata(str(part), str(metadata_path))
        metadata = json.loads(metadata_path.read_text())
        assert metadata["configurations"][0]["active"] == name
        assert metadata["geometry"]["volume_mm3"] == size["volume_mm3"]
    # A part from a newer FreeCAD is measured, but this one does not save it.
    newer = root / "sizes-newer.FCStd"
    version = ".".join(FreeCAD.Version()[:2])
    with zipfile.ZipFile(source) as archive:
        saved = re.search(r'ProgramVersion="([^"]*)"', archive.read("Document.xml").decode())[1]
    rewrite_document_xml(source, newer, (f'ProgramVersion="{saved}"', 'ProgramVersion="99.1R1"'))
    with zipfile.ZipFile(export(newer)) as archive:
        found = json.loads(archive.read("sizes.json"))
    assert f"this worker has FreeCAD {version}" in found["notSaved"]
    assert set(found["sizes"][0]["files"]) == {"step"}
    single = root / "sizes-none.FCStd"
    save_document(single, multi_body)
    assert not export(single).exists()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--compatibility-candidate",
        action="store_true",
        help="Run the release fixtures on a non-production FreeCAD runtime without changing support policy.",
    )
    args = parser.parse_args()
    installed = tuple(str(value) for value in FreeCAD.Version()[:3])
    assert args.compatibility_candidate or installed in SUPPORTED_FREECAD_VERSIONS, (
        f"Release fixture image uses FreeCAD {installed}, expected one of {SUPPORTED_FREECAD_VERSIONS}."
    )
    with tempfile.TemporaryDirectory(prefix="modelryx-production-fixtures-") as directory:
        root = Path(directory)
        verify_reliability_fixtures(root)
        verify_edits_keep_what_freecad_cannot_load(root)
        verify_edits_keep_display_settings(root)
        verify_step_export(root)
        verify_configurations(root)
        verify_files_for_printing(root)
        verify_sizes(root)
        verify_automatic_drawings(root, save_document, extract_fcstd_part_metadata)
        verify_redrawing(root, save_document)
        verify_new_parts(root, extract_fcstd_part_metadata)

        edit_source = root / "sketch-edit.FCStd"
        save_document(edit_source, sketch_edit_fixture)
        inspection_path = root / "sketch-edit-metadata.json"
        extract_fcstd_part_metadata(str(edit_source), str(inspection_path))
        validate_part_metadata(json.loads(inspection_path.read_text()))
        plan = {"operation": "sketch.constraint.set_value", "target_id": "Sketch",
                "parameter": "Constraints[0]", "expected_value": 5.0, "new_value": 7.0,
                "unit": "mm", "source_sha256": sha256_file(edit_source)}
        edit_plan, edit_output, edit_report = root / "plan.json", root / "edited.FCStd", root / "edit-report.json"
        edit_plan.write_text(json.dumps(plan), encoding="utf-8")
        execute(edit_plan, edit_source, edit_output, edit_report)
        report = json.loads(edit_report.read_text())
        assert report["observed_before"] == 5.0 and report["observed_after"] == 7.0
        assert report["output_sha256"] == sha256_file(edit_output)
        assert sha256_file(edit_source) == plan["source_sha256"]
        angle_source = root / "sketch-angle.FCStd"
        save_document(angle_source, sketch_angle_edit_fixture)
        angle_plan = {**plan, "source_sha256": sha256_file(angle_source), "unit": "deg",
                      "expected_value": 45.0, "new_value": 60.0}
        edit_plan.write_text(json.dumps(angle_plan), encoding="utf-8")
        execute(edit_plan, angle_source, root / "angle-result.FCStd", root / "angle-report.json")
        angle_report = json.loads((root / "angle-report.json").read_text())
        assert abs(angle_report["observed_after"] - 60) < 1e-7
        for change in ({"unit": "deg"}, {"expected_value": 9.0}, {"parameter": "Constraints[99]"}):
            edit_plan.write_text(json.dumps({**plan, **change}), encoding="utf-8")
            try:
                execute(edit_plan, edit_source, root / "invalid.FCStd", root / "invalid.json")
            except (ValueError, RuntimeError):
                pass
            else:
                raise AssertionError(f"Invalid sketch edit was accepted: {change}")
        assert not (root / "invalid.FCStd").exists()
        for state in ("reference", "inactive", "expression"):
            def rejected_sketch(document):
                sketch_edit_fixture(document)
                sketch = document.getObject("Sketch")
                if state == "reference":
                    sketch.setDriving(0, False)
                elif state == "inactive":
                    sketch.setActive(0, False)
                else:
                    sketch.setExpression("Constraints[0]", "5 mm")

            rejected_source = root / f"{state}.FCStd"
            save_document(rejected_source, rejected_sketch)
            edit_plan.write_text(json.dumps({**plan, "source_sha256": sha256_file(rejected_source)}))
            try:
                execute(edit_plan, rejected_source, root / "invalid.FCStd", root / "invalid.json")
            except (ValueError, RuntimeError):
                pass
            else:
                raise AssertionError(f"{state} sketch constraint was editable")
        assert not (root / "invalid.FCStd").exists()

        save_document(root / "multi-body.FCStd", multi_body)
        preview, diagnostics, scene = convert(root, "multi-body")
        bodies = [item for item in preview["items"] if item["nodeType"] == "body"]
        assert len(bodies) == 2
        assert diagnostics["statistics"]["meshes"] == 1
        assert len(scene.graph.nodes_geometry) == 2

        save_document(root / "open-surface.FCStd", open_surface)
        convert(root, "open-surface")
        metadata = json.loads((root / "open-surface.part-metadata.json").read_text())
        assert metadata["geometry"]["topology"]["solid_count"] == 0
        assert metadata["geometry"]["topology"]["face_count"] == 1

        save_document(root / "open-face-compound.FCStd", open_face_compound)
        convert(root, "open-face-compound")
        metadata = json.loads((root / "open-face-compound.part-metadata.json").read_text())
        validate_part_metadata(metadata)
        assert metadata["geometry"]["topology"]["solid_count"] == 0
        assert "volume_mm3" not in metadata["geometry"]

        save_document(root / "mixed-solid-surface.FCStd", mixed_solid_surface)
        convert(root, "mixed-solid-surface")
        metadata = json.loads((root / "mixed-solid-surface.part-metadata.json").read_text())
        validate_part_metadata(metadata)
        assert metadata["geometry"]["topology"]["solid_count"] == 1
        assert metadata["geometry"]["volume_mm3"] == 6

        save_document(root / "subtractive-prism.FCStd", subtractive_prism)
        convert(root, "subtractive-prism")
        prism_metadata = json.loads((root / "subtractive-prism.part-metadata.json").read_text())
        validate_part_metadata(prism_metadata)
        prism = next(
            item
            for item in prism_metadata["features"]["items"]
            if item["id"] == "PrismCut"
        )
        assert (prism["type"], prism["operation"]) == ("EXTRUSION", "cut")
        assert prism["properties"]["circumradius_mm"] == 2
        assert prism["properties"]["height_mm"] == 20

        save_document(root / "wire-only.FCStd", wire_only)
        _, diagnostics, _ = convert(root, "wire-only")
        metadata = json.loads((root / "wire-only.part-metadata.json").read_text())
        assert diagnostics["statistics"]["triangles"] > 0
        assert metadata["geometry"]["topology"]["face_count"] == 0
        assert metadata["geometry"]["topology"]["edge_count"] == 2
        extract_fcstd_part_metadata(str(root / "wire-only.FCStd"), str(root / "wire-metadata.json"))
        wire_metadata = json.loads((root / "wire-metadata.json").read_text())
        metadata["source"].pop("extracted_at")
        wire_metadata["source"].pop("extracted_at")
        assert wire_metadata == metadata

        save_document(root / "mesh-only.FCStd", mesh_only)
        _, diagnostics, scene = convert(root, "mesh-only")
        metadata = json.loads((root / "mesh-only.part-metadata.json").read_text())
        assert diagnostics["statistics"]["triangles"] == 1
        assert len(scene.graph.nodes_geometry) == 1
        assert metadata["geometry"]["topology"]["face_count"] == 1
        assert metadata["geometry"]["topology"]["vertex_count"] == 3
        assert metadata["geometry"]["bounding_box"] == {
            "x_mm": 20.0,
            "y_mm": 10.0,
            "z_mm": 5.0,
        }
        extract_fcstd_part_metadata(str(root / "mesh-only.FCStd"), str(root / "mesh-metadata.json"))
        mesh_metadata = json.loads((root / "mesh-metadata.json").read_text())
        metadata["source"].pop("extracted_at")
        mesh_metadata["source"].pop("extracted_at")
        assert mesh_metadata == metadata

        save_document(root / "techdraw.FCStd", techdraw_page)
        save_document(root / "two-pages.FCStd", two_techdraw_pages)
        save_document(root / "empty-page.FCStd", empty_techdraw_page)
        [frame_lines] = export_pdf(root / "empty-page.FCStd")
        save_document(root / "framed-page.FCStd", framed_techdraw_page)
        [framed_lines] = export_pdf(root / "framed-page.FCStd")
        assert framed_lines > frame_lines + 100, "The frame and title block are missing."
        page_lines = export_pdf(root / "two-pages.FCStd")
        assert len(page_lines) == 2
        # The view of a box adds at least four lines to the blank default template.
        assert all(count >= frame_lines + 4 for count in page_lines), (frame_lines, page_lines)
        convert(root, "techdraw")
        drawing_metadata = json.loads((root / "techdraw.part-metadata.json").read_text())
        validate_part_metadata(drawing_metadata)
        dimension = next(
            item
            for item in drawing_metadata["drawings"][0]["entities"]
            if item["id"] == "LengthDimension"
        )
        assert dimension["subtype"] == "linear"
        assert dimension["upper"] == 0.1
        assert dimension["lower"] == -0.05
        assert "value" in dimension, "TechDraw could not resolve the projected length dimension."
        assert isinstance(dimension["value"], (int, float))
        assert not isinstance(dimension["value"], bool)
        assert dimension["unit"] == "mm"
        assert [item["target"] for item in dimension["references"]] == ["drawing"]
        assert dimension["references"][0]["object"] == "DrawingView"
        assert dimension["references"][0]["subelements"] == ["Edge0"]
        view = next(
            item
            for item in drawing_metadata["drawings"][0]["entities"]
            if item["id"] == "DrawingView"
        )
        assert view["references"][0]["target"] == "model"
        assert view["references"][0]["object"] == "DrawingSource"
        angular = next(
            item
            for item in drawing_metadata["drawings"][0]["entities"]
            if item["id"] == "AngleDimension"
        )
        assert angular["subtype"] == "angular"
        assert angular["value"] == 90, angular["value"]
        assert angular["unit"] == "deg"
        assert angular["upper"] == 1.25
        assert angular["lower"] == -0.5
        with zipfile.ZipFile(root / "techdraw.pfg") as package:
            manifest = json.loads(package.read("manifest.json"))
            assert len(manifest["drawings"]) == 1
            drawing = manifest["drawings"][0]
            assert drawing["edgeCount"] > 0
            assert package.read(drawing["file"]).startswith(b"\x89PNG\r\n\x1a\n")

        circular_source = root / "circular-dimensions.FCStd"
        circular_metadata_path = root / "circular-dimensions.json"
        save_document(circular_source, techdraw_circular_dimensions)
        extract_fcstd_part_metadata(str(circular_source), str(circular_metadata_path))
        circular_metadata = json.loads(circular_metadata_path.read_text())
        validate_part_metadata(circular_metadata)
        dimensions = {
            item["id"]: item
            for item in circular_metadata["drawings"][0]["entities"]
            if item["type"] == "DIMENSION"
        }
        for name, kind, value in (("Radius", "radial", 5), ("Diameter", "diameter", 10)):
            assert dimensions[name]["subtype"] == kind
            assert dimensions[name]["value"] == value
            assert dimensions[name]["unit"] == "mm"
            assert dimensions[name]["references"][0]["subelements"] == ["Edge0"]
        assert dimensions["Radius"]["upper"] == 0.25
        assert dimensions["Radius"]["lower"] == -0.25
        derived_entities = {
            item["id"]: item for item in circular_metadata["drawings"][0]["entities"]
        }
        assert derived_entities["CircleView"]["properties"]["projection_direction"] == [0, 0, 1]
        for name in ("Section", "Detail", "Balloon"):
            assert derived_entities[name]["references"][0]["object"] == "CircleView"
        assert derived_entities["Balloon"]["item_reference"] == "42"
        assert derived_entities["Weld"]["subtype"] == "weld_symbol"
        assert derived_entities["GenericSymbol"]["type"] == "NOTE"
        from techdraw_semantics import KNOWN_SYMBOL_HASHES
        types = {"datum_feature": "DATUM", "surface_finish": "FINISH", "geometric_tolerance": "GDT"}
        for name, kind in (("DatumSymbol", "datum_feature"), ("SurfaceSymbol", "surface_finish"),
                           ("ToleranceFrame", "geometric_tolerance"),
                           ("ToleranceSymbol", "geometric_tolerance")):
            entity = derived_entities[name]
            if entity["properties"]["symbol_sha256"] in KNOWN_SYMBOL_HASHES:
                assert entity["type"] == types[kind] and entity["subtype"] == kind
            else:
                assert entity["type"] == "NOTE"
        assert len(derived_entities["GenericSymbol"]["properties"]["symbol_sha256"]) == 64
        assert "Symbol" not in derived_entities["GenericSymbol"]["properties"]
        assert derived_entities["Weld"]["properties"]["FieldWeld"] is True
        assert derived_entities["Weld"]["type"] == "WELD"
        assert {
            name: value for name, value in derived_entities["Weld"]["properties"].items()
            if name.startswith("weld_")
        } == {
            "weld_field_weld": True, "weld_all_around": True, "weld_alternating": True,
            "weld_tail_text": "WELD SPEC",
        }
        weld_tiles = [
            item
            for item in derived_entities.values()
            if item.get("subtype") == "weld_symbol_tile"
        ]
        assert any(item["properties"].get("LeftText") == "8" for item in weld_tiles)
        assert any(item["properties"].get("weld_left_text") == "8" for item in weld_tiles)
        assert all(item["references"][0]["object"] == "Weld" for item in weld_tiles)
        assert circular_metadata["quality"]["sections"]["gdt"]["status"] == "partial"
        assert circular_metadata["drawings"][0]["tolerances_complete"] is False

        corrupt = root / "corrupt.FCStd"
        corrupt.write_bytes(b"PK\x03\x04not-a-valid-freecad-document")
        try:
            convert_fcstd_to_modelryx_package(str(corrupt), str(root / "corrupt.pfg"))
        except Exception:  # noqa: BLE001, S110 - native failures vary by FreeCAD release
            pass
        else:
            raise AssertionError("Corrupt FCStd input was accepted")

        save_document(root / "large-assembly.FCStd", large_assembly)
        preview, diagnostics, scene = convert(root, "large-assembly")
        fasteners = [item for item in preview["items"] if item["name"].startswith("Fastener ")]
        assert len(fasteners) == 300
        assert len({item["occurrenceId"] for item in fasteners}) == 300
        assert diagnostics["statistics"]["meshes"] == 1
        assert diagnostics["statistics"]["tessellationCacheHits"] == 299
        assert diagnostics["statistics"]["edgeCacheHits"] == 299
        assert diagnostics["statistics"]["objectCount"] >= 301
        assert diagnostics["statistics"]["tessellationMs"] >= 0
        assert diagnostics["statistics"]["edgeDiscretizationMs"] >= 0
        provider_durations = diagnostics["statistics"]["providerDurationsMs"]
        assert {"documentHealth", "parameters", "sketches", "assembly", "techdraw"} <= set(
            provider_durations
        )
        assert all(duration >= 0 for duration in provider_durations.values())
        # The headless source visibility is unknown, so retain the source as a
        # possible independent occurrence in addition to the 300 links.
        assert len(scene.graph.nodes_geometry) == 301

        save_document(root / "scaled-links.FCStd", scaled_link_assembly)
        _, scaled_diagnostics, scaled_scene = convert(root, "scaled-links")
        assert scaled_diagnostics["statistics"]["tessellationCacheHits"] == 1
        assert scaled_diagnostics["statistics"]["edgeCacheHits"] == 1
        assert scaled_diagnostics["statistics"]["meshes"] == 2
        assert len(scaled_scene.graph.nodes_geometry) == 4
        assert scaled_scene.bounds.round(6).tolist() == [[0.0, 0.0, 0.0], [0.024, 0.006, 0.008]]

        for model in ("Assembly3", "Assembly4"):
            name = model.casefold()
            save_document(root / f"{name}.FCStd", workbench_marker(model))
            convert(root, name)
            metadata = json.loads((root / f"{name}.part-metadata.json").read_text())
            assert metadata["native"]["assembly_model"] == model.upper()
            requirement = metadata["native"]["workbench_requirements"][0]
            assert requirement["assembly_model"] == model.upper()
            assert requirement["required_modules"]
            assert "missing_modules" in requirement

    print("FreeCAD production fixture suite passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
