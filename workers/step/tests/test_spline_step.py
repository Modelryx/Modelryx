"""Check preview sampling on a synthetic B-spline edge."""

import math
import sys
from pathlib import Path

import pytest
from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCC.Core.GeomAPI import GeomAPI_PointsToBSpline
from OCC.Core.gp import gp_Pnt
from OCC.Core.TColgp import TColgp_Array1OfPnt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

from step_to_glb import StepToGlbConverter  # noqa: E402


@pytest.mark.parametrize("quality", [0.05, 0.1, 0.2, 0.5])
def test_spline_preview_preserves_endpoints_and_curvature(quality):
    points = TColgp_Array1OfPnt(1, 4)
    for i, y in enumerate((0, 8, -5, 0), 1):
        points.SetValue(i, gp_Pnt(5 * i, y, 2))
    curve = GeomAPI_PointsToBSpline(points).Curve()
    edge = BRepBuilderAPI_MakeEdge(curve).Edge()
    converter = StepToGlbConverter(tessellation_quality=quality)
    assert converter.tessellation_quality == max(quality, 0.1)
    samples = converter.discretize_edge(edge)

    assert samples[0] == pytest.approx((5, 0, 2))
    assert samples[-1] == pytest.approx((20, 0, 2))
    assert max(p[1] for p in samples) > 7 and min(p[1] for p in samples) < -4
    assert all(p[2] == pytest.approx(2) for p in samples)
    assert all(0 < math.dist(a, b) <= 4 * converter.tessellation_quality + 1e-6 for a, b in zip(samples, samples[1:]))
