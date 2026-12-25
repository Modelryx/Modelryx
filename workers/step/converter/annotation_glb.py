"""Writes `pmi.glb`: the pictures of annotations, and the faces that they apply to.

It has the same coordinates as `model.glb`. The viewer finds its nodes by their extras, because
loaders change names that occur twice:

- `{"modelryx": {"picture": id, "right": …, "normal": …, "center": …}}`, with a child for its lines
  and one for its filled shapes
- `{"modelryx": {"faces": stable_id}}`, the faces that an annotation applies to
"""

import json
import struct
from pathlib import Path

import numpy as np

_LINES, _TRIANGLES = 1, 4
_FLOAT, _UNSIGNED = 5126, 5125
_VERTICES, _INDICES = 34962, 34963


class _Buffer:
    def __init__(self) -> None:
        self.data = bytearray()
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def add(self, values: np.ndarray, *, indices: bool) -> int:
        content = values.astype("<u4" if indices else "<f4")
        self.views.append({
            "buffer": 0,
            "byteOffset": len(self.data),
            "byteLength": content.nbytes,
            "target": _INDICES if indices else _VERTICES,
        })
        accessor = {
            "bufferView": len(self.views) - 1,
            "componentType": _UNSIGNED if indices else _FLOAT,
            "count": len(content),
            "type": "SCALAR" if indices else "VEC3",
        }
        if not indices:
            accessor["min"] = content.min(axis=0).tolist()
            accessor["max"] = content.max(axis=0).tolist()
        self.data += content.tobytes()
        self.accessors.append(accessor)
        return len(self.accessors) - 1


def segments(lines: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """The points of all lines, and the pairs of them to connect."""
    pairs, offset = [], 0
    for line in lines:
        starts = np.arange(offset, offset + len(line) - 1)
        pairs.append(np.column_stack((starts, starts + 1)))
        offset += len(line)
    return np.concatenate(lines), np.concatenate(pairs)


def write_annotation_glb(
    pictures, faces: dict[str, tuple[np.ndarray, np.ndarray]], path: str | Path
) -> bool:
    """`faces` are vertices and triangles by annotation, in millimeters like the pictures."""
    buffer = _Buffer()
    nodes: list[dict] = [{"scale": [0.001, 0.001, 0.001], "children": []}]
    meshes: list[dict] = []
    known: dict[tuple[int, int], int] = {}

    def node(value: dict, parent: int = 0) -> int:
        nodes.append(value)
        nodes[parent].setdefault("children", []).append(len(nodes) - 1)
        return len(nodes) - 1

    def mesh(points: np.ndarray, indices: np.ndarray, mode: int) -> int:
        meshes.append({"primitives": [{
            "attributes": {"POSITION": buffer.add(points, indices=False)},
            "indices": buffer.add(indices.reshape(-1), indices=True),
            "mode": mode,
        }]})
        return len(meshes) - 1

    for picture in pictures:
        low, high = picture.bounds()
        about = {"picture": picture.id, "center": ((low + high) / 2).round(4).tolist()}
        if picture.normal and picture.right:
            about.update(right=picture.right, normal=picture.normal)
        group = node({"name": picture.id, "extras": {"modelryx": about}})
        if picture.lines:
            node({"mesh": mesh(*segments(picture.lines), _LINES)}, group)
        if picture.triangles:
            vertices, triangles = map(np.concatenate, (picture.vertices, picture.triangles))
            node({"mesh": mesh(vertices, triangles, _TRIANGLES)}, group)
    for identifier, (vertices, triangles) in faces.items():
        # Annotations of the same faces share them.
        key = (id(vertices), id(triangles))
        if key not in known:
            known[key] = mesh(vertices, triangles, _TRIANGLES)
        node({"mesh": known[key], "extras": {"modelryx": {"faces": identifier}}})
    if not meshes:
        return False

    document = {
        "asset": {"version": "2.0", "generator": "modelryx-step-worker"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": nodes,
        "meshes": meshes,
        "accessors": buffer.accessors,
        "bufferViews": buffer.views,
        "buffers": [{"byteLength": len(buffer.data)}],
    }
    text = json.dumps(document, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    body = b"".join((
        struct.pack("<I4s", len(text), b"JSON"), text,
        struct.pack("<I4s", len(buffer.data), b"BIN\0"), bytes(buffer.data),
    ))
    Path(path).write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body)
    return True
