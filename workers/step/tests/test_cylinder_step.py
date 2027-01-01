"""Check STEP metadata against analytic solids generated in memory."""

import math

import pytest
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCC.Core.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCC.Core.IFSelect import IFSelect_RetDone
from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer

from converter.step_metadata import extract_part_metadata


@pytest.mark.parametrize("radius,height,x,z", [(2.5, 8, 0, 0), (7, 3.5, -12, 4), (1, 100, 6, -25)])
def test_cylinder_metadata_after_step_round_trip(tmp_path, radius, height, x, z):
    axis = gp_Ax2(gp_Pnt(x, 0, z), gp_Dir(0, 0, 1))
    shape = BRepPrimAPI_MakeCylinder(axis, radius, height).Shape()
    path = tmp_path / "cylinder.step"
    writer = STEPControl_Writer()
    assert writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
    assert writer.Write(str(path)) == IFSelect_RetDone
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    assert reader.TransferRoots() == 1

    geometry = extract_part_metadata(reader.OneShape(), path.name)["geometry"]
    assert geometry["topology"]["solid_count"] == 1
    assert geometry["volume_mm3"] == pytest.approx(math.pi * radius**2 * height, abs=1e-6)
    assert geometry["surface_area_mm2"] == pytest.approx(2 * math.pi * radius * (height + radius), abs=1e-6)
    assert geometry["center"] == pytest.approx({"x_mm": x, "y_mm": 0, "z_mm": z + height / 2}, abs=1e-6)
