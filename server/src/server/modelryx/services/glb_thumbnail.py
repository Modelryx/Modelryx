"""Make the overview image of a revision from its managed GLB.

It shows the model as the 3D preview opens it: from the same side, in the same colors and with
the edges of the CAD system. The drawing itself is in ``software_render``.
"""

from __future__ import annotations

import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from modelryx.services.software_render import (
    Surface,
    creased_normals,
    look_from,
    render,
    sharp_edges,
)

THUMBNAIL_NAME = "revision-thumbnail.png"
_COMPONENT_TYPES = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
_COMPONENT_COUNTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def up_axis(cad_system: str | None) -> str:
    """As ``defaultUpAxis`` in ``front/src/viewer/upAxisPreference.ts``."""
    return "y" if re.search(r"inventor|solid\s*works", cad_system or "", re.IGNORECASE) else "z"


def _node_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        values = np.array(node["matrix"], dtype=float)
        if values.shape != (16,):
            raise ValueError("Invalid GLB node matrix")
        return values.reshape(4, 4).T
    x, y, z, w = (float(value) for value in node.get("rotation", [0, 0, 0, 1]))
    matrix = np.identity(4)
    matrix[:3, :3] = np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    ) * np.array(node.get("scale", [1, 1, 1]), dtype=float)
    matrix[:3, 3] = node.get("translation", [0, 0, 0])
    return matrix


def _read_glb(path: Path) -> tuple[dict, memoryview]:
    data = path.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF" or struct.unpack_from("<I", data, 4)[0] != 2:
        raise ValueError("Invalid GLB 2.0 file")
    if struct.unpack_from("<I", data, 8)[0] != len(data):
        raise ValueError("Invalid GLB length")
    chunks: dict[bytes, memoryview] = {}
    view = memoryview(data)
    offset = 12
    while offset + 8 <= len(data):
        length, kind = struct.unpack_from("<I4s", data, offset)
        offset += 8
        if length > len(data) - offset:
            raise ValueError("Invalid GLB chunk length")
        chunks[kind] = view[offset : offset + length]
        offset += length
    if b"JSON" not in chunks or b"BIN\x00" not in chunks:
        raise ValueError("GLB lacks JSON or binary geometry")
    return json.loads(chunks[b"JSON"].tobytes().decode("utf-8")), chunks[b"BIN\x00"]


def _linear(value: float) -> float:
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


@dataclass(frozen=True)
class _Display:
    """How the CAD system shows a part. What is None follows from the file."""

    color: tuple[float, float, float] | None = None
    opacity: float | None = None
    visible: bool = True

    @staticmethod
    def read(value: object, before: _Display | None = None) -> _Display:
        before = before or _Display()
        if not isinstance(value, dict):
            return before
        color, opacity, visible = value.get("color"), value.get("opacity"), value.get("visible")
        known = isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)
        number = isinstance(opacity, int | float) and not isinstance(opacity, bool)
        return _Display(
            color=tuple(_linear(int(color[i : i + 2], 16) / 255) for i in (1, 3, 5))
            if known
            else before.color,
            opacity=min(1.0, max(0.0, float(opacity))) if number else before.opacity,
            visible=visible if isinstance(visible, bool) else before.visible,
        )


def _preview_displays(path: Path | None) -> dict[str, dict]:
    """The display of the shapes in ``model-preview.json``, which wins over that in the GLB."""
    if path is None:
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    result: dict[str, dict] = {}
    for item in document.get("items", []) if isinstance(document, dict) else []:
        if not isinstance(item, dict) or item.get("nodeType") == "reference":
            continue
        if re.fullmatch(r"origin\d*", str(item.get("name", "")), re.IGNORECASE):
            continue
        display = item.get("display")
        if not isinstance(display, dict):
            continue
        occurrence_id = item.get("occurrenceId")
        render_ids = item.get("renderOccurrenceIds")
        if isinstance(render_ids, list) and render_ids:
            ids = [value for value in render_ids if isinstance(value, str)]
        else:
            render_id = item.get("renderOccurrenceId", occurrence_id)
            ids = [render_id] if render_id == occurrence_id and isinstance(render_id, str) else []
        for render_id in ids:
            result[render_id] = display
    return result


class _Model:
    """Reads the parts of a GLB, each shape once however often it is placed."""

    def __init__(self, document: dict, binary: memoryview) -> None:
        self.document, self.binary = document, binary
        self.shapes: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray | None] | None] = {}
        self.outlines: dict[int, np.ndarray] = {}

    def accessor(self, index: int) -> np.ndarray:
        spec = self.document["accessors"][index]
        if spec.get("sparse") or spec.get("bufferView") is None:
            raise ValueError("Sparse GLB accessors are unsupported for thumbnails")
        view = self.document["bufferViews"][spec["bufferView"]]
        if view.get("buffer", 0) != 0:
            raise ValueError("External GLB buffers are unsupported")
        kind = np.dtype(_COMPONENT_TYPES[spec["componentType"]])
        width, count = _COMPONENT_COUNTS[spec["type"]], spec["count"]
        stride = view.get("byteStride", kind.itemsize * width)
        offset = view.get("byteOffset", 0) + spec.get("byteOffset", 0)
        end = offset + (count - 1) * stride + kind.itemsize * width
        if count < 1 or offset < 0 or stride < kind.itemsize * width or end > len(self.binary):
            raise ValueError("GLB accessor exceeds the binary chunk")
        values = np.ndarray(
            (count, width), kind, self.binary, offset, strides=(stride, kind.itemsize)
        )
        if not spec.get("normalized") or kind.kind == "f":
            return values
        return np.maximum(values / float(np.iinfo(kind).max), -1)

    def triangles(self, primitive: dict) -> int:
        index = primitive.get("indices", primitive["attributes"]["POSITION"])
        return self.document["accessors"][index]["count"] // 3

    def shape(self, primitive: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray | None] | None:
        """Corners, normals, and the colors of the triangles if the file has any."""
        if id(primitive) not in self.shapes:
            self.shapes[id(primitive)] = self._read_shape(primitive)
        return self.shapes[id(primitive)]

    def _read_shape(self, primitive: dict):
        attributes = primitive["attributes"]
        position = self.accessor(attributes["POSITION"]).astype(float)
        if "indices" in primitive:
            corner = self.accessor(primitive["indices"]).reshape(-1).astype(np.int64)
            if corner.max() >= len(position):
                raise ValueError("GLB accessor index is out of bounds")
        else:
            corner = np.arange(len(position))
        corner = corner[: len(corner) // 3 * 3].reshape(-1, 3)
        corner = corner[np.isfinite(position).all(axis=1)[corner].all(axis=1)]
        if not len(corner):
            return None
        corners = position[corner]
        normals = (
            self.accessor(attributes["NORMAL"]).astype(float)[corner]
            if "NORMAL" in attributes
            else creased_normals(corners)
        )
        colors = None
        if "COLOR_0" in attributes:
            colors = self.accessor(attributes["COLOR_0"])[:, :3][corner].mean(axis=1)
        return corners, normals, colors

    def outline(self, primitive: dict) -> np.ndarray:
        if id(primitive) not in self.outlines:
            shape = self.shape(primitive)
            self.outlines[id(primitive)] = sharp_edges(shape[0]) if shape else np.empty((0, 2, 3))
        return self.outlines[id(primitive)]


def _placed(points: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    return points @ matrix[:3, :3].T + matrix[:3, 3]


def render_glb_thumbnail(
    source: Path,
    destination: Path,
    *,
    preview_path: Path | None = None,
    up: str = "z",
    size: tuple[int, int] = (960, 600),
    max_triangles: int = 1_500_000,
) -> None:
    document, binary = _read_glb(source)
    model = _Model(document, binary)
    meshes, nodes = document.get("meshes", []), document.get("nodes", [])
    materials = document.get("materials", [])
    displays = _preview_displays(preview_path)
    # Each entry: the primitives of a node, its place, its display and the edges of the CAD system.
    parts: list[tuple[list[dict], np.ndarray, _Display, object]] = []

    def visit(
        index: int, parent: np.ndarray, above: frozenset[int], display: _Display, edges: object
    ) -> None:
        if index in above:
            raise ValueError("Cyclic GLB node hierarchy")
        node = nodes[index]
        matrix = parent @ _node_matrix(node)
        extras = node.get("extras")
        metadata = extras.get("modelryx") if isinstance(extras, dict) else None
        if isinstance(metadata, dict) and isinstance(metadata.get("partId"), str):
            display = _Display.read(metadata.get("display"))
            edges = metadata.get("edgeSegments")
            occurrence_id = metadata.get("occurrenceId")
            if isinstance(occurrence_id, str):
                display = _Display.read(displays.get(occurrence_id), display)
        if "mesh" in node:
            primitives = [
                primitive
                for primitive in meshes[node["mesh"]].get("primitives", [])
                if primitive.get("mode", 4) == 4 and "POSITION" in primitive.get("attributes", {})
            ]
            if primitives:
                parts.append((primitives, matrix, display, edges))
        for child in node.get("children", []):
            visit(child, matrix, above | {index}, display, edges)

    scenes = document.get("scenes", [])
    roots = scenes[document.get("scene", 0)].get("nodes", []) if scenes else range(len(nodes))
    for root in roots:
        visit(root, np.identity(4), frozenset(), _Display(), None)

    # A model with everything hidden still needs an image.
    parts = [part for part in parts if part[2].visible] or parts
    if sum(model.triangles(p) for part in parts for p in part[0]) > max_triangles:
        parts = _largest(model, parts, max_triangles)

    surfaces: list[Surface] = []
    for primitives, matrix, display, stated in parts:
        edges = _stated_edges(stated)
        turn = np.linalg.pinv(matrix[:3, :3])
        for number, primitive in enumerate(primitives):
            shape = model.shape(primitive)
            if shape is None:
                continue
            corners, normals, colors = shape
            color, opacity = _material(materials, primitive.get("material"))
            if display.color is not None:
                color = np.array(display.color)
            elif colors is not None:
                color = color * colors
            lines = model.outline(primitive) if edges is None else edges
            surfaces.append(
                Surface(
                    corners=_placed(corners, matrix),
                    normals=normals @ turn,
                    color=color,
                    opacity=opacity if display.opacity is None else display.opacity,
                    # The edges are those of the whole node.
                    edges=_placed(lines, matrix) if edges is None or number == 0 else lines[:0],
                )
            )
    if not surfaces:
        raise ValueError("GLB has no renderable triangles")
    upward = (0.0, 1.0, 0.0) if up == "y" else (0.0, 0.0, 1.0)
    # The `iso` view of the 3D preview, front/src/viewer/camera.ts.
    direction = (1.0, 0.8, 1.0) if up == "y" else (1.0, -1.0, 0.8)
    image = render(surfaces, look_from(direction, upward), size)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="PNG")


def _largest(model: _Model, parts: list, max_triangles: int) -> list:
    """Leaves out the smallest parts of a very large model. They would hardly be seen."""

    def extent(part: tuple) -> float:
        bounds = [
            model.document["accessors"][primitive["attributes"]["POSITION"]]
            for primitive in part[0]
        ]
        sizes = [
            np.array(entry["max"], dtype=float) - np.array(entry["min"], dtype=float)
            for entry in bounds
            if "min" in entry and "max" in entry
        ]
        return max((float(np.linalg.norm(part[1][:3, :3] @ size)) for size in sizes), default=0.0)

    chosen, total = [], 0
    for part in sorted(parts, key=extent, reverse=True):
        count = sum(model.triangles(primitive) for primitive in part[0])
        if chosen and total + count > max_triangles:
            continue
        chosen.append(part)
        total += count
    return chosen


def _stated_edges(value: object) -> np.ndarray | None:
    """Pairs of points from the flat list of a CAD worker, or None if it gives no edges."""
    if not isinstance(value, list) or not value or len(value) % 6:
        return None
    try:
        edges = np.array(value, dtype=float).reshape(-1, 2, 3)
    except (TypeError, ValueError):
        return None
    return edges if np.isfinite(edges).all() else None


def _material(materials: list, index: object) -> tuple[np.ndarray, float]:
    material = materials[index] if isinstance(index, int) and index < len(materials) else {}
    factor = material.get("pbrMetallicRoughness", {}).get("baseColorFactor", [1, 1, 1, 1])
    values = [float(value) for value in factor]
    if len(values) != 4 or not all(math.isfinite(value) for value in values):
        values = [1.0, 1.0, 1.0, 1.0]
    return np.array(values[:3]), values[3] if material.get("alphaMode") == "BLEND" else 1.0
