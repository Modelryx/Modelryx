import json
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

from component_bundle_to_glb import (  # noqa: E402
    component_color,
    component_transform,
    main,
    step_file_color,
)


class ComponentEdgeTests(unittest.TestCase):

    def convert(self, edges):
        """The extras of the node of one STL component, whose edges are in the manifest."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {
                "components": [{"occurrenceId": "a", "partId": "a", "file": "a.stl", "translation": [5, 0, 0]}],
                **({} if edges is None else {"edges": edges}),
            }
            with zipfile.ZipFile(root / "components.zip", "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr(
                    "a.stl",
                    "solid a\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
                    "endloop\nendfacet\nendsolid a\n",
                )
            output = root / "preview.glb"
            with patch.object(sys, "argv", ["x", str(root / "components.zip"), "-o", str(output)]):
                main()
            data = output.read_bytes()
            document = json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])
            return next(node for node in document["nodes"] if node.get("name") == "a")["extras"]["modelryx"]

    def test_an_stl_component_gets_the_edges_of_the_manifest(self):
        line = [0, 0, 0, 1, 0, 0]
        self.assertEqual(self.convert({"a.stl": line})["edgeSegments"], line)

    def test_without_valid_edges_the_viewer_finds_them_itself(self):
        for edges in (None, {}, [], {"b.stl": [0] * 6}, {"a.stl": [0] * 5}, {"a.stl": []},
                      {"a.stl": [0, 0, 0, 0, 0, "1"]}, {"a.stl": [0, 0, 0, 0, 0, float("nan")]}):
            self.assertNotIn("edgeSegments", self.convert(edges), edges)


class ComponentColorTests(unittest.TestCase):

    def test_bundle_preserves_occurrence_ids_in_glb_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            geometry = root / "component.stl"
            geometry.write_text(
                "solid component\n"
                "facet normal 0 0 1\nouter loop\n"
                "vertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
                "endloop\nendfacet\nendsolid component\n",
                encoding="ascii",
            )
            manifest = {
                "components": [
                    {
                        "occurrenceId": "frame/beam:1",
                        "partId": "beam",
                        "file": geometry.name,
                        "translation": [0, 0, 0],
                    },
                    {
                        "occurrenceId": "frame/beam:2",
                        "partId": "beam",
                        "file": geometry.name,
                        "translation": [25, 0, 0],
                    },
                    {
                        "occurrenceId": "frame/beam:3",
                        "partId": "beam",
                        "file": geometry.name,
                        "translation": [50, 0, 0],
                        "color": [1, 0, 0],
                    },
                ]
            }
            bundle = root / "components.zip"
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.write(geometry, geometry.name)
            output = root / "preview.glb"

            with patch.object(sys, "argv", ["component_bundle_to_glb", str(bundle), "-o", str(output)]):
                main()

            data = output.read_bytes()
            json_length, json_type = struct.unpack_from("<I4s", data, 12)
            self.assertEqual(json_type, b"JSON")
            document = json.loads(data[20:20 + json_length].decode("utf-8").rstrip(" \0"))
            nodes = {
                node["name"]: node
                for node in document["nodes"]
                if node.get("name", "").startswith("frame/beam:")
            }
            self.assertEqual(set(nodes), {"frame/beam:1", "frame/beam:2", "frame/beam:3"})
            for name, node in nodes.items():
                self.assertEqual(node["extras"]["modelryx"]["occurrenceId"], name)
            self.assertEqual(len(document["meshes"]), 2)
            self.assertEqual(nodes["frame/beam:1"]["mesh"], nodes["frame/beam:2"]["mesh"])
            self.assertNotEqual(nodes["frame/beam:1"]["mesh"], nodes["frame/beam:3"]["mesh"])
            self.assertEqual(nodes["frame/beam:2"]["matrix"][12], 25)
            self.assertEqual(nodes["frame/beam:3"]["matrix"][12], 50)
            colored = document["meshes"][nodes["frame/beam:3"]["mesh"]]
            self.assertIn("COLOR_0", colored["primitives"][0]["attributes"])

    def test_styled_step_preserves_source_colors_and_occurrence_override(self):
        import trimesh

        mesh = trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]],
            faces=[[0, 1, 2], [1, 3, 2]],
            process=False,
        )
        red = [255, 0, 0, 255]
        blue = [0, 0, 255, 255]
        green = [0, 255, 0, 255]
        mesh.visual.vertex_colors = [red, red, blue, blue]
        shape = object()
        edge = [0, 0, 0, 1, 0, 0]
        converter = Mock()
        converter.read_styled_step_mesh.return_value = (mesh, shape)
        converter.extract_edges.return_value = ([], [])
        converter.edge_segments.return_value = edge
        module = SimpleNamespace(StepToGlbConverter=Mock(return_value=converter))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = root / "components.zip"
            output = root / "preview.glb"
            components = [
                {"occurrenceId": "first", "file": "part.step"},
                {"occurrenceId": "second", "file": "part.step"},
                {"occurrenceId": "override", "file": "part.step", "color": [0, 1, 0]},
            ]
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"components": components}))
                archive.writestr("part.step", "ISO-10303-21;")
            with patch.dict(sys.modules, {"step_to_glb": module}), patch.object(
                sys, "argv", ["component_bundle_to_glb", str(bundle), "-o", str(output)]
            ):
                main()

            data = output.read_bytes()
            json_length = struct.unpack_from("<I", data, 12)[0]
            document = json.loads(data[20:20 + json_length])
            nodes = {node["name"]: node for node in document["nodes"]}
            self.assertEqual(nodes["first"]["mesh"], nodes["second"]["mesh"])
            self.assertNotEqual(nodes["first"]["mesh"], nodes["override"]["mesh"])
            for name in ("first", "second", "override"):
                self.assertEqual(nodes[name]["extras"]["modelryx"]["edgeSegments"], edge)

            def colors(name):
                primitive = document["meshes"][nodes[name]["mesh"]]["primitives"][0]
                accessor = document["accessors"][primitive["attributes"]["COLOR_0"]]
                self.assertEqual(accessor["componentType"], 5121)
                view = document["bufferViews"][accessor["bufferView"]]
                offset = 28 + json_length + view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
                return np.frombuffer(data, dtype=np.uint8, count=accessor["count"] * 4, offset=offset).reshape(-1, 4)

            np.testing.assert_array_equal(colors("first"), [red, red, blue, blue])
            np.testing.assert_array_equal(colors("override"), [green] * 4)

        converter.read_styled_step_mesh.assert_called_once()
        converter.read_step_file.assert_not_called()
        converter.extract_edges.assert_called_once_with(shape)

    def test_samples_long_curve_by_deflection_instead_of_parameter_span(self):
        from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
        from OCC.Core.Geom import Geom_BezierCurve
        from OCC.Core.TColgp import TColgp_Array1OfPnt
        from OCC.Core.gp import gp_Pnt
        from step_to_glb import StepToGlbConverter

        poles = TColgp_Array1OfPnt(1, 4)
        poles.SetValue(1, gp_Pnt(0, 0, 0))
        poles.SetValue(2, gp_Pnt(0, 100, 0))
        poles.SetValue(3, gp_Pnt(100, -100, 0))
        poles.SetValue(4, gp_Pnt(100, 0, 0))
        edge = BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles)).Edge()

        points = StepToGlbConverter(tessellation_quality=0.5).discretize_edge(edge)

        self.assertGreater(len(points), 3)
        self.assertEqual(points[0], [0.0, 0.0, 0.0])
        self.assertEqual(points[-1], [100.0, 0.0, 0.0])

    def test_flattens_native_edge_indices_into_segment_coordinates(self):
        from step_to_glb import StepToGlbConverter

        vertices = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0]], dtype=float)
        indices = np.array([[0, 1], [1, 2]], dtype=int)

        self.assertEqual(
            StepToGlbConverter.edge_segments(vertices, indices),
            [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0],
        )

    def test_converts_normalized_rgba_to_bytes(self):
        np.testing.assert_array_equal(
            component_color({"color": [1.0, 0.25, 0.0, 0.5]}),
            np.array([255, 64, 0, 128], dtype=np.uint8),
        )

    def test_defaults_rgb_alpha_and_clamps_values(self):
        np.testing.assert_array_equal(
            component_color({"color": [-1.0, 0.5, 2.0]}),
            np.array([0, 128, 255, 255], dtype=np.uint8),
        )

    def test_rejects_invalid_color(self):
        self.assertIsNone(component_color({"color": [1.0, "red", 0.0]}))
        self.assertIsNone(component_color({"color": [1.0, 0.0]}))

    def test_reads_most_distinctive_component_step_color(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "colored.step"
            source.write_text(
                "#1=COLOUR_RGB('',0.733333,0.733333,0.733333);\n"
                "#2=COLOUR_RGB('',0.8,0.,0.);\n",
                encoding="ascii",
            )
            np.testing.assert_array_equal(
                step_file_color(source),
                np.array([204, 0, 0, 255], dtype=np.uint8),
            )


if __name__ == "__main__":
    unittest.main()
