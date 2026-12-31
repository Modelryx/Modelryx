#!/usr/bin/env python3
"""Measure every size of a part with a configuration table, and make the files of each size."""

# FreeCAD must initialize before stdlib imports in its bundled Python runtime.
# ruff: noqa: I001

from __future__ import annotations

import FreeCAD  # type: ignore

import json
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from apply_configuration import apply_configuration
from document_integrity import (
    declared_content,
    require_completely_loaded,
    require_supported_release,
)
from export_step import export_step
from fcstd_to_modelryx_glb import extract_fcstd_part_metadata
from model_states import model_states
from modelryx_freecad_shared import close_document_safely
from worker_io import sha256_file

SCHEMA_VERSION = 1
MAX_SIZES = 100
MAX_PARAMETERS = 50
MANIFEST = "sizes.json"
_UNITS = {"Length": "mm", "Angle": "deg"}


def value_text(value: Any) -> str:
    """A table value for people, such as "100 mm"."""
    unit = getattr(getattr(value, "Unit", None), "Type", None)
    if unit is not None and unit not in _UNITS and unit:
        return str(getattr(value, "UserString", value))[:100]
    number = getattr(value, "Value", value)
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        return str(number)[:100]
    text = f"{number:.6f}".rstrip("0").rstrip(".")
    return f"{text} {_UNITS[unit]}" if unit else text


def named_cells(document: Any) -> dict[str, str]:
    """The cells with a name in all tables. Those that differ between sizes describe the size."""
    values: dict[str, str] = {}
    for sheet in document.Objects:
        if sheet.TypeId != "Spreadsheet::Sheet":
            continue
        for cell in sheet.getNonEmptyCells():
            alias = sheet.getAlias(cell)
            if not alias:
                continue
            name = alias if alias not in values else f"{sheet.Label}.{alias}"
            try:
                values[name] = value_text(sheet.get(cell))
            except (AttributeError, RuntimeError, ValueError):
                continue
    return values


def read_document(path: Path) -> tuple[list[str], str | None, dict[str, str]]:
    document = FreeCAD.openDocument(str(path))
    try:
        names, active = model_states(document)
        return names, active, named_cells(document)
    finally:
        close_document_safely(document, FreeCAD)


def reason_not_to_save(path: Path) -> str | None:
    """Why this FreeCAD cannot save the file without losing something. The sizes are still shown."""
    try:
        declared = declared_content(path)
        require_supported_release(
            declared, ".".join(str(value) for value in FreeCAD.Version()[:3])
        )
        document = FreeCAD.openDocument(str(path))
        try:
            require_completely_loaded(declared, document)
        finally:
            close_document_safely(document, FreeCAD)
    except ValueError as error:
        return str(error)[:500]
    return None


def file_stem(name: str, taken: set[str]) -> str:
    """The size as a file name that every system accepts."""
    stem = re.sub(r"[^\w.+-]+", "_", name).strip("._")[:80] or "size"
    result, number = stem, 1
    while result.casefold() in taken:
        number += 1
        result = f"{stem}-{number}"
    taken.add(result.casefold())
    return result


def measure(path: Path, directory: Path) -> dict[str, Any]:
    """The facts that the metadata of an Item with this size would have."""
    target = directory / "metadata.json"
    extract_fcstd_part_metadata(str(path), str(target))
    metadata = json.loads(target.read_text(encoding="utf-8"))
    geometry = metadata.get("geometry") or {}
    physical = metadata.get("physical") or {}
    box = geometry.get("bounding_box") or {}
    overall = [box.get(f"{axis}_mm") for axis in "xyz"]
    material = physical.get("material")
    return {
        "overall_mm": overall if all(value is not None for value in overall) else None,
        "volume_mm3": geometry.get("volume_mm3"),
        "mass_kg": physical.get("mass_kg"),
        "material": material.get("name") if isinstance(material, dict) else None,
    }


def export_sizes(source: Path, output: Path) -> bool:
    """Write the package of all sizes; return whether the document has more than one."""
    names, active, _ = read_document(source)
    if len(names) < 2:
        return False
    not_saved = reason_not_to_save(source)
    sizes: list[dict[str, Any]] = []
    taken = {Path(MANIFEST).stem}
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary, zipfile.ZipFile(
        output, "w", compression=zipfile.ZIP_DEFLATED
    ) as package:
        for index, name in enumerate(names[:MAX_SIZES]):
            directory = Path(temporary) / str(index)
            directory.mkdir()
            copy = directory / source.name
            shutil.copyfile(source, copy)
            size: dict[str, Any] = {"name": name, "error": None, "parameters": {}, "files": {}}
            sizes.append(size)
            try:
                apply_configuration(copy, name)
                size["parameters"] = read_document(copy)[2]
                size.update(measure(copy, directory))
                step = directory / "model.step"
                stem = file_stem(name, taken)
                files = {"step": (step, f"{stem}.step")} if export_step(copy, step) else {}
                if not_saved is None:
                    files["source"] = (copy, f"{stem}.FCStd")
                for role, (path, entry) in files.items():
                    package.write(path, entry)
                    size["files"][role] = {
                        "path": entry,
                        "byte_size": path.stat().st_size,
                        "sha256": sha256_file(path),
                    }
            except (RuntimeError, ValueError) as error:
                size.update(error=str(error)[:500], parameters={}, files={})
            finally:
                shutil.rmtree(directory)
        differing = [
            key
            for key in dict.fromkeys(key for size in sizes for key in size["parameters"])
            if len({size["parameters"].get(key) for size in sizes if not size["error"]}) > 1
        ][:MAX_PARAMETERS]
        for size in sizes:
            size["parameters"] = {
                key: size["parameters"][key] for key in differing if key in size["parameters"]
            }
        package.writestr(
            MANIFEST,
            json.dumps(
                {
                    "schemaVersion": SCHEMA_VERSION,
                    "active": active,
                    "total": len(names),
                    "parameters": differing,
                    "notSaved": not_saved,
                    "sizes": sizes,
                },
                ensure_ascii=False,
            ),
        )
    return True


if __name__ == "__main__":
    export_sizes(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
