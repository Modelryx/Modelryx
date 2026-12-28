"""Build a new FreeCAD part from a checked form, and measure the result.

Every size has a name, so that it can be changed later. The part is only handed over if no sketch
has a loose size, and the finished solid has the size, the volume and the holes of the form.
"""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from typing import Any

import FreeCAD  # type: ignore
import Part  # type: ignore
import Sketcher  # type: ignore
from create_drawing import _Solid
from display_data import GUI_DOCUMENT
from modelryx_freecad_shared import close_document_safely
from modelryx_worker_sdk.part_form import (
    THREADS,
    FormError,
    Hole,
    PartForm,
    Pocket,
    Slot,
    read_form,
    volume,
)

MAX_FORM_BYTES = 256 * 1024
TOLERANCE = 1e-4  # mm


class _Sketch:
    """A sketch on a face of the part, with named sizes measured from its corner or center."""

    def __init__(self, body: Any, name: str, plane: str, offset: str | None):
        self.sketch = body.newObject("Sketcher::SketchObject", name)
        origin = next(item for item in body.Origin.OriginFeatures if item.Role == plane)
        self.sketch.AttachmentSupport = (origin, [""])
        self.sketch.MapMode = "FlatFace"
        if offset is not None:
            # The face moves when the size of the part changes, and the sketch with it.
            self.sketch.setExpression("AttachmentOffset.Base.z", offset)

    def line(self, start: tuple[float, float], end: tuple[float, float], helper: bool = False) -> int:
        vector = FreeCAD.Vector
        return self.sketch.addGeometry(
            Part.LineSegment(vector(*start, 0), vector(*end, 0)), helper
        )

    def circle(self, center: tuple[float, float], diameter: float, helper: bool = False) -> int:
        return self.sketch.addGeometry(
            Part.Circle(FreeCAD.Vector(*center, 0), FreeCAD.Vector(0, 0, 1), diameter / 2), helper
        )

    def point(self, place: tuple[float, float]) -> int:
        return self.sketch.addGeometry(Part.Point(FreeCAD.Vector(*place, 0)), True)

    def arc(self, center: tuple[float, float], radius: float, start: float, end: float) -> int:
        circle = Part.Circle(FreeCAD.Vector(*center, 0), FreeCAD.Vector(0, 0, 1), radius)
        return self.sketch.addGeometry(Part.ArcOfCircle(circle, start, end), False)

    def rectangle(
        self, left: float, bottom: float, right: float, top: float, radius: float, names: str = ""
    ) -> tuple[list[int], list[int]]:
        """Lines and corner arcs of a rectangle with named sizes, which still has to be placed.

        The corners are part of the sketch, because a separate rounding loses its edges in some
        versions of FreeCAD when the rectangle changes.
        """
        r = radius
        lines = [
            self.line((left + r, bottom), (right - r, bottom)),
            self.line((right, bottom + r), (right, top - r)),
            self.line((right - r, top), (left + r, top)),
            self.line((left, top - r), (left, bottom + r)),
        ]
        for index, line in enumerate(lines):
            self.fix("Vertical" if index % 2 else "Horizontal", line)
        arcs = []
        if radius:
            quarter = math.pi / 2
            # Each one after the line of the same number.
            arcs = [
                self.arc(center, radius, (index - 1) * quarter, index * quarter)
                for index, center in enumerate((
                    (right - r, bottom + r), (right - r, top - r), (left + r, top - r),
                    (left + r, bottom + r),
                ))
            ]
            for index, arc in enumerate(arcs):
                # Tangent at the ends, which also joins them.
                self.fix("Tangent", lines[index], 2, arc, 1)
                self.fix("Tangent", arc, 2, lines[(index + 1) % 4], 1)
            for arc in arcs[1:]:
                self.fix("Equal", arcs[0], arc)
            self.size(f"{names}CornerRadius", "Radius", arcs[0], radius)
        else:
            for index, line in enumerate(lines):
                self.fix("Coincident", line, 2, lines[(index + 1) % 4], 1)
        return lines, arcs

    def fix(self, *arguments: Any) -> int:
        return self.sketch.addConstraint(Sketcher.Constraint(*arguments))

    def size(self, name: str, *arguments: Any) -> None:
        self.sketch.renameConstraint(self.fix(*arguments), name)

    def locked(self, value: str, *arguments: Any) -> None:
        """A value that belongs to the shape, so Modelryx does not offer it for editing."""
        self.sketch.setExpression(f"Constraints[{self.fix(*arguments)}]", value)

    def place(self, geometry: int, point: int, position: tuple[float, float], name: str) -> None:
        """Say how far a point is from the left and bottom edge, or from the center of a disc."""
        for axis, value in enumerate(position):
            if abs(value) < TOLERANCE:
                self.fix("PointOnObject", geometry, point, -2 if axis == 0 else -1)
                continue
            ends = (-1, 1, geometry, point) if value > 0 else (geometry, point, -1, 1)
            self.size(f"{name}{'XY'[axis]}", f"Distance{'XY'[axis]}", *ends, abs(value))


class _Builder:
    def __init__(self, document: Any, form: PartForm):
        self.document, self.form = document, form
        self.body = document.addObject("PartDesign::Body", "Body")
        # Plane, how far the face is from it, and whether features go the other way.
        self.faces: dict[str, tuple[str, str | None, bool]] = {}
        # The diameter that FreeCAD gives to the threaded holes.
        self.drilled: dict[str, float] = {}

    def _finished(self, feature: Any) -> Any:
        self.document.recompute()
        if "Invalid" in feature.State or not feature.Shape.isValid() or len(feature.Shape.Solids) != 1:
            raise ValueError(f"FreeCAD could not make {feature.Label}")
        return feature

    def build(self) -> Any:
        sizes = {name.capitalize(): value for name, value in self.form.sizes.items()}
        {
            "plate": self._plate, "block": self._plate, "disc": self._disc,
            "l_bracket": self._bracket, "u_channel": self._channel,
        }[self.form.shape](sizes)
        for pocket in self.form.pockets:
            self._pocket(pocket)
        for slot in self.form.slots:
            self._slot(slot)
        for hole in self.form.holes:
            self._hole(hole)
        if self.form.material is not None:
            self.body.addProperty("App::PropertyString", "Material", "Modelryx")
            self.body.Material = self.form.material
            self.document.recompute()
        return self.body

    # The shapes ----------------------------------------------------------------------------------

    def _pad(self, sketch: _Sketch, name: str, length: float, backwards: bool = False) -> Any:
        self.document.recompute()
        pad = self.body.newObject("PartDesign::Pad", name)
        pad.Profile, pad.Length, pad.Reversed = sketch.sketch, length, backwards
        return self._finished(pad)

    def _outline(self, sketch: _Sketch, points: list[tuple[float, float]]) -> list[int]:
        """A closed outline of level and upright lines that starts at the origin."""
        lines = [
            sketch.line(start, end)
            for start, end in zip(points, [*points[1:], points[0]], strict=True)
        ]
        for index, line in enumerate(lines):
            sketch.fix("Coincident", line, 2, lines[(index + 1) % len(lines)], 1)
            sketch.fix("Vertical" if index % 2 else "Horizontal", line)
        sketch.fix("Coincident", lines[0], 1, -1, 1)
        return lines

    def _plate(self, sizes: dict[str, float]) -> None:
        width, depth = sizes["Width"], sizes["Depth"]
        upwards = "Thickness" if self.form.shape == "plate" else "Height"
        sketch = _Sketch(self.body, "Profile", "XY_Plane", None)
        lines, _arcs = sketch.rectangle(0, 0, width, depth, self.form.corner_radius)
        sketch.fix("PointOnObject", lines[3], 1, -2)
        sketch.fix("PointOnObject", lines[0], 1, -1)
        sketch.size("Width", "DistanceX", lines[3], 1, lines[1], 1, width)
        sketch.size("Depth", "DistanceY", lines[0], 1, lines[2], 1, depth)
        pad = self._pad(sketch, upwards, sizes[upwards])
        self.faces = {
            "top": ("XY_Plane", f"{pad.Name}.Length", False),
            "front": ("XZ_Plane", None, False),
            "right": ("YZ_Plane", "Profile.Constraints.Width", False),
        }

    def _disc(self, sizes: dict[str, float]) -> None:
        sketch = _Sketch(self.body, "Profile", "XY_Plane", None)
        circle = sketch.circle((0, 0), sizes["Diameter"])
        sketch.fix("Coincident", circle, 3, -1, 1)
        sketch.size("Diameter", "Diameter", circle, sizes["Diameter"])
        pad = self._pad(sketch, "Thickness", sizes["Thickness"])
        self.faces = {"top": ("XY_Plane", f"{pad.Name}.Length", False)}

    def _bracket(self, sizes: dict[str, float]) -> None:
        width, height, thickness = sizes["Width"], sizes["Height"], sizes["Thickness"]
        sketch = _Sketch(self.body, "Profile", "XZ_Plane", None)
        lines = self._outline(sketch, [
            (0, 0), (width, 0), (width, thickness), (thickness, thickness), (thickness, height),
            (0, height),
        ])
        sketch.size("Width", "DistanceX", lines[0], 1, lines[0], 2, width)
        sketch.size("Height", "DistanceY", lines[5], 2, lines[5], 1, height)
        sketch.size("Thickness", "DistanceY", lines[1], 1, lines[1], 2, thickness)
        sketch.fix("Equal", lines[1], lines[4])  # Both legs have one thickness.
        self._pad(sketch, "Depth", sizes["Depth"], backwards=True)
        self.faces = {
            "base": ("XY_Plane", "Profile.Constraints.Thickness", False),
            "wall": ("YZ_Plane", "Profile.Constraints.Thickness", False),
        }

    def _channel(self, sizes: dict[str, float]) -> None:
        width, height, thickness = sizes["Width"], sizes["Height"], sizes["Thickness"]
        inner = width - thickness
        sketch = _Sketch(self.body, "Profile", "XZ_Plane", None)
        lines = self._outline(sketch, [
            (0, 0), (width, 0), (width, height), (inner, height), (inner, thickness),
            (thickness, thickness), (thickness, height), (0, height),
        ])
        sketch.size("Width", "DistanceX", lines[0], 1, lines[0], 2, width)
        sketch.size("Height", "DistanceY", lines[7], 2, lines[7], 1, height)
        sketch.size("Thickness", "DistanceX", lines[2], 2, lines[2], 1, thickness)
        sketch.fix("Equal", lines[1], lines[7])
        sketch.fix("Equal", lines[2], lines[6])
        # The thickness of the base has no line of its own.
        helper = sketch.line((thickness, thickness), (thickness, 0), helper=True)
        sketch.fix("Coincident", helper, 1, lines[4], 2)
        sketch.fix("PointOnObject", helper, 2, lines[0])
        sketch.fix("Vertical", helper)
        sketch.fix("Equal", lines[2], helper)
        self._pad(sketch, "Depth", sizes["Depth"], backwards=True)
        inside = "Profile.Constraints.Width - Profile.Constraints.Thickness"
        self.faces = {
            "base": ("XY_Plane", "Profile.Constraints.Thickness", False),
            "left": ("YZ_Plane", "Profile.Constraints.Thickness", False),
            # From the inside to the outside, so that the other wall stays closed.
            "right": ("YZ_Plane", inside, True),
        }

    # What goes into them -------------------------------------------------------------------------

    def _on(self, face: str, name: str) -> tuple[_Sketch, bool]:
        plane, offset, reversed_ = self.faces[face]
        return _Sketch(self.body, name, plane, offset), reversed_

    def _cut(self, sketch: _Sketch, name: str, depth: float | None, reversed_: bool) -> Any:
        self.document.recompute()
        cut = self.body.newObject("PartDesign::Pocket", name)
        cut.Profile, cut.Reversed = sketch.sketch, reversed_
        if depth is None:
            cut.Type = "ThroughAll"
        else:
            cut.Length = depth
        return self._finished(cut)

    def _pocket(self, pocket: Pocket) -> None:
        name = pocket.name
        sketch, reversed_ = self._on(pocket.face, f"{name}Sketch")
        (left, bottom), _lower_right, (right, top), _upper_left = pocket.corners
        lines, arcs = sketch.rectangle(left, bottom, right, top, pocket.corner_radius, name)
        middle = sketch.point(pocket.center)
        opposite = (arcs[0], 3, arcs[2], 3) if arcs else (lines[0], 1, lines[2], 1)
        sketch.fix("Symmetric", *opposite, middle, 1)
        sketch.size(f"{name}Width", "DistanceX", lines[3], 1, lines[1], 1, pocket.width)
        sketch.size(f"{name}Height", "DistanceY", lines[0], 1, lines[2], 1, pocket.height)
        sketch.place(middle, 1, pocket.center, name)
        self._cut(sketch, name, pocket.depth, reversed_)

    def _slot(self, slot: Slot) -> None:
        name, (start, end), radius = slot.name, slot.ends, slot.width / 2
        sketch, reversed_ = self._on(slot.face, f"{name}Sketch")
        angle = math.radians(slot.angle)
        side = (-radius * math.sin(angle), radius * math.cos(angle))
        half = math.pi / 2
        near = sketch.arc(start, radius, angle + half, angle + 3 * half)
        far = sketch.arc(end, radius, angle - half, angle + half)
        lower = sketch.line(
            (start[0] - side[0], start[1] - side[1]), (end[0] - side[0], end[1] - side[1])
        )
        upper = sketch.line(
            (end[0] + side[0], end[1] + side[1]), (start[0] + side[0], start[1] + side[1])
        )
        # Tangent at the ends, which also joins them.
        for arguments in ((near, 2, lower, 1), (lower, 2, far, 1), (far, 2, upper, 1), (upper, 2, near, 1)):
            sketch.fix("Tangent", *arguments)
        sketch.fix("Equal", near, far)
        axis = sketch.line(start, end, helper=True)
        sketch.fix("Coincident", axis, 1, near, 3)
        sketch.fix("Coincident", axis, 2, far, 3)
        middle = sketch.point(slot.center)
        sketch.fix("Symmetric", axis, 1, axis, 2, middle, 1)
        if slot.angle in {0, 90}:
            sketch.fix("Vertical" if slot.angle else "Horizontal", axis)
        else:
            sketch.size(f"{name}Angle", "Angle", axis, angle)
        sketch.size(f"{name}EndRadius", "Radius", near, radius)
        sketch.size(f"{name}CenterDistance", "Distance", axis, slot.length - slot.width)
        sketch.place(middle, 1, slot.center, name)
        self._cut(sketch, name, slot.depth, reversed_)

    def _hole(self, hole: Hole) -> None:
        name = hole.name
        sketch, reversed_ = self._on(hole.face, f"{name}Sketch")
        circles = [sketch.circle(position, hole.diameter) for position in hole.positions]
        for circle in circles[1:]:
            sketch.fix("Equal", circles[0], circle)
        if hole.bolt_circle is not None:
            self._bolt_circle(sketch, hole, circles)
        else:
            for number, (circle, position) in enumerate(zip(circles, hole.positions, strict=True), 1):
                sketch.place(circle, 3, position, f"{name}_{number}" if len(circles) > 1 else name)
        if hole.thread is None and hole.counterbore is None:
            sketch.size(f"{name}Diameter", "Diameter", circles[0], hole.diameter)
            self._cut(sketch, name, hole.depth, reversed_)
            return
        # The hole feature has its own diameter; the circles only say where the holes are.
        sketch.locked(f"{hole.diameter} mm", "Diameter", circles[0], hole.diameter)
        self.document.recompute()
        feature = self.body.newObject("PartDesign::Hole", name)
        feature.Profile, feature.Reversed = sketch.sketch, reversed_
        if hole.thread is not None:
            feature.ThreadType = "ISOMetricProfile"
            feature.ThreadSize = THREADS[hole.thread]
            feature.Threaded = True
        else:
            feature.ThreadType = "None"
            feature.Diameter = hole.diameter
        feature.DrillPoint = "Flat"
        if hole.depth is None:
            feature.DepthType = "ThroughAll"
        else:
            feature.DepthType, feature.Depth = "Dimension", hole.depth
        if hole.counterbore is not None:
            feature.HoleCutType = "Counterbore"
            if "HoleCutCustomValues" in feature.PropertiesList:
                feature.HoleCutCustomValues = True
            feature.HoleCutDiameter, feature.HoleCutDepth = hole.counterbore
        self._finished(feature)
        self.drilled[name] = float(feature.Diameter)

    def _bolt_circle(self, sketch: _Sketch, hole: Hole, circles: list[int]) -> None:
        circle, name = hole.bolt_circle, hole.name
        ring = sketch.circle(circle.center, circle.diameter, helper=True)
        sketch.size(f"{name}CircleDiameter", "Diameter", ring, circle.diameter)
        sketch.place(ring, 3, circle.center, f"{name}Circle")
        spokes = []
        for number, (item, position) in enumerate(zip(circles, hole.positions, strict=True)):
            spoke = sketch.line(circle.center, position, helper=True)
            sketch.fix("Coincident", spoke, 1, ring, 3)
            sketch.fix("Coincident", spoke, 2, item, 3)
            sketch.fix("PointOnObject", item, 3, ring)
            if number:
                step = 360 / circle.count
                sketch.locked(
                    f"{step!r} deg", "Angle", spokes[-1], 1, spoke, 1, math.radians(step)
                )
            elif circle.start_angle in {0, 180}:
                sketch.fix("Horizontal", spoke)
            elif circle.start_angle in {90, 270}:
                sketch.fix("Vertical", spoke)
            else:
                sketch.size(f"{name}StartAngle", "Angle", spoke, math.radians(circle.start_angle))
            spokes.append(spoke)


# Measuring the result ----------------------------------------------------------------------------


def _loose_sketches(document: Any) -> list[str]:
    loose = []
    for item in document.Objects:
        if item.TypeId == "Sketcher::SketchObject" and (item.solve() != 0 or item.DoF != 0):
            loose.append(str(item.Label))
    return loose


def _check_result(document: Any, body: Any, form: PartForm, drilled: dict[str, float]) -> dict[str, Any]:
    """Compare the finished solid with the form. The part is wrong if anything differs."""
    if loose := _loose_sketches(document):
        raise ValueError(f"These sketches have a size that is not fixed: {', '.join(loose)}")
    if broken := [item.Label for item in document.Objects if "Invalid" in item.State]:
        raise ValueError(f"FreeCAD could not make {', '.join(broken)}")
    shape = body.Shape
    if len(shape.Solids) != 1 or not shape.isValid():
        raise ValueError("The part is not one valid solid")
    sizes, box = form.sizes, shape.optimalBoundingBox(False, False)
    upwards = sizes.get("height", sizes.get("thickness"))
    across = sizes.get("diameter")
    wanted = (across, across, upwards) if across else (sizes["width"], sizes["depth"], upwards)
    if any(
        abs(measured - value) > TOLERANCE
        for measured, value in zip((box.XLength, box.YLength, box.ZLength), wanted, strict=True)
    ):
        raise ValueError("The part does not have the size of the form")
    expected = volume(form, drilled)
    if expected is not None and abs(shape.Volume - expected) > max(1e-3, expected * 1e-7):
        raise ValueError(
            f"The part has a volume of {shape.Volume:.3f} mm³ instead of {expected:.3f} mm³"
        )
    _check_holes(shape, form, drilled)
    return {
        "shape": form.shape,
        "size_mm": [round(value, 6) for value in wanted],
        "volume_mm3": round(shape.Volume, 6),
        "volume_checked": expected is not None,
        "holes": sum(len(hole.positions) for hole in form.holes),
    }


def _check_holes(shape: Any, form: PartForm, drilled: dict[str, float]) -> None:
    """Find every hole of the form in the solid, at its place and with its size."""
    vector = FreeCAD.Vector
    axes = {"top": 2, "base": 2, "front": 1, "right": 0, "wall": 0, "left": 0}
    found = [item for item in _Solid(shape).cylinders() if item.hole]
    for hole in form.holes:
        axis = axes[hole.face]
        direction = vector(*(1 if index == axis else 0 for index in range(3)))
        for position in hole.positions:
            place = list(position)
            place.insert(axis, 0.0)
            wanted = [(drilled.get(hole.name, hole.diameter), hole.depth)]
            if hole.counterbore is not None:
                wanted.append((hole.counterbore[0], hole.counterbore[1]))
            for diameter, _depth in wanted:
                if not any(
                    abs(item.diameter - diameter) < TOLERANCE
                    and abs(item.axis.dot(direction)) > 1 - 1e-9
                    and (vector(*place) - item.center).cross(direction).Length < TOLERANCE
                    for item in found
                ):
                    raise ValueError(f"The part has no {diameter:g} mm hole at {position} for {hole.name}")


# The file ----------------------------------------------------------------------------------------


def _show_only(path: Path, names: list[str], shown: set[str]) -> None:
    """Without display settings, FreeCAD opens the file with everything hidden."""
    providers = "".join(
        f'<ViewProvider name="{name}" expanded="0"><Properties Count="1" TransientCount="0">'
        '<Property name="Visibility" type="App::PropertyBool" status="1">'
        f'<Bool value="{str(name in shown).lower()}"/></Property></Properties></ViewProvider>'
        for name in names
    )
    content = (
        '<?xml version="1.0" encoding="utf-8"?>\n<Document SchemaVersion="1">'
        f'<ViewProviderData Count="{len(names)}">{providers}</ViewProviderData></Document>'
    )
    with zipfile.ZipFile(path, "a", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(GUI_DOCUMENT, content)


def create_part(source: Path, output: Path) -> dict[str, Any]:
    """Build the form in ``source`` (JSON) as a FreeCAD file. Return what was measured."""
    if source.stat().st_size > MAX_FORM_BYTES:
        raise FormError(["The form is too large"])
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FormError(["The form is not valid JSON"]) from None
    form = read_form(value)
    document = FreeCAD.newDocument("Part")
    try:
        builder = _Builder(document, form)
        body = builder.build()
        measured = _check_result(document, body, form, builder.drilled)
        document.saveAs(str(output))
        names = [item.Name for item in document.Objects]
        shown = {body.Name, body.Tip.Name}
        close_document_safely(document, FreeCAD)
        document = None
        _show_only(output, names, shown)
        # The saved file is what the designer gets, so measure that one too.
        document = FreeCAD.openDocument(str(output))
        reopened = _check_result(document, document.getObject("Body"), form, builder.drilled)
        if reopened != measured:
            raise ValueError("The saved part differs from the one that was made")
        return {**measured, "body": "Body"}
    finally:
        if document is not None:
            close_document_safely(document, FreeCAD)
