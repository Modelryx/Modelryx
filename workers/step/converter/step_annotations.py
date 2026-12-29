"""Dimensions, tolerances, datums and notes on the model (PMI) of a STEP AP242 file.

They are read from the text of the file. The STEP library loses the sign of a lower limit, the words
of notes and the dimensions of assemblies; see docs/architecture/model-pmi.md.
"""

import json
import logging
import math
import mmap
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from step_text import Ref, StepText

logger = logging.getLogger(__name__)

MAX_ANNOTATIONS = 5000
MAX_VIEWS = 200
MAX_TEXT = 4000
MAX_NAME = 255
# Larger files take too long as text. Files with annotations are single parts, or small assemblies.
MAX_BYTES = 400 * 1024 * 1024
_MARKERS = (
    b"DRAUGHTING_CALLOUT",
    b"TESSELLATED_ANNOTATION_OCCURRENCE",
    b"ANNOTATION_CURVE_OCCURRENCE",
    b"DIMENSIONAL_CHARACTERISTIC_REPRESENTATION",
    b"DATUM_SYSTEM",
    b"_TOLERANCE",
)

DIMENSIONS = (
    "DIMENSIONAL_SIZE",
    "DIMENSIONAL_SIZE_WITH_PATH",
    "DIMENSIONAL_SIZE_WITH_DATUM_FEATURE",
    "ANGULAR_SIZE",
    "DIMENSIONAL_LOCATION",
    "DIMENSIONAL_LOCATION_WITH_PATH",
    "DIRECTED_DIMENSIONAL_LOCATION",
    "ANGULAR_LOCATION",
)
TOLERANCES = tuple(
    f"{name}_TOLERANCE"
    for name in (
        "ANGULARITY",
        "CIRCULAR_RUNOUT",
        "COAXIALITY",
        "CONCENTRICITY",
        "CYLINDRICITY",
        "FLATNESS",
        "LINE_PROFILE",
        "PARALLELISM",
        "PERPENDICULARITY",
        "POSITION",
        "ROUNDNESS",
        "STRAIGHTNESS",
        "SURFACE_PROFILE",
        "SYMMETRY",
        "TOTAL_RUNOUT",
    )
)
TARGETS = ("DATUM_TARGET", "PLACED_DATUM_TARGET_FEATURE")
OCCURRENCES = (
    "TESSELLATED_ANNOTATION_OCCURRENCE",
    "ANNOTATION_CURVE_OCCURRENCE",
    "ANNOTATION_FILL_AREA_OCCURRENCE",
)
CAMERAS = ("CAMERA_MODEL_D3", "CAMERA_MODEL_D3_MULTI_CLIPPING", "CAMERA_MODEL_D3_WITH_HLHSR")
# Inventor writes this one as soon as another view is published. It has all annotations.
DEFAULT_VIEW = "[Primary]"
_LENGTHS = {
    "MILLI": ("mm", 1.0), "CENTI": ("cm", 10.0), "MICRO": ("µm", 0.001), None: ("m", 1000.0)
}
_CONVERTED = {"INCH": ("in", 25.4), "FOOT": ("ft", 304.8), "MILLIMETRE": ("mm", 1.0)}
_NUMBERS = re.compile(r"[-+]?\d+(?:\.\d*)?(?:[Ee][-+]?\d+)?")
_ROWS = re.compile(r"\(([\d,\s]+)\)")


@dataclass
class Picture:
    """What the CAD system draws for one or more annotations, in millimeters."""

    id: str
    lines: list[np.ndarray] = field(default_factory=list)
    vertices: list[np.ndarray] = field(default_factory=list)
    triangles: list[np.ndarray] = field(default_factory=list)
    # The direction in which it is read, and the one towards the reader.
    right: list[float] | None = None
    normal: list[float] | None = None

    def bounds(self) -> tuple[np.ndarray, np.ndarray] | None:
        points = [*self.lines, *self.vertices]
        if not points:
            return None
        together = np.concatenate(points)
        return together.min(axis=0), together.max(axis=0)


@dataclass
class Annotations:
    # As in the list `pmi` of PartMetadata.
    entries: list[dict] = field(default_factory=list)
    pictures: dict[str, Picture] = field(default_factory=dict)
    # The views that the CAD system saved for them, as in the list `pmi_views` of PartMetadata.
    views: list[dict] = field(default_factory=list)
    # Of the views, the parts that each hides: from the top down, the names that the file has for
    # the occurrence. Their IDs are only known to the preview, which adds them to the views.
    hidden_parts: dict[str, list[list[list[str]]]] = field(default_factory=dict)
    # Of the entries, the numbers of the faces in the file that they apply to.
    faces: dict[str, list[int]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def keep_near(self, low: np.ndarray, high: np.ndarray) -> None:
        """Leaves out pictures that are not at the model, which lies between these corners.

        Notes of Inventor belong to a corner of its window. In the file they lie about three times
        the size of the model away from it, all other annotations closer than 0.7 times.
        """
        size = float(np.linalg.norm(high - low)) or 1.0
        lost = 0
        for picture in list(self.pictures.values()):
            first, last = picture.bounds()
            gap = float(np.linalg.norm(np.maximum(0, np.maximum(low - last, first - high))))
            entries = [entry for entry in self.entries if entry.get("picture") == picture.id]
            is_note = all(entry["type"] == "NOTE" for entry in entries)
            if gap < size * (1.5 if is_note else 5) and np.linalg.norm(last - first) < 20 * size:
                continue
            del self.pictures[picture.id]
            for entry in entries:
                del entry["picture"]
            lost += not is_note
        if lost:
            self.warnings.append(f"PMI: {lost} × picture is not at the model.")


def has_annotations(path: str | Path) -> bool:
    """A quick look, so that other files lose no time."""
    path = Path(path)
    if not 0 < path.stat().st_size:
        return False
    with (
        path.open("rb") as stream,
        mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data,
    ):
        return any(data.find(marker) >= 0 for marker in _MARKERS)


def read_annotations(path: str | Path) -> Annotations:
    path = Path(path)
    if not has_annotations(path):
        return Annotations()
    if path.stat().st_size > MAX_BYTES:
        return Annotations(warnings=["The STEP file is too large to read its annotations."])
    return _Reader(StepText.read(path)).read()


def _unit_vector(values) -> np.ndarray | None:
    vector = np.array(values, dtype=float)
    length = np.linalg.norm(vector)
    return vector / length if length > 1e-9 else None


def _moved(points: np.ndarray, place: np.ndarray) -> np.ndarray:
    return points @ place[:3, :3].T + place[:3, 3]


def _clean(value: float) -> float:
    """Without the noise of a conversion: 0.78740157480315 stays, 19.9999999999962 is 20."""
    return float(f"{value:.10g}")


def _readable(text: str) -> str:
    """Some CAD systems write line breaks as /n or \\n."""
    text = text.replace("\r\n", "\n").replace("\\n", "\n")
    text = re.sub(r"[ \t]*/n(?=\s|$)", "\n", text)
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    return re.sub(r"\n{3,}", "\n\n", text)[:MAX_TEXT]


@dataclass
class _View:
    """A view of the CAD system, with its axes in the model: to the right, up, and to the reader."""

    number: int
    name: str
    right: np.ndarray
    up: np.ndarray
    reader: np.ndarray
    callouts: set[int]
    # Of the planes that cut the model.
    cuts: list[np.ndarray]
    # The parts of an assembly that it hides, see `Annotations.hidden_parts`.
    hidden: list[list[list[str]]]


def _axis(vector: np.ndarray) -> str:
    """The closest axis, such as "-y"."""
    index = int(np.argmax(np.abs(vector)))
    return ("-" if vector[index] < 0 else "") + "xyz"[index]


class _Reader:
    def __init__(self, step: StepText):
        self.step = step
        self.result = Annotations()
        self.problems: dict[str, int] = defaultdict(int)
        self.identifiers: set[str] = set()
        # Of the units that the annotations use, the size in millimeters.
        self.sizes: dict[str, float] = {}
        self.usages: dict[int, list] | None = None
        # The callout whose picture an entry has, if any.
        self.callout_of: dict[str, int | None] = {}

    # Helpers

    def attributes(self, number, *types: str) -> list:
        entity = self.step.entity(number)
        return next((entity[name] for name in types if name in entity), [])

    def each(self, *types: str):
        """The entities of these types that can be read, once each."""
        for number in dict.fromkeys(self.step.ids(*types)):
            try:
                yield number, self.step.entity(number)
            except ValueError:
                self.problems["unreadable"] += 1

    def attempt(self, what: str, function, *arguments):
        """One bad annotation must not cost the others."""
        try:
            return function(*arguments)
        except (ArithmeticError, LookupError, RecursionError, TypeError, ValueError) as error:
            logger.info("PMI %s skipped: %s", what, error)
            self.problems[what] += 1
            return None

    def collect(self, function, *types: str) -> None:
        """Calls the function with each entity of these types."""
        for number, entity in self.each(*types):
            self.attempt("link", function, number, entity)

    # Units

    def unit(self, number) -> tuple[str, float] | None:
        """The name of a unit, and its size in millimeters or degrees."""
        entity = self.step.entity(number)
        converted = entity.get("CONVERSION_BASED_UNIT")
        if "LENGTH_UNIT" in entity:
            if converted:
                known = _CONVERTED.get(str(converted[0]).upper().replace("METER", "METRE"))
                if known:
                    return known
                factor, base = self.with_unit(converted[1])
                return (str(converted[0]).lower()[:20], factor * base[1]) if base else None
            prefix = entity.get("SI_UNIT", [None])[0]
            return _LENGTHS.get(str(prefix) if prefix else None)
        if "PLANE_ANGLE_UNIT" in entity:
            if converted:
                factor, base = self.with_unit(converted[1])
                return ("deg", factor * base[1]) if base else ("deg", 1.0)
            return "deg", math.degrees(1.0)
        return None

    def with_unit(self, number) -> tuple[float | None, tuple[str, float] | None]:
        """The number and the unit of a measure."""
        entity = self.step.entity(number)
        for name, values in entity.items():
            if name.endswith("MEASURE_WITH_UNIT") and values:
                measure, unit = values[0], values[1]
                break
        else:
            values = entity.get("MEASURE_REPRESENTATION_ITEM")
            if not values:
                return None, None
            measure, unit = values[1], values[2]
        value = measure[1][0] if isinstance(measure, tuple) else measure
        return float(value), self.unit(unit)

    def value(self, number) -> dict:
        """`value`, `unit` and, if the file says it, the number of decimals."""
        value, unit = self.with_unit(number)
        if value is None or unit is None or not math.isfinite(value):
            raise ValueError("a measure has no value")
        self.sizes[unit[0]] = unit[1]
        result = {"value": _clean(value), "unit": unit[0]}
        if unit[0] == "deg":
            result["value"] = _clean(value * unit[1])
        for qualifier in self.attributes(number, "QUALIFIED_REPRESENTATION_ITEM")[:1]:
            for item in qualifier or []:
                form = self.attributes(item, "VALUE_FORMAT_TYPE_QUALIFIER")
                match = re.search(r"\.(\d+)\s*$", str(form[0])) if form else None
                if match:
                    result["decimals"] = min(int(match[1]), 10)
        return result

    def length_scale(self, context) -> float:
        for number in (self.attributes(context, "GLOBAL_UNIT_ASSIGNED_CONTEXT") or [[]])[0]:
            unit = self.unit(number)
            if unit and unit[0] != "deg":
                return unit[1]
        return 1.0

    def angle_scale(self, context) -> float:
        for number in (self.attributes(context, "GLOBAL_UNIT_ASSIGNED_CONTEXT") or [[]])[0]:
            unit = self.unit(number)
            if unit and unit[0] == "deg":
                return math.radians(unit[1])
        return 1.0

    # What the annotations apply to

    def prepare(self) -> None:
        # An assembly contains the annotations of its parts too, but only its own count.
        children: set[int] = set()
        self.collect(
            lambda _, entity: children.add(entity["NEXT_ASSEMBLY_USAGE_OCCURRENCE"][4]),
            "NEXT_ASSEMBLY_USAGE_OCCURRENCE",
        )
        products = self.step.ids(
            "PRODUCT_DEFINITION", "PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS"
        )
        self.roots = {number for number in products if number not in children}
        self.is_assembly = bool(children)
        self.usage: dict[int, list[int]] = defaultdict(list)
        self.members: dict[int, list[int]] = defaultdict(list)
        self.datum_of: dict[int, int] = {}

        def usage(_, entity):
            _, _, aspect, _, items, *_ = next(iter(entity.values()))
            self.usage[aspect] += self.references(items)

        def relationship(_, entity):
            relating, related = next(iter(entity.values()))[2:4]
            datums = [n for n in (relating, related) if "DATUM" in self.step.entity(n)]
            if datums:
                self.datum_of[related if datums[0] == relating else relating] = datums[0]
                return
            self.members[relating].append(related)
            if "FEATURE_FOR_DATUM_TARGET_RELATIONSHIP" in entity:
                self.members[related].append(relating)

        self.collect(
            usage, "GEOMETRIC_ITEM_SPECIFIC_USAGE", "ITEM_IDENTIFIED_REPRESENTATION_USAGE"
        )
        self.collect(
            relationship,
            "SHAPE_ASPECT_RELATIONSHIP",
            "SHAPE_ASPECT_DERIVING_RELATIONSHIP",
            "FEATURE_FOR_DATUM_TARGET_RELATIONSHIP",
        )

    @staticmethod
    def references(value) -> list[int]:
        if isinstance(value, Ref):
            return [value]
        if isinstance(value, tuple):
            value = value[1]
        if isinstance(value, list):
            return [number for item in value for number in _Reader.references(item)]
        return []

    def faces_of(self, aspect, depth: int = 0) -> list[int]:
        """The faces of a feature, which can consist of others."""
        if depth > 5:
            return []
        entity = self.step.entity(aspect)
        result = [n for n in self.usage.get(aspect, ()) if "ADVANCED_FACE" in self.step.entity(n)]
        for name in DIMENSIONS:
            if name in entity:
                for part in self.applies_to(aspect):
                    result += self.faces_of(part, depth + 1)
        for member in self.members.get(aspect, ()):
            result += self.faces_of(member, depth + 1)
        return list(dict.fromkeys(result))

    def applies_to(self, dimension) -> list[int]:
        """The features that a dimension measures, one or two."""
        entity = self.step.entity(dimension)
        name = next(name for name in DIMENSIONS if name in entity)
        if "LOCATION" in name:
            return self.references(entity[name][2:4])
        if name == "DIMENSIONAL_SIZE_WITH_DATUM_FEATURE":
            return self.references(entity[name][4:5])
        return self.references(entity[name][:1])

    def product_of(self, number, depth: int = 0) -> int | None:
        """The product definition that a feature, dimension, property or shape belongs to."""
        entity = self.step.entity(number)
        if not entity or depth > 6:
            return None
        if any(name.startswith("PRODUCT_DEFINITION") and name != "PRODUCT_DEFINITION_SHAPE"
               for name in entity):
            return number
        if any(name in entity for name in DIMENSIONS):
            following = self.applies_to(number)
        elif "GEOMETRIC_TOLERANCE" in entity or any(name in entity for name in TOLERANCES):
            following = [self.tolerance_attributes(number)[3]]
        elif values := self.attributes(number, "PROPERTY_DEFINITION", "PRODUCT_DEFINITION_SHAPE"):
            following = self.references(values[2:3])
        else:
            # Everything else that can be meant is a feature of the shape.
            values = entity.get("SHAPE_ASPECT") or next(iter(entity.values()))
            following = self.references(values[2:3])
        for target in following:
            product = self.product_of(target, depth + 1)
            if product is not None:
                return product
        return None

    def prepare_callouts(self) -> None:
        """Which drawing model, and so which product, a callout belongs to."""
        self.model_of: dict[int, int] = {}
        self.meanings: dict[int, list[int]] = defaultdict(list)
        contexts: dict[int, int] = {}

        def model(number, entity):
            values = entity.get("REPRESENTATION") or entity["DRAUGHTING_MODEL"]
            for item in self.references(values[1]):
                plane = self.attributes(item, "ANNOTATION_PLANE")
                for callout in self.references(plane[3]) if len(plane) > 3 else [item]:
                    self.model_of.setdefault(callout, number)

        self.linked: set[tuple[int, int]] = set()

        def association(_, entity):
            name, _, meaning, drawing, items, *_ = next(iter(entity.values()))
            for callout in self.references(items):
                if name:
                    self.linked.update((number, callout) for number in self.references(meaning))
                self.model_of.setdefault(callout, drawing)
                self.meanings[callout] += self.references(meaning)

        def shape(_, entity):
            definition, representation = entity["SHAPE_DEFINITION_REPRESENTATION"][:2]
            product, context = self.product_of(definition), self.context_of(representation)
            if product is not None and context is not None:
                contexts.setdefault(context, product)

        self.collect(model, "DRAUGHTING_MODEL")
        self.collect(
            association,
            "DRAUGHTING_MODEL_ITEM_ASSOCIATION",
            "DRAUGHTING_MODEL_ITEM_ASSOCIATION_WITH_PLACEHOLDER",
        )
        self.collect(shape, "SHAPE_DEFINITION_REPRESENTATION")
        self.product_of_model = {
            number: contexts.get(self.attempt("link", self.context_of, number))
            for number in set(self.model_of.values())
        }

    def context_of(self, representation) -> int | None:
        entity = self.step.entity(representation)
        values = entity.get("REPRESENTATION") or next(iter(entity.values()), [])
        return values[2] if len(values) > 2 else None

    def is_own(self, meanings: list[int], callout: int | None = None) -> bool:
        if not self.is_assembly:
            return True
        for meaning in meanings:
            product = self.product_of(meaning)
            if product is not None:
                return product in self.roots
        return self.product_of_model.get(self.model_of.get(callout)) in self.roots

    # Pictures

    def points(self, number) -> np.ndarray:
        """Of a coordinates list. These are long, so their text is read directly."""
        raw = self.step.raw(number)
        start = raw.find("((")
        if start < 0:
            return np.zeros((0, 3))
        values = np.array(_NUMBERS.findall(raw, start), dtype=float)
        return values.reshape(-1, 3)

    def rows(self, value) -> list[np.ndarray]:
        return [np.array(row, dtype=int) - 1 for row in value or [] if row]

    def draw(self, picture: Picture, number, place: np.ndarray, angle: float, depth=0) -> None:
        """Adds what an item draws. The matrix `place` brings it to its place in the model."""
        if depth > 8:
            raise ValueError("the picture is nested too deeply")
        entity = self.step.entity(number)
        if values := entity.get("REPOSITIONED_TESSELLATED_ITEM"):
            place = place @ self.placement(values[0])
        for name, values in entity.items():
            if name in ("TESSELLATED_CURVE_SET", "COMPLEX_TRIANGULATED_SURFACE_SET",
                        "TRIANGULATED_SURFACE_SET"):
                points = _moved(self.points(values[1]), place)
                if name == "TESSELLATED_CURVE_SET":
                    picture.lines += [points[row] for row in self.rows(values[2]) if len(row) > 1]
                    continue
                triangles = self.surface(name, values)
                if len(triangles):
                    if triangles.min() < 0 or triangles.max() >= len(points):
                        raise ValueError("a triangle has no corner")
                    offset = sum(len(part) for part in picture.vertices)
                    picture.triangles.append(triangles + offset)
                    picture.vertices.append(points)
            elif name in ("TESSELLATED_GEOMETRIC_SET", "GEOMETRIC_CURVE_SET", "GEOMETRIC_SET",
                          "ANNOTATION_FILL_AREA"):
                for item in self.references(values[-1]):
                    self.draw(picture, item, place, angle, depth + 1)
            elif name in ("POLYLINE", "CIRCLE", "TRIMMED_CURVE", "COMPOSITE_CURVE"):
                points = self.curve(number, angle)
                if len(points) > 1:
                    picture.lines.append(_moved(points, place))

    def surface(self, name: str, values: list) -> np.ndarray:
        """The triangles of a surface, as places in its coordinates list."""
        if name == "TRIANGULATED_SURFACE_SET":
            triangles = np.array(values[5] or [], dtype=int).reshape(-1, 3) - 1
        else:
            found = []
            for strip in self.rows(values[5]):
                for i in range(len(strip) - 2):
                    a, b, c = strip[i : i + 3]
                    found.append((a, b, c) if i % 2 == 0 else (b, a, c))
            for fan in self.rows(values[6]):
                found += [(fan[0], fan[i], fan[i + 1]) for i in range(1, len(fan) - 1)]
            triangles = np.array(found, dtype=int).reshape(-1, 3)
        if values[4]:
            places = np.array(values[4], dtype=int) - 1
            triangles = places[triangles]
        # Strips repeat a corner to go on elsewhere.
        a, b, c = triangles.T
        return triangles[(a != b) & (b != c) & (a != c)]

    def vector(self, number) -> np.ndarray:
        values = self.attributes(number, "CARTESIAN_POINT", "DIRECTION")
        if len(values[1]) != 3:
            raise ValueError("a point has no three coordinates")
        return np.array(values[1], dtype=float)

    def placement(self, number) -> np.ndarray:
        _, origin, axis, reference = self.attributes(number, "AXIS2_PLACEMENT_3D")
        z = _unit_vector(self.vector(axis) if axis is not None else (0, 0, 1))
        x = self.vector(reference) if reference is not None else np.array([1.0, 0.0, 0.0])
        x = _unit_vector(x - z * (x @ z))
        if x is None:
            x = _unit_vector(np.cross((0, 1, 0) if abs(z[1]) < 0.9 else (0, 0, 1), z))
        matrix = np.eye(4)
        matrix[:3, :3] = np.column_stack((x, np.cross(z, x), z))
        matrix[:3, 3] = self.vector(origin)
        return matrix

    def curve(self, number, angle: float, trim: tuple | None = None) -> np.ndarray:
        """The points of a curve. Only the simple ones occur in annotations."""
        entity = self.step.entity(number)
        if values := entity.get("POLYLINE"):
            return np.array([self.vector(point) for point in values[1]])
        if values := entity.get("CIRCLE"):
            start, end = trim or (0.0, 2 * math.pi)
            steps = max(2, math.ceil(abs(end - start) / math.radians(10)) + 1)
            turns = np.linspace(start, end, steps)
            matrix = self.placement(values[1])
            flat = np.column_stack((np.cos(turns), np.sin(turns), np.zeros(steps))) * values[2]
            return flat @ matrix[:3, :3].T + matrix[:3, 3]
        if values := entity.get("TRIMMED_CURVE"):
            _, basis, first, second, forward, _ = values
            ends = [next((v[1][0] for v in side if isinstance(v, tuple)), None)
                    for side in (first, second)]
            points = [next((self.vector(v) for v in side if isinstance(v, Ref)), None)
                      for side in (first, second)]
            if "CIRCLE" in self.step.entity(basis):
                if None in ends:
                    matrix = self.placement(self.step.entity(basis)["CIRCLE"][1])
                    local = [(point - matrix[:3, 3]) @ matrix[:3, :3] for point in points]
                    ends = [math.atan2(point[1], point[0]) for point in local]
                else:
                    ends = [end * angle for end in ends]
                full = 2 * math.pi
                if forward != "F":
                    ends[1] = ends[0] + ((ends[1] - ends[0]) % full or full)
                else:
                    ends[1] = ends[0] - ((ends[0] - ends[1]) % full or full)
                return self.curve(basis, angle, (ends[0], ends[1]))
            if any(point is None for point in points):
                raise ValueError("a line has no ends")
            return np.array(points)
        if values := entity.get("COMPOSITE_CURVE"):
            parts = []
            for segment in values[1]:
                _, same, parent = self.attributes(segment, "COMPOSITE_CURVE_SEGMENT")
                points = self.curve(parent, angle)
                parts.append(points if same != "F" else points[::-1])
            return np.concatenate(parts) if parts else np.zeros((0, 3))
        raise ValueError(f"unknown curve {', '.join(entity)}")

    def occurrences(self, number, depth: int = 0) -> list[int]:
        """The drawn parts of a callout."""
        entity = self.step.entity(number)
        if any(name in entity for name in OCCURRENCES):
            return [number]
        if depth > 4 or "DRAUGHTING_CALLOUT" not in entity:
            return []
        contents = self.references(entity["DRAUGHTING_CALLOUT"][-1])
        return [n for item in contents for n in self.occurrences(item, depth + 1)]

    def picture_of(self, number) -> Picture | None:
        """The picture of a callout, or of an occurrence without one."""
        parts = self.occurrences(number)
        if not parts:
            return None
        context = self.context_of(self.model_of.get(number) or self.model_of.get(parts[0]))
        scale = self.length_scale(context)
        place = np.diag([scale, scale, scale, 1.0])
        picture = Picture(id=f"picture-{number}")
        for part in parts:
            entity = self.step.entity(part)
            values = entity.get("STYLED_ITEM") or self.attributes(part, *OCCURRENCES)
            self.draw(picture, values[2], place, self.angle_scale(context))
        if not picture.lines and not picture.vertices:
            return None
        bounds = picture.bounds()
        if not np.all(np.isfinite(bounds)):
            raise ValueError("the picture has no place")
        plane = self.plane_of.get(number) or next(
            (self.plane_of[part] for part in parts if part in self.plane_of), None
        )
        matrix = self.attempt("plane", self.plane, plane) if plane else None
        if matrix is not None:
            picture.right = matrix[:3, 0].round(6).tolist()
            picture.normal = matrix[:3, 2].round(6).tolist()
        return picture

    def plane(self, number) -> np.ndarray | None:
        entity = self.step.entity(number)
        if values := entity.get("PLANE"):
            return self.placement(values[1])
        if values := entity.get("PLANAR_BOX"):
            return self.placement(values[-1])
        return self.placement(number) if "AXIS2_PLACEMENT_3D" in entity else None

    # Values

    def dimension(self, number) -> dict | None:
        entity = self.step.entity(number)
        name = next(n for n in DIMENSIONS if n in entity)
        values = entity[name]
        place = 0 if "LOCATION" in name else 5 if name.endswith("DATUM_FEATURE") else 1
        words = str(values[place] or "")
        subtype = "angle" if "ANGULAR" in name else re.sub(r"\W+", "_", words.lower()).strip("_")
        result = {"type": "DIMENSION", "subtype": (subtype or "length")[:MAX_NAME]}
        remarks = []
        for item in self.dimension_items.get(number, ()):
            if "MEASURE_REPRESENTATION_ITEM" not in self.step.entity(item):
                remarks += self.remarks(item)
                continue
            measure = self.value(item)
            label = str(self.attributes(item, "REPRESENTATION_ITEM", "MEASURE_REPRESENTATION_ITEM")
                        [0] or "").lower()
            if "upper" in label or "lower" in label:
                result["maximum" if "upper" in label else "minimum"] = measure.pop("value")
                measure.pop("decimals", None)
            result.update(measure)
        if tolerance := self.limits.get(number):
            result.update(self.deviation(tolerance, result.get("unit")))
        if "theoretical" in remarks:
            result["basic"] = True
        if {"auxiliary", "reference"} & set(remarks):
            result["reference"] = True
        others = [remark.replace(" ", "_")[:MAX_NAME] for remark in dict.fromkeys(remarks)
                  if remark not in ("theoretical", "auxiliary", "reference")]
        if others:
            result["modifiers"] = others
        return result if {"value", "maximum", "minimum"} & result.keys() else None

    def remarks(self, number, depth: int = 0) -> list[str]:
        """What is said about a dimension in words, such as "theoretical" or "controlled radius"."""
        entity = self.step.entity(number)
        if text := entity.get("DESCRIPTIVE_REPRESENTATION_ITEM"):
            return [str(text[1]).lower()] if text[1] else []
        compound = entity.get("COMPOUND_REPRESENTATION_ITEM")
        if compound is None or depth > 3:
            return []
        items = self.references(compound[1:2])
        return [remark for item in items for remark in self.remarks(item, depth + 1)]

    def deviation(self, number, unit: str | None) -> dict:
        """The limits with their signs: +0.05/+0.02 is not +0.05/-0.02."""
        entity = self.step.entity(number)
        if fit := entity.get("LIMITS_AND_FITS"):
            # Some CAD systems write H and 7, others H7, with the grade in one place or another.
            form, _, *grades = [str(value or "").strip() for value in fit]
            grade = "" if form[-1:].isdigit() else next((g for g in grades if g.isdigit()), "")
            return {"fit": f"{form}{grade}"[:20]}
        lower, upper = (self.value(value) for value in entity["TOLERANCE_VALUE"][:2])
        if unit and {lower["unit"], upper["unit"]} != {unit}:
            raise ValueError("a tolerance has another unit than its dimension")
        return {"lower": lower["value"], "upper": upper["value"]}

    def tolerance_attributes(self, number) -> list:
        """Name, description, size, and what it applies to."""
        entity = self.step.entity(number)
        return entity.get("GEOMETRIC_TOLERANCE") or self.attributes(number, *TOLERANCES)

    def tolerance(self, number) -> dict:
        entity = self.step.entity(number)
        kind = next((name for name in TOLERANCES if name in entity), "GEOMETRIC_TOLERANCE")
        values = self.tolerance_attributes(number)
        result = {
            "type": "GDT",
            "subtype": kind.removesuffix("_TOLERANCE").lower(),
            **self.value(values[2]),
        }
        if zone := self.zones.get(number):
            result["zone"] = zone
        modifiers = [
            str(value).lower()
            for name in ("GEOMETRIC_TOLERANCE_WITH_MODIFIERS", "MODIFIED_GEOMETRIC_TOLERANCE")
            for value in _flat(entity.get(name, []))
            if isinstance(value, str)
        ]
        if number in self.projected:
            modifiers.append("projected")
            result["projected"] = self.projected[number]
        if modifiers:
            result["modifiers"] = modifiers
        if unequal := entity.get("UNEQUALLY_DISPOSED_GEOMETRIC_TOLERANCE"):
            result["unequal"] = self.value(unequal[0])["value"]
        if per := entity.get("GEOMETRIC_TOLERANCE_WITH_DEFINED_UNIT"):
            result["per"] = self.value(per[0])["value"]
        systems = entity.get("GEOMETRIC_TOLERANCE_WITH_DATUM_REFERENCE", [None])[0]
        if systems is None and len(values) > 4:
            systems = values[4]
        if datums := [datum for system in systems or [] for datum in self.datums(system)]:
            result["datums"] = datums
        return result

    def datums(self, system) -> list[dict]:
        entity = self.step.entity(system)
        if reference := entity.get("DATUM_REFERENCE"):  # Before AP242.
            return [{"label": self.datum_name(reference[1])}]
        if not (values := entity.get("DATUM_SYSTEM")):
            return []
        return [self.compartment(number) for number in self.references(values[4])]

    def compartment(self, number) -> dict:
        values = self.attributes(number, "DATUM_REFERENCE_COMPARTMENT", "DATUM_REFERENCE_ELEMENT")
        base = values[4]
        if isinstance(base, Ref):
            result = {"label": self.datum_name(base)}
        else:
            # Several features that make one datum together, such as A-B.
            parts = [self.compartment(part) for part in self.references(base)]
            result = {"label": "-".join(part["label"] for part in parts)}
            together = [name for part in parts for name in part.get("modifiers", ())]
            if together:
                result["modifiers"] = list(dict.fromkeys(together))
        modifiers = [str(value).lower() for value in _flat(values[5]) if isinstance(value, str)]
        if modifiers:
            result["modifiers"] = modifiers
        return result

    def datum_name(self, number) -> str:
        name = str(self.attributes(number, "DATUM")[4])
        if not name:
            raise ValueError("a datum has no name")
        return name[:MAX_NAME]

    def datum_feature(self, number) -> dict | None:
        """The place where a datum is taken from."""
        entity = self.step.entity(number)
        target = next((entity[name] for name in TARGETS if name in entity), None)
        datum = self.datum_of.get(number)
        name = self.datum_name(datum) if datum else None
        if target:
            identifier = str(target[4] or "")
            label = identifier if name is None or identifier.startswith(name) else name + identifier
            return {"type": "DATUM", "subtype": "target", "text": label[:MAX_NAME]}
        return {"type": "DATUM", "subtype": "feature", "text": name} if name else None

    def words_of(self, number) -> str | None:
        """The text of a note."""
        lines = self.texts.get(number)
        return _readable("\n".join(lines)) or None if lines else None

    def prepare_values(self) -> None:
        self.dimension_items: dict[int, list[int]] = defaultdict(list)
        self.limits: dict[int, int] = {}
        self.zones: dict[int, str] = {}
        self.projected: dict[int, float] = {}
        self.texts: dict[int, list[str]] = {}
        self.hidden: set[int] = set()
        self.plane_of: dict[int, int] = {}
        zone_tolerances: dict[int, list[int]] = {}

        def characteristic(_, entity):
            dimension, representation = entity["DIMENSIONAL_CHARACTERISTIC_REPRESENTATION"][:2]
            values = self.attributes(
                representation, "SHAPE_DIMENSION_REPRESENTATION", "REPRESENTATION"
            )
            self.dimension_items[dimension] += self.references(values[1:2])

        def limits(_, entity):
            tolerance, dimension = entity["PLUS_MINUS_TOLERANCE"][:2]
            self.limits[dimension] = tolerance

        def zone(number, entity):
            values = entity["TOLERANCE_ZONE"]
            zone_tolerances[number] = self.references(values[4])
            form = str((self.attributes(values[5], "TOLERANCE_ZONE_FORM") or [""])[0]).lower()
            name = "spherical" if "spher" in form else "diameter"
            if "spher" in form or "cylind" in form or "circular" in form:
                self.zones.update(dict.fromkeys(zone_tolerances[number], name))

        def projection(_, entity):
            values = entity["PROJECTED_ZONE_DEFINITION"]
            length = self.value(values[3])["value"]
            self.projected.update(dict.fromkeys(zone_tolerances.get(values[0], ()), length))

        def words(_, entity):
            definition, representation = entity["PROPERTY_DEFINITION_REPRESENTATION"][:2]
            values = self.attributes(representation, "REPRESENTATION")
            items = [self.attributes(item, "DESCRIPTIVE_REPRESENTATION_ITEM")
                     for item in self.references(values[1:2])]
            # The Unicode string repeats the others for programs, as TXT, a line break and the text.
            texts = [str(item[1]) for item in items
                     if len(item) > 1 and item[1] and item[0] != "equivalent unicode string"]
            if texts:
                self.texts[definition] = texts

        def plane(_, entity):
            values = entity["ANNOTATION_PLANE"]
            for element in self.references(values[3:4]):
                self.plane_of.setdefault(element, values[2])

        self.collect(characteristic, "DIMENSIONAL_CHARACTERISTIC_REPRESENTATION")
        self.collect(limits, "PLUS_MINUS_TOLERANCE")
        self.collect(zone, "TOLERANCE_ZONE")
        self.collect(projection, "PROJECTED_ZONE_DEFINITION")
        self.collect(words, "PROPERTY_DEFINITION_REPRESENTATION")
        self.collect(
            lambda _, entity: self.hidden.update(self.references(entity["INVISIBILITY"])),
            "INVISIBILITY",
        )
        self.collect(plane, "ANNOTATION_PLANE")

    # Everything together

    def read(self) -> Annotations:
        self.prepare()
        self.prepare_callouts()
        self.prepare_values()
        callouts = [number for number, _ in self.each("DRAUGHTING_CALLOUT")]
        contained = {part for number in callouts for part in self.occurrences(number)}
        callouts += [
            number for number, _ in self.each(*OCCURRENCES) if number not in contained
        ]
        # An annotation can have a second callout that only reserves a place.
        with_picture: dict[int, int] = {}
        drawn: dict[int, Picture] = {}
        for number in callouts:
            if not self.attempt("owner", self.is_own, self.meanings.get(number, []), number):
                continue
            picture = self.attempt("picture", self.picture_of, number)
            if picture is None:
                continue
            drawn[number] = picture
            for meaning in self.meanings.get(number, []):
                known = with_picture.get(meaning)
                if known is None or self.fits(meaning, number) > self.fits(meaning, known):
                    with_picture[meaning] = number
        self.views = self.read_views()
        self.check_planes(drawn)

        # The rows of one frame are tolerances of their own, but only the first has the picture.
        def rows(_, entity):
            first, second = entity["GEOMETRIC_TOLERANCE_RELATIONSHIP"][2:4]
            for one, other in ((first, second), (second, first)):
                if one in with_picture:
                    with_picture.setdefault(other, with_picture[one])

        self.collect(rows, "GEOMETRIC_TOLERANCE_RELATIONSHIP")

        used: set[int] = set()
        readers = (
            (DIMENSIONS, self.dimension, self.applies_to),
            ((*TOLERANCES, "GEOMETRIC_TOLERANCE"), self.tolerance,
             lambda number: self.references(self.tolerance_attributes(number)[3:4])),
            (("DATUM_FEATURE", "DIMENSIONAL_SIZE_WITH_DATUM_FEATURE", *TARGETS),
             self.datum_feature, lambda number: [number]),
        )
        for types, read, features in readers:
            for number, _ in self.each(*types):
                if not self.attempt("owner", self.is_own, [number]):
                    continue
                entry = self.attempt("annotation", read, number)
                if entry is None:
                    continue
                callout = with_picture.get(number)
                if callout is None and entry["type"] == "DATUM":
                    # Some files point at the datum itself, not at its feature.
                    callout = with_picture.get(self.datum_of.get(number))
                faces = [
                    face for feature in self.attempt("feature", features, number) or []
                    for face in self.attempt("faces", self.faces_of, feature) or []
                ]
                self.add(entry, number, callout, drawn, faces)
                used.add(callout)
        for number in callouts:
            if number in used or number not in drawn and not self.meanings.get(number):
                continue
            if not self.attempt("owner", self.is_own, self.meanings.get(number, []), number):
                continue
            words = next(filter(None, map(self.words_of, self.meanings.get(number, []))), None)
            if words:
                general = not any(
                    self.attempt("faces", self.faces_of, meaning)
                    for meaning in self.meanings[number]
                )
                entry = {"type": "NOTE", "text": words}
                if general:
                    entry["subtype"] = "general"
                faces = [f for meaning in self.meanings[number] for f in self.faces_of(meaning)]
                self.add(entry, number, number, drawn, faces)
            elif number in drawn and not self.is_shown(number, used, with_picture):
                self.add({"type": "OTHER"}, number, number, drawn, [])
        self.merge()
        self.attempt("views", self.add_views, drawn, with_picture)
        for what, count in self.problems.items():
            self.result.warnings.append(f"PMI: {count} × {what} could not be read.")
        return self.result

    def fits(self, meaning: int, callout: int) -> tuple[bool, int]:
        """How well a callout stands for a meaning, if there are several.

        A tolerance frame can also be linked to the datum below it, which has a label of its own.
        """
        return (meaning, callout) in self.linked, -len(set(self.meanings[callout]))

    def is_shown(self, callout: int, used: set[int], with_picture: dict[int, int]) -> bool:
        """Whether everything that a callout stands for has another picture already."""
        meanings = self.meanings.get(callout, [])
        return bool(meanings) and all(with_picture.get(number) in used for number in meanings)

    # Views

    def read_views(self) -> list[_View]:
        views = []
        for number, entity in self.each("DRAUGHTING_MODEL"):
            view = self.attempt("view", self.read_view, number, entity)
            if view is not None and len(views) < MAX_VIEWS:
                views.append(view)
        return views

    def read_view(self, number: int, entity: dict) -> _View | None:
        values = entity.get("REPRESENTATION") or entity["DRAUGHTING_MODEL"]
        items = self.references(values[1])
        found = ((item, self.attributes(item, *CAMERAS)) for item in items)
        camera = next(((item, camera) for item, camera in found if camera), None)
        callouts = {
            element for item in items if camera is None or item != camera[0]
            for element in (item, *self.references(self.attributes(item, "ANNOTATION_PLANE")[3:4]))
        }
        if camera is None or not callouts:
            return None
        hidden = []
        for item in items:
            path = self.attempt("hidden part of a view", self.hidden_path, item)
            if path and path not in hidden:
                hidden.append(path)
        # With a subassembly, Inventor also names everything inside it.
        hidden = [p for p in hidden if not any(p != q and p[: len(q)] == q for q in hidden)]
        # The third axis of a camera points into the scene, and the first to its left.
        place = self.placement(camera[1][1])
        scale = self.length_scale(values[2])
        cuts = []
        for plane in self.references(camera[1][3:4]):
            matrix = self.plane(plane)
            if matrix is None:
                raise ValueError("a cut is not made with planes")
            matrix[:3, 3] *= scale
            cuts.append(matrix)
        return _View(
            number,
            str(values[0] or camera[1][0] or "").strip()[:MAX_NAME] or "View",
            -place[:3, 0], place[:3, 1], -place[:3, 2],
            callouts | {part for callout in callouts for part in self.occurrences(callout)},
            cuts,
            hidden,
        )

    def hidden_path(self, item: int) -> list[list[str]] | None:
        """The occurrence that a view hides with this item, as names from the top down.

        A view has a style of its own for the occurrence, which the file marks as invisible. Its
        context names the placements that lead to the occurrence.
        """
        values = self.attributes(item, "CONTEXT_DEPENDENT_OVER_RIDING_STYLED_ITEM")
        if not values or item not in self.hidden:
            return None
        target = self.step.entity(values[2])
        if not any(name.endswith("REPRESENTATION") or name == "MAPPED_ITEM" for name in target):
            # One body or face. The preview can only hide whole parts.
            return None
        if self.usages is None:
            self.usages = self.read_usages()
        usages = [self.usages[n] for n in self.references(values[4]) if n in self.usages]
        path, products = [], set(self.roots)
        while usages:
            following = next((u for u in usages if u[3] in products), None)
            if following is None:
                raise ValueError("the placements do not start at the top")
            usages.remove(following)
            names = [str(following[index] or "").strip() for index in (1, 0, 5)]
            path.append(list(dict.fromkeys(name for name in names if name)))
            products = {following[4]}
        return path

    def read_usages(self) -> dict[int, list]:
        """For the placement of an occurrence, its entry in the structure."""
        result = {}

        def placement(_, entity):
            relationship, definition = entity["CONTEXT_DEPENDENT_SHAPE_REPRESENTATION"][:2]
            usage = self.attributes(definition, "PRODUCT_DEFINITION_SHAPE", "PROPERTY_DEFINITION")[2]
            values = self.attributes(usage, "NEXT_ASSEMBLY_USAGE_OCCURRENCE")
            if values:
                result[relationship] = [*values, None][:6]

        self.collect(placement, "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION")
        return result

    def check_planes(self, drawn: dict[int, Picture]) -> None:
        """The plane of an annotation says from where it is read. Some files are wrong about it."""
        for picture in drawn.values():
            if picture.normal is None or not picture.vertices:
                continue
            # Of the letters. Leaders, and an arrow at their end, can leave the plane.
            points = np.concatenate(picture.vertices)
            _, sizes, axes = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
            is_flat = len(sizes) == 3 and sizes[2] < 0.3 * sizes[1]
            if is_flat and abs(axes[2] @ np.array(picture.normal)) < 0.7:
                picture.right = picture.normal = None
        # Text that runs to the right in its view, but upside down and as seen from behind.
        # Designers place single ones like that. If most of a file is, its planes are wrong.
        reversed_ones, count = {}, 0
        for view in self.views:
            for number, picture in drawn.items():
                if picture.normal is None or not self.is_in(number, view):
                    continue
                normal, right = np.array(picture.normal), np.array(picture.right)
                count += 1
                if (
                    right @ view.right > 0.05
                    and np.cross(normal, right) @ view.up < -0.05
                    and normal @ view.reader < -0.05
                ):
                    reversed_ones[number] = picture
        if len(reversed_ones) > count / 2:
            for picture in reversed_ones.values():
                picture.normal = [-value for value in picture.normal]

    def is_in(self, callout: int, view: _View) -> bool:
        return callout in view.callouts or not view.callouts.isdisjoint(self.occurrences(callout))

    def add_views(self, drawn: dict[int, Picture], with_picture: dict[int, int]) -> None:
        with_entry = {self.callout_of.get(entry["id"]) for entry in self.result.entries}
        seen: list[tuple[str, list[str], np.ndarray, str, list]] = []
        names: dict[str, int] = defaultdict(int)
        # Without the default view, if there are others.
        views = [view for view in self.views if view.name != DEFAULT_VIEW] or self.views
        for view in views:
            shown = [number for number in drawn if self.is_in(number, view)]
            callouts = set(shown) & with_entry
            for number in set(shown) - with_entry:
                # Another view has the callout that stands for the same annotation.
                callouts.update(with_picture.get(m) for m in self.meanings.get(number, []))
            annotations = [
                entry["id"] for entry in self.result.entries
                if self.callout_of.get(entry["id"]) in callouts
            ]
            if not annotations:
                continue
            sides = [
                float(np.array(drawn[number].normal) @ view.reader)
                for number in shown if drawn[number].normal is not None
            ]
            # Some cameras are on the side from which nothing can be read.
            is_behind = bool(sides) and max(sides) < 0.05 and min(sides) < -0.05
            reader = -view.reader if is_behind else view.reader
            up = _axis(view.up)
            # A copy, such as "MBD_A(Work)". Under another name, the views can differ in something
            # that the file does not say, such as the cut of a view of Inventor.
            if any(
                view.name.startswith(n) and a == annotations and u == up and h == view.hidden
                and d @ reader > 0.999
                for n, a, d, u, h in seen
            ):
                continue
            seen.append((view.name, annotations, reader, up, view.hidden))
            names[view.name] += 1
            count = names[view.name]
            entry = {
                "id": f"view-{view.number}",
                "name": view.name if count == 1 else f"{view.name[: MAX_NAME - 8]} ({count})",
                "direction": (reader.round(6) + 0.0).tolist(),
                "up": up,
            }
            if view.cuts:
                section = self.section_of(view.cuts)
                if section:
                    entry["section"] = section
                else:
                    self.problems["cut of a view"] += 1
            self.result.views.append({**entry, "annotations": annotations})
            if view.hidden:
                self.result.hidden_parts[entry["id"]] = view.hidden

    @staticmethod
    def section_of(cuts: list[np.ndarray]) -> dict | None:
        """A cut with one plane across an axis, as in the viewer. What its normal points to goes."""
        if len(cuts) != 1:
            return None
        normal, origin = cuts[0][:3, 2], cuts[0][:3, 3]
        index = int(np.argmax(np.abs(normal)))
        if abs(normal[index]) < 0.9999:
            return None
        return {
            "axis": "xyz"[index],
            "position_mm": _clean(round(float(origin[index]), 6)),
            "removed": "above" if normal[index] > 0 else "below",
        }

    def merge(self) -> None:
        """Without a picture or name, equal annotations of several faces are one with a count."""
        first: dict[str, dict] = {}
        entries = []
        for entry in self.result.entries:
            content = {key: value for key, value in entry.items() if key != "id"}
            key = json.dumps(content, sort_keys=True)
            if "picture" in entry or "name" in entry or key not in first:
                first.setdefault(key, entry)
                entries.append(entry)
                continue
            known = first[key]
            known["count"] = known.get("count", 1) + 1
            faces = self.result.faces.pop(entry["id"], [])
            together = self.result.faces.setdefault(known["id"], [])
            together += [face for face in faces if face not in together]
        self.result.entries = entries

    def in_contract_units(self, entry: dict) -> dict:
        """Lengths in millimeters. The value and unit of the file stay next to them."""
        unit = entry.get("unit")
        if unit in (None, "mm", "deg"):
            return entry
        names = ("value", "lower", "upper", "minimum", "maximum", "projected", "unequal", "per")
        size = self.sizes[unit]
        result = {
            key: round(value * size, 9) if key in names else value for key, value in entry.items()
        }
        result["unit"] = "mm"
        if "value" in entry:
            result |= {"source_value": entry["value"], "source_unit": unit}
        return result

    def add(self, entry: dict, number: int, callout: int | None, drawn: dict, faces: list) -> None:
        if len(self.result.entries) >= MAX_ANNOTATIONS:
            return
        identifier = f"pmi-{number}"
        if identifier in self.identifiers:
            identifier += "-datum"  # A dimension can be a datum as well.
        self.identifiers.add(identifier)
        source = callout or number
        values = self.attributes(source, "DRAUGHTING_CALLOUT", *OCCURRENCES)
        name = str(values[0] or "").strip()[:MAX_NAME] if values else ""
        entry = {"id": identifier, **self.in_contract_units(entry)}
        self.callout_of[identifier] = callout
        if name:
            entry["name"] = name
        picture = drawn.get(callout)
        if picture:
            entry["picture"] = picture.id
            self.result.pictures[picture.id] = picture
            if callout in self.hidden or set(self.occurrences(callout)) & self.hidden:
                entry["hidden"] = True
        self.result.entries.append(entry)
        if faces:
            self.result.faces[identifier] = list(dict.fromkeys(int(face) for face in faces))


def _flat(value) -> list:
    if isinstance(value, tuple):
        return _flat(value[1])
    if isinstance(value, list):
        return [item for part in value for item in _flat(part)]
    return [value]

