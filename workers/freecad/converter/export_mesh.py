#!/usr/bin/env python3
"""Export the solids of a part as STL and 3MF files for 3D printing."""

# FreeCAD must initialize before stdlib imports in its bundled Python runtime.
# ruff: noqa: I001

from __future__ import annotations

import FreeCAD  # type: ignore
import Mesh  # type: ignore
import MeshPart  # type: ignore
import Part  # type: ignore

import math
import sys
import tempfile
from pathlib import Path

from export_step import export_step
from fcstd_to_modelryx_glb import TESSELLATION_PROFILES

# Finer than the preview, because the facets of a print can be seen and felt.
PROFILE = TESSELLATION_PROFILES["fine"]
MAX_TRIANGLES = 5_000_000


def export_mesh(source: Path, outputs: list[Path]) -> bool:
    """Write the same solids to each output; return whether the document has any.

    The solids come from the STEP file, so a print has the same shapes and positions. Surfaces and
    wires have no volume and cannot be printed.
    """
    with tempfile.TemporaryDirectory(dir=outputs[0].parent) as directory:
        step = Path(directory) / "model.step"
        if not export_step(source, step):
            return False
        solids = Part.read(str(step)).Solids
    if not solids:
        return False
    document = FreeCAD.newDocument("Print", hidden=True, temp=True)
    try:
        meshes = []
        triangles = 0
        for solid in solids:
            mesh = MeshPart.meshFromShape(
                Shape=solid,
                LinearDeflection=PROFILE["linear_deflection"],
                AngularDeflection=math.radians(PROFILE["angular_deflection"]),
                Relative=False,
            )
            triangles += mesh.CountFacets
            if triangles > MAX_TRIANGLES:
                raise ValueError(f"The part needs more than {MAX_TRIANGLES:,} triangles")
            if not mesh.isSolid():
                raise ValueError("The surface of the part could not be closed for 3D printing")
            item = document.addObject("Mesh::Feature", "Solid")
            item.Mesh = mesh
            meshes.append(item)
        for output in outputs:
            Mesh.export(meshes, str(output))
        return True
    finally:
        FreeCAD.closeDocument(document.Name)


if __name__ == "__main__":
    export_mesh(
        Path(sys.argv[1]).resolve(), [Path(value).resolve() for value in sys.argv[2:]]
    )
