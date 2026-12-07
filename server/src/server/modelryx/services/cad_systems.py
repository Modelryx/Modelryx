"""Stable CAD identities for presentation and search."""

import re
from dataclasses import dataclass

from sqlalchemy import case, func


@dataclass(frozen=True)
class CadSystem:
    id: str
    label: str
    aliases: tuple[str, ...] = ()


CAD_SYSTEMS = (
    CadSystem("archicad", "Archicad", ("Graphisoft Archicad",)),
    CadSystem(
        "autocad",
        "AutoCAD",
        ("Autodesk AutoCAD", "AutoCAD Mechanical", "Autodesk AutoCAD Mechanical"),
    ),
    CadSystem("bricscad", "BricsCAD", ("Bricsys BricsCAD",)),
    CadSystem("catia", "CATIA", ("CATIA V5", "CATIA V6", "3DEXPERIENCE CATIA", "Dassault CATIA")),
    CadSystem(
        "creo", "PTC Creo", ("Creo Parametric", "PTC Creo Parametric", "Pro/ENGINEER", "ProE")
    ),
    CadSystem("draftsight", "DraftSight", ("Dassault DraftSight",)),
    CadSystem("freecad", "FreeCAD"),
    CadSystem("fusion", "Autodesk Fusion", ("Fusion 360", "Autodesk Fusion 360")),
    CadSystem(
        "inventor", "Autodesk Inventor", ("Inventor Professional", "Autodesk Inventor Professional")
    ),
    CadSystem("microstation", "Bentley MicroStation"),
    CadSystem("nx", "Siemens NX", ("Unigraphics NX", "UG NX")),
    CadSystem("onshape", "Onshape", ("PTC Onshape",)),
    CadSystem("revit", "Autodesk Revit", ("Revit Architecture", "Revit MEP", "Revit Structure")),
    CadSystem("rhino", "Rhino", ("Rhinoceros", "Rhino 3D", "McNeel Rhino")),
    CadSystem("solidedge", "Solid Edge", ("Siemens Solid Edge",)),
    CadSystem("solidworks", "SOLIDWORKS", ("Dassault SOLIDWORKS", "3DEXPERIENCE SOLIDWORKS")),
    CadSystem("step", "STEP"),
    CadSystem("teklastructures", "Tekla Structures", ("Trimble Tekla Structures",)),
)

SYSTEM_TOKEN_PATTERN = r"[^a-z0-9]"


def _token(value: str) -> str:
    return re.sub(SYSTEM_TOKEN_PATTERN, "", value.lower())


_BY_ALIAS = {
    _token(alias): system
    for system in CAD_SYSTEMS
    for alias in (system.id, system.label, *system.aliases)
}


def cad_system_identity(value: str) -> CadSystem:
    token = _token(value)
    return _BY_ALIAS.get(token) or CadSystem(token, value.strip())


def cad_system_id_expression(column):
    token = func.regexp_replace(func.lower(column), SYSTEM_TOKEN_PATTERN, "", "g")
    aliases = {alias: system.id for alias, system in _BY_ALIAS.items() if alias != system.id}
    return case(aliases, value=token, else_=token)


def worker_system_fields(advertised_system: str) -> dict[str, str]:
    system = cad_system_identity(advertised_system)
    return {"cadSystemId": system.id, "cadSystemLabel": system.label}
