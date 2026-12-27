#!/usr/bin/env python3
"""Switch a private copy of a document to another configuration before it is converted."""

# FreeCAD must initialize before stdlib imports in its bundled Python runtime.
# ruff: noqa: I001

from __future__ import annotations

import FreeCAD  # type: ignore

import shutil
import sys
import tempfile
from pathlib import Path

from create_drawing import redraw, take_down_drawing
from display_data import carry_display_data
from document_health import check_document_object_limit
from execute_cad_plan import broken_features_message, feature_errors, solid_bodies
from model_states import apply_model_state, model_states
from modelryx_freecad_shared import close_document_safely
from worker_io import check_native_document_size


def apply_configuration(path: Path, name: str) -> bool:
    """Change the file in place, so that links to and from it stay valid."""
    check_native_document_size(path)
    document = FreeCAD.openDocument(str(path))
    try:
        check_document_object_limit(document)
        broken_before = {error["object"] for error in feature_errors(document)}
        bodies_before = solid_bodies(document)
        names_before = {obj.Name for obj in document.Objects}
        if not apply_model_state(document, name):
            return False
        drawing = take_down_drawing(document)
        document.recompute()
        if model_states(document)[1] != name:
            raise ValueError(f"FreeCAD did not keep the configuration '{name}'")
        broken = [
            error for error in feature_errors(document) if error["object"] not in broken_before
        ]
        if broken:
            raise ValueError(broken_features_message(document, broken))
        bodies = solid_bodies(document)
        emptied = [label for key, label in bodies_before.items() if key not in bodies]
        if emptied:
            raise ValueError(
                f"The configuration '{name}' leaves these bodies without a solid: "
                + ", ".join(emptied)
            )
        shown = {}
        if drawing is not None:
            redraw(document, drawing)
            shown = {
                obj.Name: None for obj in document.Objects
                if obj.TypeId.startswith("TechDraw::")
                and (obj.Name in drawing.names or obj.Name not in names_before)
            }
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / path.name
            shutil.copyfile(path, original)
            document.save()
            close_document_safely(document, FreeCAD)
            document = None
            carry_display_data(
                original, path, created=shown, removed=drawing.names if drawing else ()
            )
        return True
    finally:
        if document is not None:
            close_document_safely(document, FreeCAD)


if __name__ == "__main__":
    apply_configuration(Path(sys.argv[1]).resolve(), sys.argv[2])
