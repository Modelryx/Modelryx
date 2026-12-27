#!/usr/bin/env python3
"""Export the model that the preview shows as one STEP file, with names and assembly structure."""

# FreeCAD must initialize before stdlib imports in its bundled Python runtime.
# ruff: noqa: I001

from __future__ import annotations

import FreeCAD  # type: ignore
import Import  # type: ignore

import sys
from pathlib import Path
from typing import Any

from assembly_suppression import native_suppression
from document_health import recompute_for_extraction
from fcstd_to_modelryx_glb import TESSELLATION_PROFILES, ModelryxExporter, has_shape, is_group
from modelryx_freecad_shared import close_document_safely
from worker_io import check_native_document_size


def hide_what_the_preview_omits(document: Any, exporter: ModelryxExporter) -> None:
    """Transfer the saved visibility and the suppression to what FreeCAD's exporter reads."""
    for obj in document.Objects:
        if obj.TypeId == "App::LinkElement":
            continue  # Its array decides, below.
        if "Visibility" in obj.PropertiesList:
            obj.Visibility = (
                exporter.object_visible(obj) and native_suppression(obj)[0] is not True
            )
    for obj in document.Objects:
        if obj.TypeId == "App::Link" and obj.ElementCount:
            for index, element in enumerate(obj.ElementList):
                if native_suppression(element)[0] is True:
                    obj.setElementVisible(str(index), False)


def export_step(source: Path, output: Path) -> bool:
    """Write the STEP file; return whether the document has shapes to export."""
    check_native_document_size(source)
    # In memory only. FreeCAD exports hidden objects by default.
    FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/Import").SetBool(
        "ExportHiddenObject", False
    )
    document = FreeCAD.openDocument(str(source))
    try:
        recompute_for_extraction(document)
        profile = TESSELLATION_PROFILES["standard"]
        exporter = ModelryxExporter(
            document,
            profile["linear_deflection"],
            profile["angular_deflection"],
            {},
            metadata_only=True,
        )
        roots = list(exporter.root_objects())
        hide_what_the_preview_omits(document, exporter)
        shown = [
            obj for obj in roots
            if (is_group(obj) or has_shape(obj)) and getattr(obj, "Visibility", True)
        ]
        if shown:
            Import.export(shown, str(output))
        return output.is_file()
    finally:
        close_document_safely(document, FreeCAD)


if __name__ == "__main__":
    export_step(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
