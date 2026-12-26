import json
import struct
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial
from types import SimpleNamespace

import numpy as np
import pytest
from modelryx.api import previews
from modelryx.services import glb_thumbnail
from modelryx.services.glb_thumbnail import render_glb_thumbnail, up_axis
from modelryx.services.software_render import creased_normals, sharp_edges
from PIL import Image

CUBE = [(x, y, z) for z in (-1, 1) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
CUBE_FACES = [
    *(0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6, 0, 4, 5, 0, 5, 1),
    *(3, 2, 6, 3, 6, 7, 1, 5, 6, 1, 6, 2, 0, 3, 7, 0, 7, 4),
]
RED, BLUE = "#C02020", "#2020C0"


def _write_glb(path, nodes, points=CUBE, faces=CUBE_FACES):
    geometry = np.asarray(points, dtype="<f4").tobytes()
    indices = np.asarray(faces, dtype="<u4").tobytes()
    document = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(geometry) + len(indices)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(geometry)},
            {"buffer": 0, "byteOffset": len(geometry), "byteLength": len(indices)},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(points),
                "type": "VEC3",
                "min": [-1, -1, -1],
                "max": [1, 1, 1],
            },
            {
                "bufferView": 1,
                "componentType": 5125,
                "count": len(faces),
                "type": "SCALAR",
            },
        ],
        "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [0.3, 0.6, 0.9, 1]}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "nodes": nodes,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "scene": 0,
    }
    json_chunk = json.dumps(document).encode("utf-8")
    json_chunk += b" " * (-len(json_chunk) % 4)
    binary_chunk = geometry + indices
    binary_chunk += b"\x00" * (-len(binary_chunk) % 4)
    content = (
        struct.pack("<I4s", len(json_chunk), b"JSON")
        + json_chunk
        + struct.pack("<I4s", len(binary_chunk), b"BIN\x00")
        + binary_chunk
    )
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(content)) + content)
    return path


def _cube(name, color=None, *, edges=None, display=None, **place):
    metadata = {"partId": name, "occurrenceId": name}
    metadata["display"] = {**({"color": color} if color else {}), **(display or {})}
    if edges is not None:
        metadata["edgeSegments"] = edges
    return {"mesh": 0, "extras": {"modelryx": metadata}, **place}


def _render(tmp_path, nodes, **options):
    output = tmp_path / "revision-thumbnail.png"
    glb = _write_glb(tmp_path / "model.glb", nodes)
    render_glb_thumbnail(glb, output, size=(320, 200), **options)
    with Image.open(output) as image:
        assert (image.format, image.mode, image.size) == ("PNG", "RGBA", (320, 200))
        return np.asarray(image).astype(int)


def _count(picture, channel):
    """Solid pixels in which this color is by far the strongest."""
    others = np.delete(picture[:, :, :3], channel, axis=2).max(axis=2)
    return int(((picture[:, :, channel] > 2 * others + 30) & (picture[:, :, 3] == 255)).sum())


def test_shows_a_placed_part_in_its_color_on_a_transparent_background(tmp_path):
    nodes = [_cube("body-1", "#202020", translation=[3, 4, 5])]
    picture = _render(tmp_path, nodes)
    assert picture[0, 0, 3] == 0
    assert picture[100, 160, 3] == 255 and picture[100, 160, :3].max() < 70

    # The structure wins over the file.
    preview = tmp_path / "model-preview.json"
    item = {"name": "Body", "nodeType": "body", "occurrenceId": "body-1"}
    preview.write_text(
        json.dumps({"items": [{**item, "display": {"color": RED}}]}), encoding="utf-8"
    )
    assert _count(_render(tmp_path, nodes, preview_path=preview), 0) > 5_000


def test_a_near_face_hides_what_is_behind_it(tmp_path):
    # The middle of the small part is nearer to the camera than those of the long triangles that
    # cover it. Sorting whole triangles drew it on top.
    plate = _cube("plate", RED, scale=[50, 50, 0.5])
    below = _cube("below", BLUE, scale=[4, 4, 0.5], translation=[42, -42, -1.2])
    picture = _render(tmp_path, [below, plate])
    assert _count(picture, 0) > 5_000
    assert _count(picture, 2) == 0
    above = _cube("above", BLUE, scale=[4, 4, 0.5], translation=[-42, 42, 1.2])
    assert _count(_render(tmp_path, [above, plate]), 2) > 20


def test_draws_the_edges_of_the_cad_system(tmp_path):
    def dark(edges):
        picture = _render(tmp_path, [_cube("a", "#E0E0E0", edges=edges)])
        return int((picture[:, :, :3].max(axis=2)[picture[:, :, 3] == 255] < 110).sum())

    across_the_top = [-1, 0, 1, 1, 0, 1]
    under_the_bottom = [-0.5, 0, -1, 0.5, 0, -1]
    assert dark(across_the_top) > 30
    assert dark(under_the_bottom) == 0
    # Without a list, the edges between faces are drawn.
    assert dark(None) > 150
    assert dark([1, 2, 3]) == dark(None)


def test_hidden_and_see_through_parts(tmp_path):
    inside = _cube("inside", BLUE, scale=[0.5, 0.5, 0.5])

    def shell(display):
        return _render(tmp_path, [_cube("shell", RED, display=display), inside])

    assert _count(shell({}), 2) == 0
    assert _count(shell({"visible": False}), 2) > 5_000
    red, green, blue, _ = shell({"opacity": 0.3})[100, 160]
    assert blue > red > green
    # A model with everything hidden still has an image.
    hidden = _cube("a", RED, display={"visible": False})
    assert _count(_render(tmp_path, [hidden]), 0) > 5_000


def test_a_very_large_model_keeps_its_largest_parts(tmp_path):
    small = _cube("small", BLUE, scale=[0.3, 0.3, 0.3], translation=[0, 0, 1.5])
    nodes = [small, _cube("large", RED)]
    assert _count(_render(tmp_path, nodes), 2) > 100
    picture = _render(tmp_path, nodes, max_triangles=20)
    assert _count(picture, 2) == 0 and _count(picture, 0) > 5_000


def _ball(rings):
    """A ball of radius 1 with 4 x rings x rings triangles."""
    down, around = np.meshgrid(
        np.linspace(0, np.pi, rings + 1), np.linspace(0, 2 * np.pi, 2 * rings + 1), indexing="ij"
    )
    points = np.stack(
        [np.sin(down) * np.cos(around), np.sin(down) * np.sin(around), np.cos(down)], axis=-1
    ).reshape(-1, 3)
    at = np.arange(len(points)).reshape(down.shape)
    a, b, c, d = at[:-1, :-1], at[1:, :-1], at[1:, 1:], at[:-1, 1:]
    faces = np.stack([a, b, c, a, c, d], axis=-1).reshape(-1)
    return points, faces


def test_a_part_with_too_many_triangles_is_simplified(monkeypatch, tmp_path):
    drawn = []
    render = glb_thumbnail.render

    def count(surfaces, *args):
        drawn.append(sum(len(surface.corners) for surface in surfaces))
        return render(surfaces, *args)

    monkeypatch.setattr(glb_thumbnail, "render", count)
    points, faces = _ball(150)
    source, output = tmp_path / "ball.glb", tmp_path / "ball.png"

    def picture(nodes, **options):
        _write_glb(source, nodes, points, faces)
        render_glb_thumbnail(source, output, size=(320, 200), **options)
        with Image.open(output) as image:
            return np.asarray(image).astype(int)

    # All its edges are smooth, so a line in the picture would come from the simplification.
    full = picture([_cube("ball", RED)])
    simple = picture([_cube("ball", RED)], max_triangles=30_000)
    assert drawn[0] == 90_000 and 10_000 < drawn[1] <= 30_000
    assert np.abs(full - simple).mean() < 1.5
    assert _count(simple, 0) > 0.98 * _count(full, 0) > 5_000

    # It leaves room for others, and a second one of the same shape is drawn as well.
    pair = [_cube("a", RED), _cube("b", BLUE, translation=[2.5, 0, 0])]
    both = picture(pair, max_triangles=30_000)
    assert drawn[2] <= 30_000
    assert _count(both, 0) > 2_000 and _count(both, 2) > 2_000


def test_one_image_is_drawn_at_a_time(monkeypatch, tmp_path):
    running, most = [], []

    def draw(*_args, **_options):
        running.append(1)
        most.append(len(running))
        time.sleep(0.05)
        running.pop()

    monkeypatch.setattr(glb_thumbnail, "_draw", draw)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: render_glb_thumbnail(tmp_path, tmp_path), range(4)))
    assert most == [1, 1, 1, 1]


@pytest.mark.parametrize(
    ("cad_system", "up"),
    [("inventor", "y"), ("Solid Works", "y"), ("autocad", "z"), ("solidedge", "z"), (None, "z")],
)
def test_up_axis_is_that_of_the_3d_preview(cad_system, up):
    assert up_axis(cad_system) == up


@pytest.mark.parametrize(("up", "above"), [("z", [0, 0, 2]), ("y", [0, 2, 0])])
def test_the_top_of_the_model_is_up(tmp_path, up, above):
    nodes = [_cube("low", RED), _cube("high", BLUE, translation=above)]
    picture = _render(tmp_path, nodes, up=up)
    assert _count(picture[:60], 2) > 500 and _count(picture[:60], 0) == 0
    assert _count(picture[150:], 2) == 0 and _count(picture[150:], 0) > 200


def test_normals_are_smooth_on_a_curve_and_sharp_at_an_edge():
    cube = np.array(CUBE, dtype=float)[np.array(CUBE_FACES).reshape(-1, 3)]
    assert np.allclose(np.sort(np.abs(creased_normals(cube)), axis=-1), [0, 0, 1])
    assert len(sharp_edges(cube)) == 12

    turn = np.linspace(0, 2 * np.pi, 25)
    ring = np.stack([np.cos(turn), np.sin(turn)], axis=1)
    wall = []
    for a, b in zip(ring[:-1], ring[1:], strict=True):
        low_a, low_b, high_a, high_b = (*a, 0), (*b, 0), (*a, 1), (*b, 1)
        wall += [(low_a, low_b, high_b), (low_a, high_b, high_a)]
    wall = np.array(wall)
    assert np.allclose(creased_normals(wall), wall * [1, 1, 0], atol=1e-6)
    # Only the two open rims.
    assert len(sharp_edges(wall)) == 48


def test_thumbnail_is_served_separately_from_2d_representations(monkeypatch, tmp_path):
    revision_id = uuid.uuid4()
    thumbnail_id = uuid.uuid4()
    files = [
        SimpleNamespace(
            id=thumbnail_id,
            artifact_id=None,
            kind="IMAGE",
            mime_type="image/png",
            original_filename="revision-thumbnail.png",
            storage_key="thumbnail.png",
        )
    ]
    (tmp_path / "thumbnail.png").write_bytes(b"PNG fixture")
    monkeypatch.setattr(previews, "current_artifact_files", lambda *_args, **_kwargs: files)
    # Authorization is covered by test_project_access; this unit test uses a fake session.
    monkeypatch.setattr(previews, "require_readable_revision", lambda *_args: None)
    db = SimpleNamespace(get=lambda *_args: SimpleNamespace(id=revision_id))
    settings = SimpleNamespace(storage_root=tmp_path)

    image = previews.revision_preview_thumbnail(revision_id, db, None, settings)
    assert image.path == tmp_path / "thumbnail.png"
    assert previews.revision_preview_representations(revision_id, db, None, settings) == []


def test_existing_thumbnail_uses_current_model_display_colors(monkeypatch, tmp_path):
    revision_id = uuid.uuid4()
    (tmp_path / "model.glb").write_bytes(b"managed model")
    (tmp_path / "model-preview.json").write_text("{}", encoding="utf-8")
    files = [
        SimpleNamespace(
            kind="GLB", original_filename="model.glb", storage_key="model.glb", sha256="model-hash"
        ),
        SimpleNamespace(
            kind="METADATA",
            original_filename="model-preview.json",
            storage_key="model-preview.json",
            sha256="preview-hash",
        ),
        SimpleNamespace(
            kind="IMAGE", original_filename="revision-thumbnail.png", storage_key="thumbnail.png"
        ),
    ]
    monkeypatch.setattr(previews, "current_artifact_files", lambda *_args, **_kwargs: files)
    # Authorization is covered by test_project_access; this unit test uses a fake session.
    monkeypatch.setattr(
        previews, "require_readable_revision", lambda *_args: SimpleNamespace(cad_system="Inventor")
    )
    drawn = []

    def draw(*args):
        drawn.append(args[-1])
        return b"corrected png"

    monkeypatch.setattr(previews, "_display_thumbnail", draw)
    db = SimpleNamespace(get=lambda *_args: SimpleNamespace(id=revision_id))

    response = previews.revision_preview_thumbnail(
        revision_id, db, None, SimpleNamespace(storage_root=tmp_path)
    )

    assert response.body == b"corrected png"
    assert response.media_type == "image/png"
    # Y is up in Inventor.
    assert drawn == ["y"]


def test_the_same_image_is_drawn_once(monkeypatch, tmp_path):
    drawn = []

    def draw(_model, output, **options):
        drawn.append(options["up"])
        output.write_bytes(options["up"].encode())

    monkeypatch.setattr(previews, "render_glb_thumbnail", draw)
    monkeypatch.setattr(previews, "_DISPLAY_THUMBNAILS", OrderedDict())
    storage = SimpleNamespace(local_file=lambda key: nullcontext(tmp_path / key))
    ask = partial(previews._display_thumbnail, storage, "model", "sha-1", "metadata", "sha-2")
    assert [ask("z"), ask("z"), ask("y")] == [b"z", b"z", b"y"]
    assert drawn == ["z", "y"]
