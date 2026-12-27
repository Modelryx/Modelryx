"""Keep colors, visibility and other display settings when a document is edited.

FreeCAD without its window neither loads nor saves GuiDocument.xml, so a document saved by the
worker has no display settings. Copy them from the source instead.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Collection, Mapping
from copy import deepcopy
from pathlib import Path

GUI_DOCUMENT = "GuiDocument.xml"


def _show_created(
    root: ET.Element, original: zipfile.ZipFile, created: Mapping[str, str | None], taken: set[str]
) -> dict[str, bytes]:
    """Add a visible entry for each created object, in the color of the object it names.

    FreeCAD opens an object without an entry as hidden. Return the color files to add.
    """
    data = root.find("ViewProviderData")
    if data is None:
        return {}
    colors: dict[str, bytes] = {}
    for name, model in created.items():
        appearance = None
        for provider in data.iterfind("ViewProvider"):
            if model is not None and provider.get("name") == model:
                appearance = provider.find("./Properties/Property[@name='ShapeAppearance']")
        material = appearance.find("MaterialList") if appearance is not None else None
        file = material.get("file") if material is not None else None
        content = original.read(file) if file and file in original.namelist() else b""
        # One color for the whole shape. Colors of single faces do not fit another shape.
        uniform = int.from_bytes(content[:4], "little") == 1
        provider = ET.SubElement(data, "ViewProvider", name=name, expanded="0")
        properties = ET.SubElement(
            provider, "Properties", Count="2" if uniform else "1", TransientCount="0"
        )
        if uniform:
            number = 0
            while (target := f"ShapeAppearanceCreated{number}") in taken:
                number += 1
            taken.add(target)
            copied = deepcopy(appearance)
            copied.find("MaterialList").set("file", target)
            properties.append(copied)
            colors[target] = content
        visibility = ET.SubElement(
            properties, "Property", name="Visibility", type="App::PropertyBool", status="1"
        )
        ET.SubElement(visibility, "Bool", value="true")
    data.set("Count", str(len(data.findall("ViewProvider"))))
    return colors


def carry_display_data(
    source: Path,
    output: Path,
    *,
    hidden: Collection[str] = (),
    created: Mapping[str, str | None] | None = None,
    removed: Collection[str] = (),
) -> bool:
    """Add the display settings of ``source`` to ``output``.

    Hide the ``hidden`` objects, and show the ``created`` ones in the color of the object that
    each names. Leave out those of the ``removed`` ones. Return whether the source had settings that can be read. The thumbnail is left
    out, because it shows the part before the edit.
    """
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(
        output, "a", compression=zipfile.ZIP_DEFLATED
    ) as edited:
        taken = set(edited.namelist())
        if GUI_DOCUMENT in taken or GUI_DOCUMENT not in original.namelist():
            return False
        content = original.read(GUI_DOCUMENT)
        try:
            root = ET.fromstring(content)
        except ET.ParseError:
            return False
        changed = False
        data = root.find("ViewProviderData")
        for provider in list(data) if data is not None else ():
            if provider.get("name") in removed:
                data.remove(provider)
                changed = True
        if changed:
            data.set("Count", str(len(data.findall("ViewProvider"))))
        references = [element for element in root.iter() if element.get("file")]
        names = {element.get("file") for element in references}
        # FreeCAD reads the files in the order of the archive, so keep the order of the source.
        files = [entry for entry in original.infolist() if entry.filename in names]
        renamed: dict[str, str] = {}
        for entry in files:
            name, number = entry.filename, 0
            while name in taken:
                number += 1
                name = f"{entry.filename}.{number}"
            taken.add(name)
            if name != entry.filename:
                renamed[entry.filename] = name
        for element in references:
            if new_name := renamed.get(element.get("file", "")):
                element.set("file", new_name)
                changed = True
        for provider in root.iter("ViewProvider"):
            if provider.get("name") not in hidden:
                continue
            for value in provider.iterfind("./Properties/Property[@name='Visibility']/Bool"):
                value.set("value", "false")
                changed = True
        colors = _show_created(root, original, created or {}, taken | names)
        if changed or created:
            content = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        edited.writestr(GUI_DOCUMENT, content)
        for entry in files:
            # Not as a stream with ZIP64 headers: FreeCAD silently skips such entries.
            edited.writestr(renamed.get(entry.filename, entry.filename), original.read(entry))
        for name, color in colors.items():
            edited.writestr(name, color)
    return True
