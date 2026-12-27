"""Compare what an FCStd file declares with what this FreeCAD runtime could load.

FreeCAD drops object types it does not know, and leaves the proxy of an add-on object empty when
the add-on is not installed. Neither is an error for FreeCAD, but saving such a document loses
the object, or its link to the add-on, for good.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

MAX_NAMES = 5


@dataclass
class DeclaredContent:
    """The parts of Document.xml that loading can silently lose."""

    program_version: str | None = None
    types: dict[str, str] = field(default_factory=dict)
    # (object, property) -> Python module that implements the object
    proxies: dict[tuple[str, str], str] = field(default_factory=dict)
    # object -> names of the external files it links to
    linked_files: dict[str, list[str]] = field(default_factory=dict)


def declared_content(source: Path) -> DeclaredContent:
    try:
        with zipfile.ZipFile(source) as archive:
            root = ET.fromstring(archive.read("Document.xml"))
    except (KeyError, OSError, ET.ParseError, zipfile.BadZipFile) as error:
        raise ValueError(f"{source.name} is not a FreeCAD document, or it is damaged") from error
    content = DeclaredContent(program_version=root.get("ProgramVersion"))
    for obj in root.findall("./Objects/Object"):
        if name := obj.get("name"):
            content.types[name] = obj.get("type", "")
    for obj in root.findall("./ObjectData/Object"):
        name = obj.get("name", "")
        for prop in obj.iterfind("./Properties/Property"):
            python = prop.find("Python")
            if python is not None and (module := python.get("module")):
                content.proxies[name, prop.get("name", "")] = module
            for link in prop.iter("XLink"):
                if path := link.get("file"):
                    file = PureWindowsPath(path).name
                    files = content.linked_files.setdefault(name, [])
                    if file not in files:
                        files.append(file)
    return content


def release(version: str | None) -> tuple[int, int] | None:
    """The major and minor version; files do not record the patch version."""
    match = re.match(r"\s*(\d+)\.(\d+)", version or "")
    return (int(match[1]), int(match[2])) if match else None


def _listed(names: list[str]) -> str:
    more = len(names) - MAX_NAMES
    return ", ".join(names[:MAX_NAMES]) + (f" and {more} more" if more > 0 else "")


def require_supported_release(content: DeclaredContent, runtime_version: str) -> None:
    """Refuse a file saved by a newer FreeCAD, before opening it."""
    saved, runtime = release(content.program_version), release(runtime_version)
    if saved is not None and runtime is not None and saved > runtime:
        raise ValueError(
            f"The file was saved with FreeCAD {saved[0]}.{saved[1]}, but this worker has FreeCAD "
            f"{runtime[0]}.{runtime[1]}. An edit could remove features that the older version "
            "does not know. Edit it in FreeCAD, or update the worker"
        )


def require_completely_loaded(content: DeclaredContent, document: Any) -> None:
    """Refuse a document that would lose objects or add-on links when it is saved."""
    dropped = [
        f"{name} ({type_id})"
        for name, type_id in content.types.items()
        if document.getObject(name) is None
    ]
    if dropped:
        raise ValueError(
            "This worker's FreeCAD cannot load these objects, and an edit would remove them: "
            + _listed(dropped)
        )
    missing: dict[str, list[str]] = {}
    for (name, property_name), module in content.proxies.items():
        obj = document.getObject(name)
        if obj is not None and getattr(obj, property_name, None) is None:
            label = str(getattr(obj, "Label", "") or name)
            missing.setdefault(module.split(".")[0], []).append(label)
    if missing:
        raise ValueError(
            "The part uses FreeCAD add-ons that this worker does not have, and an edit would cut "
            "the link to them: "
            + "; ".join(
                f"{module} (used by {_listed(labels)})" for module, labels in missing.items()
            )
        )
