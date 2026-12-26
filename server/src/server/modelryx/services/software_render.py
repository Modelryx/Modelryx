"""Draw triangles and edges into a picture with NumPy, without a GPU or a display server.

Each pixel keeps the nearest surface, so faces never shine through each other. The lighting
follows the 3D preview in the browser (``front/src/viewer/studio.ts`` and ``ModelryxViewer.ts``).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFilter

FIELD_OF_VIEW = 30.0
CREASE_ANGLE = 32.0
# Pixels are drawn at twice the size and averaged, for smooth outlines.
SUPERSAMPLING = 2
_BATCH = 2_000_000
_MAX_NORMAL_PAIRS = 20_000_000
# Along the camera's right, up and back. The lights travel with the camera, as in the viewer.
_LIGHTS = (((-1.1, 1.0, 0.9), 0.46), ((1.0, 0.1, 0.7), 0.15))
_EDGE_COLOR = np.array([0x1F, 0x27, 0x30], dtype=np.float32) / 255
_EDGE_OPACITY = 0.8
_SHADOW_STRENGTH = 0.42
_SHADOW_GRID = 256
_SHADOW_PICTURE = 1024


@dataclass
class Camera:
    """Axes of the picture. ``back`` points from the model to the camera, ``up`` is the model's."""

    right: np.ndarray
    top: np.ndarray
    back: np.ndarray
    up: np.ndarray


@dataclass
class Surface:
    """Triangles of one part, placed in the scene."""

    corners: np.ndarray  # triangles x 3 x 3
    normals: np.ndarray  # triangles x 3 x 3
    color: np.ndarray  # 3, or triangles x 3; linear
    opacity: float = 1.0
    edges: np.ndarray = field(default_factory=lambda: np.empty((0, 2, 3)))


def look_from(direction: tuple[float, float, float], up: tuple[float, float, float]) -> Camera:
    back = np.array(direction, dtype=float)
    back /= np.linalg.norm(back)
    above = np.array(up, dtype=float)
    right = np.cross(above, back)
    right /= np.linalg.norm(right)
    return Camera(right=right, top=np.cross(back, right), back=back, up=above)


def _unit(vectors: np.ndarray) -> np.ndarray:
    length = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return np.divide(vectors, length, out=np.zeros_like(vectors), where=length > 0)


def _weld(corners: np.ndarray) -> np.ndarray:
    """The same number for all corners at the same place."""
    points = corners.reshape(-1, 3)
    low = points.min(axis=0)
    size = float((points.max(axis=0) - low).max()) or 1.0
    grid = np.rint((points - low) / size * (2**20)).astype(np.int64)
    key = (grid[:, 0] << 42) | (grid[:, 1] << 21) | grid[:, 2]
    return np.unique(key, return_inverse=True)[1].reshape(-1, 3)


def creased_normals(corners: np.ndarray) -> np.ndarray:
    """Normals that are smooth on a curved face and sharp at an edge of the part.

    CAD workers write one patch for each face, without normals.
    """
    sides = np.roll(corners, -1, axis=1) - corners
    face = _unit(np.cross(sides[:, 0], sides[:, 1]))
    flat = np.repeat(face[:, None, :], 3, axis=1)
    # Weighted by the angle at the corner, the result does not depend on the triangulation.
    ahead = _unit(sides)
    cosines = -np.einsum("tcx,tcx->tc", ahead, np.roll(ahead, 1, axis=1))
    weight = np.arccos(np.clip(cosines, -1, 1)).reshape(-1)

    place = _weld(corners).reshape(-1)
    direction = np.repeat(np.rint(face * 200).astype(np.int64) + 200, 3, axis=0)
    key = (place << 27) | (direction[:, 0] << 18) | (direction[:, 1] << 9) | direction[:, 2]
    groups, member = np.unique(key, return_inverse=True)
    member = member.reshape(-1)
    normals = flat.reshape(-1, 3) * weight[:, None]
    total = np.stack(
        [np.bincount(member, normals[:, axis], len(groups)) for axis in range(3)], axis=1
    )
    unit = _unit(total)

    # Every direction at a place takes in the others there that it meets without a crease.
    at = groups >> 27
    start = np.flatnonzero(np.r_[True, at[1:] != at[:-1]])
    count = np.diff(np.r_[start, len(at)])
    others = np.repeat(count, count)
    if int(others.sum()) > _MAX_NORMAL_PAIRS:
        return flat
    first = np.repeat(np.arange(len(at)), others)
    second = np.repeat(np.repeat(start, count), others) + _ranks(others)
    smooth = np.einsum("ix,ix->i", unit[first], unit[second]) > np.cos(np.radians(CREASE_ANGLE))
    first, second = first[smooth], second[smooth]
    joined = np.stack(
        [np.bincount(first, total[second, axis], len(at)) for axis in range(3)], axis=1
    )
    return _unit(joined)[member].reshape(-1, 3, 3)


def face_normals(corners: np.ndarray) -> np.ndarray:
    return _unit(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 1]))


def sharp_edges(
    corners: np.ndarray, angle: float = 20.0, *, face: np.ndarray | None = None
) -> np.ndarray:
    """Sides of triangles where two faces meet at an angle, or where a surface ends.

    ``face`` has the true normals of the triangles of a simplified surface. Such a surface can
    have small gaps, so where it ends is not shown.
    """
    simplified = face is not None
    if face is None:
        face = face_normals(corners)
    place = _weld(corners)
    ends = np.stack([place, np.roll(place, -1, axis=1)], axis=-1).reshape(-1, 2)
    kept = np.flatnonzero(ends[:, 0] != ends[:, 1])
    low, high = ends[kept].min(axis=1), ends[kept].max(axis=1)
    key = low * (int(place.max(initial=0)) + 1) + high
    order = np.argsort(key, kind="stable")
    key, kept = key[order], kept[order]
    start = np.flatnonzero(np.r_[True, key[1:] != key[:-1]]) if len(key) else key
    count = np.diff(np.r_[start, len(key)])
    paired = count == 2
    first = face[kept[start] // 3]
    second = face[kept[np.minimum(start + 1, max(len(key) - 1, 0))] // 3]
    sharp = np.abs(np.einsum("ix,ix->i", first, second)) < np.cos(np.radians(angle))
    ends_here = (count == 1) & (not simplified)
    chosen = kept[start[ends_here | (paired & sharp)]]
    a, b = corners[chosen // 3, chosen % 3], corners[chosen // 3, (chosen + 1) % 3]
    return np.stack([a, b], axis=1)


def _ranks(counts: np.ndarray) -> np.ndarray:
    """0, 1, 2 ... for each of the counts, one after the other."""
    ends = np.cumsum(counts)
    return np.arange(ends[-1] if len(ends) else 0) - np.repeat(ends - counts, counts)


def _batches(counts: np.ndarray) -> Iterator[slice]:
    ends = np.cumsum(counts)
    start = 0
    while start < len(counts):
        done = ends[start - 1] if start else 0
        stop = max(start + 1, int(np.searchsorted(ends, done + _BATCH, side="right")))
        yield slice(start, stop)
        start = stop


def _covered_pixels(
    points: np.ndarray, width: int, height: int
) -> Iterator[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Triangle, column and row of every pixel whose middle is inside a triangle."""
    x, y = points[:, :, 0], points[:, :, 1]
    top = np.clip(np.ceil(y.min(axis=1) - 0.5), 0, height).astype(np.int64)
    bottom = np.clip(np.floor(y.max(axis=1) - 0.5), -1, height - 1).astype(np.int64)
    inside = (x.max(axis=1) >= 0) & (x.min(axis=1) <= width)
    rows = np.where(inside, np.maximum(bottom - top + 1, 0), 0)
    for batch in _batches(rows):
        triangle = np.repeat(np.arange(batch.start, batch.stop), rows[batch])
        if not len(triangle):
            continue
        row = top[triangle] + _ranks(rows[batch])
        middle = row + 0.5
        left = np.full(len(triangle), np.inf)
        right = np.full(len(triangle), -np.inf)
        for a, b in ((0, 1), (1, 2), (2, 0)):
            ya, yb = y[triangle, a], y[triangle, b]
            crosses = (ya <= middle) != (yb <= middle)
            share = np.divide(middle - ya, yb - ya, out=np.zeros_like(middle), where=crosses)
            at = x[triangle, a] + share * (x[triangle, b] - x[triangle, a])
            left = np.where(crosses, np.minimum(left, at), left)
            right = np.where(crosses, np.maximum(right, at), right)
        found = left <= right
        triangle, row, left, right = triangle[found], row[found], left[found], right[found]
        begin = np.clip(np.ceil(left - 0.5), 0, width).astype(np.int64)
        end = np.clip(np.floor(right - 0.5), -1, width - 1).astype(np.int64)
        lengths = np.maximum(end - begin + 1, 0)
        for part in _batches(lengths):
            repeats = lengths[part]
            if repeats.sum():
                yield (
                    np.repeat(triangle[part], repeats),
                    np.repeat(begin[part], repeats) + _ranks(repeats),
                    np.repeat(row[part], repeats),
                )


class _Layer:
    """The nearest triangle at each pixel. ``near`` grows towards the camera and is 0 if empty."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.near = np.zeros(width * height, dtype=np.float32)
        self.triangle = np.full(width * height, -1, dtype=np.int32)

    def draw(self, points: np.ndarray, behind: np.ndarray | None = None) -> None:
        """``points`` are triangles x 3 corners x (column, row, nearness)."""
        shares = _Shares(points)
        for triangle, column, row in _covered_pixels(points, self.width, self.height):
            u, v = shares.at(triangle, column, row)
            z = points[:, :, 2]
            near = z[triangle, 0] * (1 - u - v) + z[triangle, 1] * u + z[triangle, 2] * v
            near = near.astype(np.float32)
            pixel = row * self.width + column
            if behind is not None:
                shown = near > behind[pixel]
                triangle, near, pixel = triangle[shown], near[shown], pixel[shown]
            np.maximum.at(self.near, pixel, near)
            wins = near >= self.near[pixel]
            self.triangle[pixel[wins]] = triangle[wins]


class _Shares:
    """How much the second and third corner of a triangle count at a pixel."""

    def __init__(self, points: np.ndarray) -> None:
        self.origin = points[:, 0, :2]
        self.b = points[:, 1, :2] - self.origin
        self.c = points[:, 2, :2] - self.origin
        area = self.b[:, 0] * self.c[:, 1] - self.b[:, 1] * self.c[:, 0]
        self.scale = np.divide(1.0, area, out=np.zeros_like(area), where=np.abs(area) > 1e-12)

    def at(
        self, triangle: np.ndarray, column: np.ndarray, row: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        x = column + 0.5 - self.origin[triangle, 0]
        y = row + 0.5 - self.origin[triangle, 1]
        b, c, scale = self.b[triangle], self.c[triangle], self.scale[triangle]
        u = np.clip((x * c[:, 1] - y * c[:, 0]) * scale, 0, 1)
        v = np.clip((y * b[:, 0] - x * b[:, 1]) * scale, 0, 1)
        return u, np.minimum(v, 1 - u)


def _tone(color: np.ndarray) -> np.ndarray:
    """Khronos PBR Neutral and the sRGB curve, as in the viewer."""
    low = color.min(axis=1)
    offset = np.where(low < 0.08, low - 6.25 * low * low, 0.04)
    color = color - offset[:, None]
    peak = color.max(axis=1)
    start = 0.76
    bright = peak > start
    if bright.any():
        room = 1 - start
        level = 1 - room * room / (peak[bright] + room - start)
        kept = color[bright] * (level / peak[bright])[:, None]
        mix = 1 - 1 / (0.15 * (peak[bright] - level) + 1)
        color[bright] = kept + (level[:, None] - kept) * mix[:, None]
    color = np.clip(color, 0, 1)
    return np.where(color <= 0.0031308, color * 12.92, 1.055 * color ** (1 / 2.4) - 0.055)


def _shade(
    layer: _Layer,
    points: np.ndarray,
    normals: np.ndarray,
    colors: np.ndarray,
    camera: Camera,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pixels of a layer, their triangles and their colors."""
    pixel = np.flatnonzero(layer.triangle >= 0)
    triangle = layer.triangle[pixel]
    u, v = _Shares(points).at(triangle, pixel % layer.width, pixel // layer.width)
    u, v = u.astype(np.float32), v.astype(np.float32)
    normals, colors = normals.astype(np.float32), colors.astype(np.float32)
    normal = (
        normals[triangle, 0] * (1 - u - v)[:, None]
        + normals[triangle, 1] * u[:, None]
        + normals[triangle, 2] * v[:, None]
    )
    normal = _unit(normal)
    # Both sides of a surface are drawn; light the one that is seen.
    right, top, back, up = np.float32([camera.right, camera.top, camera.back, camera.up])
    facing = normal @ back
    normal = np.where(facing[:, None] < 0, -normal, normal)
    # A soft grey room with a bright panel overhead.
    light = 0.4 + 0.36 * (normal @ up + 1) / 2 + 0.1 * np.abs(facing)
    for place, strength in _LIGHTS:
        direction = _unit(np.float32(place)) @ np.stack([right, top, back])
        light += strength * np.maximum(normal @ direction, 0)
    return pixel, triangle, _tone(colors[triangle] * light[:, None])


def _contact_shade(near: np.ndarray, scale: float) -> np.ndarray:
    """Darkens corners and gaps: places that lie deeper than what surrounds them."""
    height, width = near.shape
    filled = near > 0
    depth = np.divide(1.0, near, out=np.zeros_like(near), where=filled)
    shade = np.zeros((height, width), dtype=np.float32)
    for radius in (width / 160, width / 50):
        blur = ImageFilter.GaussianBlur(radius)

        def soft(values: np.ndarray, blur: ImageFilter.GaussianBlur = blur) -> np.ndarray:
            low, high = float(values.min()), float(values.max())
            span = (high - low) or 1.0
            picture = Image.fromarray(((values - low) / span * 255).astype(np.uint8))
            return np.asarray(picture.filter(blur), dtype=np.float32) / 255 * span + low

        # The background must not count as near or far, so it takes the depth of the pixel.
        reach = scale * radius / width
        weight = soft(filled.astype(np.float32))
        low = depth[filled].min() if filled.any() else 0
        mean = soft(np.where(filled, depth - low, 0)) / np.maximum(weight, 1e-3) + low
        deeper = np.clip((depth - mean) / max(reach * 4, 1e-12) - 0.4, 0, 1)
        shade += np.where(filled, deeper * 0.16, 0)
    return shade


def _enlarged(picture: np.ndarray) -> np.ndarray:
    return picture.repeat(SUPERSAMPLING, axis=0).repeat(SUPERSAMPLING, axis=1)


def _shadow(corners: np.ndarray, camera: Camera) -> tuple[np.ndarray, np.ndarray, float, float]:
    """A soft shadow on the ground, seen from above: its picture, middle, size and height."""
    points = corners.reshape(-1, 3)
    low, high = points.min(axis=0), points.max(axis=0)
    diagonal = float(np.linalg.norm(high - low))
    middle = (low + high) / 2
    heights = points @ camera.up
    floor = float(heights.min()) - diagonal * 0.002
    # Any two directions along the ground will do.
    along = np.cross(camera.up, camera.back)
    along /= np.linalg.norm(along)
    axes = np.stack([along, np.cross(camera.up, along)])
    flat = (points - middle) @ axes.T
    extent = float(np.abs(flat).max()) * 2 + diagonal * 0.5
    grid = np.empty((len(points), 3))
    grid[:, :2] = (flat / extent + 0.5) * _SHADOW_GRID
    # Darkest where the model touches the ground, fading out with height.
    grid[:, 2] = np.clip(1 - (heights - floor) / (diagonal * 0.35), 1e-3, 1)
    layer = _Layer(_SHADOW_GRID, _SHADOW_GRID)
    layer.draw(grid.reshape(-1, 3, 3))
    dark = (layer.near**2 * 255).astype(np.uint8).reshape(_SHADOW_GRID, _SHADOW_GRID)
    soft = Image.fromarray(dark).filter(ImageFilter.GaussianBlur(_SHADOW_GRID / 42))
    # Finer than the pixels of the finished picture, so that no steps are seen.
    soft = soft.resize((_SHADOW_PICTURE, _SHADOW_PICTURE), Image.Resampling.BICUBIC)
    picture = np.asarray(soft, dtype=np.float32) / 255 * _SHADOW_STRENGTH
    return picture, np.stack([*axes, middle]), extent, floor


def _ground_shadow(
    corners: np.ndarray, camera: Camera, eye: np.ndarray, focal: float, size: tuple[int, int]
) -> np.ndarray:
    """How dark the ground is at each pixel of the finished picture."""
    width, height = size
    shadow, frame, extent, floor = _shadow(corners, camera)
    row, column = np.mgrid[0:height, 0:width] * SUPERSAMPLING + SUPERSAMPLING / 2
    ray = (
        ((column - width * SUPERSAMPLING / 2) / focal)[..., None] * camera.right
        + ((height * SUPERSAMPLING / 2 - row) / focal)[..., None] * camera.top
        - camera.back
    )
    fall = ray @ camera.up
    down = fall < -1e-6
    way = np.divide(floor - eye @ camera.up, fall, out=np.zeros_like(fall), where=down)
    ground = ((eye - frame[2]) @ frame[:2].T + (ray @ frame[:2].T) * way[..., None]) / extent
    cell = np.floor((ground + 0.5) * _SHADOW_PICTURE).astype(np.int64)
    hit = down & (way > 0) & (cell >= 0).all(axis=-1) & (cell < _SHADOW_PICTURE).all(axis=-1)
    result = np.zeros((height, width), dtype=np.float32)
    result[hit] = shadow[cell[hit, 1], cell[hit, 0]]
    return result


def _fit(points: np.ndarray, camera: Camera, aspect: float, margin: float):
    """Where the camera looks, and from how far, so that the model fills the picture."""
    x, y, z = points @ camera.right, points @ camera.top, points @ camera.back
    tangent = np.tan(np.radians(FIELD_OF_VIEW / 2)) / margin
    middle_x, middle_y = (x.min() + x.max()) / 2, (y.min() + y.max()) / 2
    middle_z = (z.min() + z.max()) / 2
    distance = 1.0
    for _ in range(6):
        wide = np.maximum(np.abs(x - middle_x) / aspect, np.abs(y - middle_y)) / tangent
        distance = float((z - middle_z + wide).max())
        distance = max(distance, float((z - middle_z).max()) * 1.05, 1e-9)
        depth = distance - (z - middle_z)
        across, upward = (x - middle_x) / depth, (y - middle_y) / depth
        # Nearer parts look larger, so the middle of the picture is not that of the model.
        middle_x += (across.min() + across.max()) / 2 * distance
        middle_y += (upward.min() + upward.max()) / 2 * distance
    return np.array([middle_x, middle_y, middle_z]), distance


def _draw_edges(layer: _Layer, segments: np.ndarray, reach: float) -> np.ndarray:
    """Pixels of the edges that are not behind a surface."""
    marked = np.zeros(layer.width * layer.height, dtype=bool)
    near = Image.fromarray(layer.near.reshape(layer.height, layer.width))
    # A line lies on the border of its faces, so any surface next to it may be its own.
    behind = np.asarray(near.filter(ImageFilter.MinFilter(3))).reshape(-1)
    span = np.abs(segments[:, 1, :2] - segments[:, 0, :2]).max(axis=1)
    counts = np.ceil(np.minimum(span, 4 * layer.width)).astype(np.int64) + 1
    for batch in _batches(counts):
        steps = counts[batch]
        segment = np.repeat(np.arange(batch.start, batch.stop), steps)
        share = (_ranks(steps) / np.repeat(np.maximum(steps - 1, 1), steps))[:, None]
        point = segments[segment, 0] * (1 - share) + segments[segment, 1] * share
        column, row = np.floor(point[:, 0]).astype(int), np.floor(point[:, 1]).astype(int)
        inside = (column >= 0) & (column < layer.width) & (row >= 0) & (row < layer.height)
        pixel = row[inside] * layer.width + column[inside]
        seen = point[inside, 2] * (1 + reach) >= behind[pixel]
        marked[pixel[seen]] = True
    picture = marked.reshape(layer.height, layer.width)
    # Two pixels here are one in the finished picture.
    thick = picture.copy()
    thick[1:] |= picture[:-1]
    thick[:, 1:] |= picture[:, :-1]
    return thick.reshape(-1)


def render(
    surfaces: list[Surface], camera: Camera, size: tuple[int, int], *, margin: float = 1.1
) -> Image.Image:
    """The parts on a transparent background, with a soft shadow on the ground."""
    width, height = size[0] * SUPERSAMPLING, size[1] * SUPERSAMPLING
    corners = np.concatenate([part.corners for part in surfaces])
    target, distance = _fit(corners.reshape(-1, 3), camera, width / height, margin)
    axes = np.stack([camera.right, camera.top, camera.back])
    focal = height / 2 / np.tan(np.radians(FIELD_OF_VIEW / 2))

    def project(points: np.ndarray) -> np.ndarray:
        seen = points @ axes.T - target
        near = 1 / np.maximum(distance - seen[..., 2], distance * 1e-6)
        return np.stack(
            [
                width / 2 + seen[..., 0] * near * focal,
                height / 2 - seen[..., 1] * near * focal,
                # In units of the distance, to use the whole range of the numbers.
                near * distance,
            ],
            axis=-1,
        )

    counts = [len(part.corners) for part in surfaces]
    points = project(corners)
    normals = np.concatenate([part.normals for part in surfaces])
    colors = np.concatenate(
        [np.broadcast_to(part.color, (len(part.corners), 3)) for part in surfaces]
    )
    opacity = np.repeat([part.opacity for part in surfaces], counts)

    solid = _Layer(width, height)
    opaque = np.flatnonzero(opacity >= 0.99)
    solid.draw(points[opaque])
    picture = np.zeros((width * height, 4), dtype=np.float32)

    ground = _ground_shadow(corners, camera, (target + [0, 0, distance]) @ axes, focal, size)
    picture[:, 3] = _enlarged(ground).reshape(-1)

    if len(opaque):
        pixel, _, color = _shade(solid, points[opaque], normals[opaque], colors[opaque], camera)
        diagonal = float(np.linalg.norm(np.ptp(corners.reshape(-1, 3), axis=0)))
        near = solid.near.reshape(height, width)[::SUPERSAMPLING, ::SUPERSAMPLING]
        shade = _enlarged(_contact_shade(near, diagonal / distance)).reshape(-1)
        picture[pixel, :3] = color * (1 - shade[pixel, None])
        picture[pixel, 3] = 1

    clear = np.flatnonzero(opacity < 0.99)
    if len(clear):
        glass = _Layer(width, height)
        glass.draw(points[clear], behind=solid.near)
        pixel, triangle, color = _shade(glass, points[clear], normals[clear], colors[clear], camera)
        share = opacity[clear][triangle][:, None].astype(np.float32)
        # Colors are kept multiplied with their opacity, so that layers and pixels can be mixed.
        picture[pixel, :3] = color * share + picture[pixel, :3] * (1 - share)
        picture[pixel, 3:] = share + picture[pixel, 3:] * (1 - share)

    edges = [part.edges for part in surfaces if len(part.edges)]
    if edges:
        marked = _draw_edges(solid, project(np.concatenate(edges)), 4e-4)
        picture[marked, :3] = _EDGE_COLOR * _EDGE_OPACITY + picture[marked, :3] * (
            1 - _EDGE_OPACITY
        )
        picture[marked, 3] = _EDGE_OPACITY + picture[marked, 3] * (1 - _EDGE_OPACITY)

    step = SUPERSAMPLING
    small = picture.reshape(size[1], step, size[0], step, 4).mean(axis=(1, 3))
    alpha = small[:, :, 3:]
    small[:, :, :3] = np.divide(
        small[:, :, :3], alpha, out=np.zeros_like(small[:, :, :3]), where=alpha > 0
    )
    return Image.fromarray(np.rint(np.clip(small, 0, 1) * 255).astype(np.uint8), "RGBA")
