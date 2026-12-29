"""Convert PartMetadata v1 documents to v2.

Works on what any worker sent and on stored documents that the server already enriched. It never
guesses: what v1 does not say is left out, and a loss that matters becomes a quality warning.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from modelryx.metadata.array_quality import ARRAY_GEOMETRY_WARNING, v1_array_geometry_unverified
from modelryx.metadata.version2 import SCHEMA_VERSION

NATIVE_LIMIT_BYTES = 256 * 1024

# unit spelling -> (factor, v2 unit)
_UNITS: dict[str, tuple[float, str]] = {
    "mm": (1, "mm"), "millimeter": (1, "mm"), "millimeters": (1, "mm"), "millimetre": (1, "mm"),
    "cm": (10, "mm"), "centimeter": (10, "mm"), "centimeters": (10, "mm"),
    "m": (1000, "mm"), "meter": (1000, "mm"), "meters": (1000, "mm"), "metre": (1000, "mm"),
    "um": (0.001, "mm"), "µm": (0.001, "mm"), "micron": (0.001, "mm"),
    "in": (25.4, "mm"), "inch": (25.4, "mm"), "inches": (25.4, "mm"), '"': (25.4, "mm"),
    "ft": (304.8, "mm"), "foot": (304.8, "mm"), "feet": (304.8, "mm"),
    "deg": (1, "deg"), "degree": (1, "deg"), "degrees": (1, "deg"), "°": (1, "deg"),
    "rad": (180 / math.pi, "deg"), "radian": (180 / math.pi, "deg"),
    "radians": (180 / math.pi, "deg"),
    "kg": (1, "kg"), "g": (0.001, "kg"), "lbm": (0.45359237, "kg"), "lb": (0.45359237, "kg"),
    "s": (1, "s"), "k": (1, "K"), "n": (1, "N"), "mm2": (1, "mm2"), "mm^2": (1, "mm2"),
    "mm3": (1, "mm3"), "mm^3": (1, "mm3"), "kg/m3": (1, "kg/m3"), "kg/m^3": (1, "kg/m3"),
    "mpa": (1, "MPa"), "1": (1, "1"), "ul": (1, "1"),
}  # fmt: skip

_FEATURE_TYPES = {
    "PAD": ("EXTRUSION", "add"),
    "POCKET": ("EXTRUSION", "cut"),
    "REVOLVE": ("REVOLUTION", None),
    "HOLE": ("HOLE", "cut"),
    "BOSS": ("BOSS", "add"),
    "UNKNOWN_FEATURE": ("OTHER", None),
}
_ENTITY_TYPES = {"TOLERANCE": "GDT", "ANNOTATION": "NOTE", "UNKNOWN_ENTITY": "OTHER"}
_GDT_SYMBOLS = {
    "geometric_tolerance": "GDT",
    "datum_feature": "DATUM",
    "surface_finish": "FINISH",
    "weld_symbol": "WELD",
    "weld_symbol_tile": "WELD",
}
# v1 capability name -> v2 section. The others keep their name.
_CAPABILITY_SECTIONS = {
    "physical_properties": "physical",
    "feature_history": "features",
    "native_bom": "assembly",
}
# Values the workers wrote among the user's properties. They have a home of their own in v2.
_WORKER_PROPERTIES = {
    "document_type", "drawing_units", "native_units", "source_format", "source_filename",
    "source_logical_path", "parameter_count", "feature_count", "entity_count", "layer_count",
    "configuration", "active_reference_set", "active_arrangement",
}  # fmt: skip
_CONSUMED_NATIVE = {
    "document_type", "parameters", "expressions", "occurrences", "bom_views", "bom_rows",
    "drawing_sheets", "drawing_entities", "title_block", "pmi", "pmi_views", "sketches",
    "parameter_graph", "configurations", "reference_geometry", "assembly_joints", "mates",
    "assembly_relationships", "active_model_state", "available_model_states",
    "available_configurations", "active_configuration", "active_iassembly_member",
    "active_family_member", "active_arrangement", "active_reference_set",
    "transform_convention",
}  # fmt: skip
# Some documents repeat the whole raw snapshot, which is stored as a file of its own.
_SNAPSHOT_MARKS = {"source_filename", "features_complete", "parameters_complete"}
_RAW_SNAPSHOT = {
    "source_filename", "system_version", "display_name", "physical", "features", "properties",
    "warnings", "assembly_complete", "features_complete", "parameters_complete",
    "properties_complete", "drawing_annotations_complete", "drawing_tolerances_complete",
}  # fmt: skip


def upgrade_part_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Return the v2 form of a valid v1 document. The input is not changed."""
    if metadata.get("schema_version") != "1.0":
        raise ValueError("Only PartMetadata 1.0 can be converted")
    return _Upgrade(metadata).run()


def upgrade_drawings(
    drawings: list[dict[str, Any]], sheets: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The v2 form of drawings and sheets that a worker sent next to its metadata, as in v1."""
    return _Upgrade({"drawings": drawings, "native": {"drawing_sheets": sheets}}).drawings()


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _positive(value: Any) -> int | float | None:
    number = _number(value)
    return number if number is not None and number >= 0 else None


def _numeric(value: Any) -> int | float | None:
    """A number, also when a worker wrote it as text."""
    if isinstance(value, str):
        try:
            return _number(float(value.strip()))
        except ValueError:
            return None
    return _number(value)


def _text(value: Any, limit: int = 4000) -> str | None:
    if value is None or isinstance(value, (bool, Mapping, list)):
        return None
    return str(value).strip()[:limit] or None


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _count(value: Any) -> int | None:
    number = _positive(value)
    return int(number) if number is not None and number == int(number) else None


def _present(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _filled(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value not in (None, [], {}, "")}


def _properties(values: Any) -> dict[str, Any]:
    result = {}
    for key, value in _map(values).items():
        if isinstance(value, (str, bool)) or _number(value) is not None:
            result[str(key)] = value
        elif isinstance(value, list) and value:
            if all(isinstance(item, str) for item in value) or all(
                _number(item) is not None for item in value
            ):
                result[str(key)] = list(value)
        elif isinstance(value, Mapping) and value:
            result[str(key)] = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return result


def _measure(raw: Mapping[str, Any], *fields: str) -> dict[str, Any]:
    """The named numbers of a record in v2 units, with the original value when it changed."""
    spelling = _text(raw.get("unit"), 40)
    numbers = {field: _numeric(raw.get(field)) for field in fields}
    if spelling is None:
        return _present(numbers)
    factor, unit = _UNITS.get(spelling.casefold(), (None, None))
    if factor is None:
        # An unknown unit must not look like a plain number.
        value = numbers.pop("value", None)
        return _present({**numbers, "source_value": value, "source_unit": spelling})
    result: dict[str, Any] = {
        key: value if factor == 1 else round(value * factor, 9)
        for key, value in numbers.items()
        if value is not None
    }
    result["unit"] = unit
    if factor != 1 and numbers.get("value") is not None:
        result |= {"source_value": numbers["value"], "source_unit": spelling}
    return result


class _Upgrade:
    def __init__(self, metadata: Mapping[str, Any]):
        self.old = metadata
        self.native = _map(metadata.get("native"))
        self.properties = _map(metadata.get("properties"))
        self.extraction = _map(metadata.get("extraction"))
        self.warnings: list[dict[str, str]] = [
            self.known_warning(text)
            for value in _map(metadata.get("quality")).get("warnings", [])
            if (text := _text(value))
        ]

    @staticmethod
    def known_warning(text: str) -> dict[str, str]:
        """In v1 a warning was only text. These two come from Modelryx itself, not from a worker."""
        if text.startswith("Drawing title block does not provide a mapped "):
            return {"code": "TITLE_BLOCK_INCOMPLETE", "section": "drawings", "text": text}
        if text.startswith("Drawing title-block ") and " does not match Modelryx " in text:
            return {"code": "TITLE_BLOCK_MISMATCH", "section": "drawings", "text": text}
        return {"code": "WORKER_WARNING", "text": text}

    def warn(self, code: str, section: str, text: str) -> None:
        self.warnings.append({"code": code, "section": section, "text": text})

    def run(self) -> dict[str, Any]:
        drawings = self.drawings()
        kind = self.kind(drawings)
        if v1_array_geometry_unverified(self.old):
            self.warn("ARRAY_GEOMETRY_UNVERIFIED", "geometry", ARRAY_GEOMETRY_WARNING)
        result = {
            "schema": "modelryx.part-metadata",
            "schema_version": SCHEMA_VERSION,
            "source": self.source(),
            "identity": self.identity(kind),
        }
        optional = {
            "configurations": self.configurations(),
            "geometry": self.geometry(kind),
            "physical": self.physical(),
            "features": self.features(),
            "parameters": self.parameters(),
            "parameter_links": _filled(
                {
                    key: _map(self.native.get("parameter_graph")).get(key)
                    for key in ("edges", "key_parameters", "cycles")
                }
            ),
            "sketches": [_filled(row) for row in _rows(self.native.get("sketches"))],
            "reference_geometry": [
                _filled(row) for row in _rows(self.native.get("reference_geometry"))
            ],
            "pmi": self.pmi(),
            "pmi_views": [
                {"id": row["stable_id"], **{k: v for k, v in row.items() if k != "stable_id"}}
                for row in _rows(self.old.get("pmi_views"))
            ],
            "drawings": drawings,
            "assembly": self.assembly(kind),
            "manufacturing": _filled(_map(self.old.get("manufacturing"))),
            "properties": self.custom_properties(drawings),
        }
        result |= {key: value for key, value in optional.items() if value}
        native = self.native_rest()
        result["quality"] = self.quality(result)
        if native:
            result["native"] = native
        return result

    def source(self) -> dict[str, Any]:
        source = _map(self.old.get("source"))
        system = re.sub(r"[^a-z0-9_-]+", "_", str(source.get("system", "")).strip().casefold())
        formats = _map(self.native.get("source_format"))
        units = self.properties.get("native_units") or self.properties.get("drawing_units")
        return _present(
            {
                "system": {"nx": "siemens_nx"}.get(system, system),
                "system_version": _text(source.get("system_version"), 255),
                "saved_version": _text(formats.get("last_saved_version"), 255),
                "worker": source.get("worker"),
                "worker_version": source.get("worker_version"),
                "extracted_at": source.get("extracted_at"),
                "native_units": _text(units, 40),
            }
        )

    def kind(self, drawings: list[dict[str, Any]]) -> str:
        kind = _map(self.old.get("identity")).get("kind")
        document = _text(self.native.get("document_type") or self.properties.get("document_type"))
        if document and document.casefold() == "drawing":
            return "drawing"
        # AutoCAD and FreeCAD do not say it, but a file with sheets and no body is a drawing.
        if kind != "assembly" and drawings and not self.has_shape():
            return "drawing"
        return str(kind or "unknown")

    def has_shape(self) -> bool:
        shape = _map(_map(self.old.get("geometry")).get("shape"))
        return bool(shape.get("volume_mm3") or shape.get("surface_area_mm2"))

    def identity(self, kind: str) -> dict[str, Any]:
        identity = _map(self.old.get("identity"))
        fields = {"display_name": 4000, "description": 4000, "part_number": 255, "revision": 255}
        return {
            "name": identity["name"],
            "kind": kind,
            **_present({key: _text(identity.get(key), limit) for key, limit in fields.items()}),
            **_filled({key: identity.get(key) for key in ("classification", "tags")}),
        }

    def configurations(self) -> list[dict[str, Any]]:
        native = self.native
        found: list[dict[str, Any]] = []

        def add(kind: str, active: Any, available: Any = None, selectors: Any = None) -> None:
            names = available if isinstance(available, list) else []
            row = _filled(
                {
                    "active": _text(active, 255),
                    "available": [
                        name
                        for value in names
                        if (
                            name := _text(
                                value.get("name") if isinstance(value, Mapping) else value, 255
                            )
                        )
                    ],
                    "selectors": _rows(selectors),
                }
            )
            if row:
                found.append({"kind": kind, **row})

        add(
            "configuration" if native.get("active_configuration") else "model_state",
            native.get("active_model_state") or native.get("active_configuration"),
            native.get("available_model_states"),
        )
        add(
            "family_member",
            native.get("active_iassembly_member") or native.get("active_family_member"),
        )
        add("display", None, native.get("available_configurations"))
        add("arrangement", native.get("active_arrangement"))
        add("reference_set", native.get("active_reference_set"))
        variants = _map(native.get("configurations"))
        add(
            "configuration",
            variants.get("active"),
            variants.get("variants"),
            variants.get("selectors"),
        )
        named = {row.get("active") for row in found}
        provenance = _map(self.extraction.get("provenance")).get("configuration")
        fallback = _text(self.properties.get("configuration") or provenance, 255)
        if fallback and fallback not in named:
            add("configuration", fallback)
        return found

    def geometry(self, kind: str) -> dict[str, Any]:
        geometry = _map(self.old.get("geometry"))
        box = _map(geometry.get("bounding_box"))
        shape = _map(geometry.get("shape"))
        state = _map(self.old.get("quality")).get("geometry")
        measured = self.has_shape() or any(box.values())
        # v1 had to send zeros when there was nothing to measure, and AutoCAD the extent of a page.
        if (
            not measured
            or state == "not_applicable"
            or (kind == "drawing" and not self.has_shape())
        ):
            return {}
        topology = dict(_map(geometry.get("topology")))
        # Some documents list their bodies, and count the sheet bodies as shells.
        bodies = _rows(self.native.get("bodies"))
        sheets = sum(row.get("kind") == "sheet" for row in bodies)
        if bodies and topology.get("shell_count") == sheets:
            topology["sheet_body_count"] = topology.pop("shell_count")
        # A placeholder shape next to a real box means that only the box is known.
        shape = shape if self.has_shape() or state == "complete" else {}
        return _filled(
            {
                "bounding_box": dict(box),
                "center": geometry.get("center"),
                "volume_mm3": shape.get("volume_mm3"),
                "surface_area_mm2": shape.get("surface_area_mm2"),
                "topology": topology,
            }
        )

    def physical(self) -> dict[str, Any]:
        physical = _map(self.old.get("physical"))
        material = _map(physical.get("material"))
        # family, grade and temper may be the server's own guess, so they are not carried over.
        return _filled(
            {
                "material": _present(
                    {
                        "name": _text(material.get("name"), 255),
                        "specification": _text(material.get("specification"), 255),
                    }
                ),
                "density_kg_m3": physical.get("density_kg_m3"),
                "mass_kg": physical.get("mass_kg"),
                "center_of_mass": physical.get("center_of_mass"),
            }
        )

    def features(self) -> dict[str, Any]:
        features = _map(self.old.get("features"))
        items = [self.feature(row) for row in _rows(features.get("items"))]
        holes = []
        for row in _rows(features.get("holes")):
            if not row.get("count"):
                continue
            hole = _present(row)
            if hole.get("kind") == "unknown":
                del hole["kind"]
            holes.append(hole)
        counts = {
            key.removesuffix("_count"): value
            for key, value in _map(features.get("summary")).items()
            if isinstance(value, int)
        }
        if not counts.get("pocket"):
            # v1 does not say if 0 means none, or that nobody looked for pockets.
            counts.pop("pocket", None)
        if not (items or holes or counts):
            return {}
        return {
            "source": features.get("source", "history"),
            **_filled({"items": items, "holes": holes, "counts": counts}),
        }

    @staticmethod
    def feature(row: Mapping[str, Any]) -> dict[str, Any]:
        old_type = str(row.get("type") or "UNKNOWN_FEATURE")
        kind, operation = _FEATURE_TYPES.get(old_type, (old_type, None))
        properties = _properties(row.get("properties"))
        native_type = next(
            (
                properties.pop(key)
                for key in ("native_type", "sourceType", "autocad_type", "type_id", "freecad_type")
                if isinstance(properties.get(key), str)
            ),
            None,
        )
        suppressed, healthy = (
            properties.pop(key) if isinstance(properties.get(key), bool) else None
            for key in ("suppressed", "healthy")
        )
        return _present(
            {
                "id": _text(row.get("persistent_id"), 2000),
                "name": _text(row.get("name"), 255),
                "type": kind,
                "operation": operation,
                "suppressed": suppressed,
                "healthy": healthy,
                "native_type": _text(native_type, 255),
                "properties": properties or None,
            }
        )

    def parameters(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        by_name: dict[str, dict[str, Any]] = {}
        native = {
            str(row.get("name")): row
            for row in _rows(self.native.get("parameters"))
            if _text(row.get("name"))
        }
        common = _rows(self.old.get("parameters"))
        spelled = [_text(row.get("native_name"), 2000) for row in common]
        # A native name such as Length can stand for one property of many objects.
        common = [
            {**row, "native_name": name if name and spelled.count(name) == 1 else row.get("name")}
            for row, name in zip(common, spelled, strict=True)
        ]
        names = {str(row.get(key)) for row in common for key in ("native_name", "name")}
        rest = [row for name, row in native.items() if name not in names]
        for row in [*common, *rest]:
            name = _text(row.get("native_name") or row.get("name"), 2000)
            if name is None or name in by_name:
                continue
            extra = native.get(name, row)
            by_name[name] = self.parameter(name, row, extra)
            result.append(by_name[name])
        return result

    @staticmethod
    def parameter(name: str, row: Mapping[str, Any], native: Mapping[str, Any]) -> dict[str, Any]:
        measure = _measure(row, "value")
        edit_value, edit_unit = _number(native.get("edit_value")), native.get("edit_unit")
        # The edit value is what an edit has to send. Its unit is mm, deg, or none in AutoCAD.
        if edit_value is not None and edit_unit in {"mm", "deg", None}:
            measure = {**measure, "value": edit_value}
            if edit_unit:
                measure["unit"] = edit_unit
            else:
                measure.pop("unit", None)
        user = row.get("is_user", row.get("is_user_parameter"))
        role = _text(native.get("parameter_type"))
        if role not in {"model", "user", "reference"}:
            role = None if user is None else "user" if user else "model"
        text = next(
            (
                value
                for value in (row.get("value"), native.get("value"), native.get("text_value"))
                if isinstance(value, (str, bool))
            ),
            None,
        )
        label = _text(row.get("display_name") or native.get("display_name"))
        return {
            "name": name,
            **_present(
                {
                    "label": label if label != name else None,
                    **measure,
                    "text": None
                    if text is None or "value" in measure
                    else str(text).lower()
                    if isinstance(text, bool)
                    else text[:4000],
                    "expression": _text(row.get("expression")),
                    "role": role,
                    "key": _flag(row.get("is_key")),
                    "editable": _flag(native.get("editable")),
                    "exposed": _flag(native.get("is_exposed")),
                    "feature_id": _text(row.get("feature_id")),
                    "configuration": _text(row.get("configuration"), 255),
                }
            ),
        }

    def pmi(self) -> list[dict[str, Any]]:
        rows = _rows(self.old.get("pmi"))
        if rows:
            return [self.annotation(row, row.get("type")) for row in rows]
        result = []
        # NX sent its annotations only among the native data.
        for row in _rows(self.native.get("pmi")):
            identity = _text(row.get("stable_id") or row.get("id"), 2000)
            if identity is None:
                continue
            native_type = str(row.get("type") or "")
            kind = next(
                (
                    kind
                    for word, kind in (
                        ("dimension", "DIMENSION"), ("feature_control", "GDT"),
                        ("featurecontrol", "GDT"), ("fcf", "GDT"), ("gdt", "GDT"),
                        ("datum", "DATUM"), ("weld", "WELD"), ("finish", "FINISH"),
                        ("note", "NOTE"),
                    )
                    if word in native_type.casefold()
                ),
                "OTHER",
            )  # fmt: skip
            result.append(self.annotation({**row, "stable_id": identity}, kind))
        return result

    @staticmethod
    def annotation(row: Mapping[str, Any], kind: Any) -> dict[str, Any]:
        copied = (
            "subtype", "name", "decimals", "fit", "basic", "reference", "zone", "modifiers",
            "datums", "count", "picture", "hidden",
        )  # fmt: skip
        text = _text(row.get("text"))
        if text is None and isinstance(row.get("value"), str) and _numeric(row["value"]) is None:
            text = _text(row["value"])
        return {
            "id": str(row["stable_id"]),
            "type": kind,
            **_present({key: row.get(key) for key in copied}),
            **_present({"text": text}),
            **_measure(
                row, "value", "lower", "upper", "minimum", "maximum", "projected", "unequal", "per"
            ),
        }

    def drawings(self) -> list[dict[str, Any]]:
        capabilities = _map(self.extraction.get("capabilities"))
        result = []
        for row in _rows(self.old.get("drawings")):
            entities, certain = [], True
            for value in _rows(row.get("entities")):
                entity, known = self.drawing_entity(value)
                entities.append(entity)
                certain = certain and known
            complete = row.get("tolerance_coverage_complete")
            states = {capabilities.get(key) for key in ("drawing_dimensions", "gdt")} - {None}
            if not certain or states - {"complete", "not_applicable"}:
                complete = False
            elif complete is None and capabilities.get("drawing_dimensions") == "complete":
                complete = True if capabilities.get("gdt") == "complete" else None
            result.append(
                {
                    "id": row["stable_id"],
                    **_filled(
                        {
                            "filename": row.get("filename"),
                            "artifact_id": _text(row.get("artifact_id"), 255),
                            "mime_type": _text(row.get("mime_type"), 255),
                            "sha256": _text(row.get("sha256"), 64),
                            "byte_size": row.get("byte_size"),
                            "page_count": row.get("page_count"),
                            "sections": [
                                _present(
                                    {
                                        "id": section["stable_id"],
                                        "kind": section["kind"],
                                        "page": section["page"],
                                        "text": section["text"],
                                        "box": section.get("bbox"),
                                    }
                                )
                                for section in _rows(row.get("sections"))
                            ],
                            "entities": entities,
                            "tolerances_complete": complete,
                        }
                    ),
                }
            )
        self.add_sheets(result)
        return result

    def add_sheets(self, drawings: list[dict[str, Any]]) -> None:
        title_block = _map(self.native.get("title_block"))
        rows = _rows(self.native.get("drawing_sheets"))
        blocks = {str(key): text for key, value in title_block.items() if (text := _text(value))}
        if not rows and not blocks:
            return
        # Sheets of related drawings name their drawing. The others belong to the file itself.
        own = [row for row in drawings if not row["id"].startswith("related-drawing-")]
        for index, row in enumerate(rows, start=1):
            identity = _text(row.get("stable_id") or row.get("id"), 2000) or f"sheet-{index}"
            if row.get("source_path"):
                target = self.related(drawings, row)
            else:
                target = None
            if target is None:
                if not own:
                    own = [{"id": "document"}]
                    drawings.insert(0, own[0])
                target = own[0]
            target.setdefault("sheets", []).append(self.sheet(identity, row))
            block = _map(row.get("title_block") or row.get("title_block_attributes"))
            for key, value in block.items():
                if text := _text(value):
                    target.setdefault("title_block", {}).setdefault(str(key), text)
        if blocks:
            if not own:
                own = [{"id": "document"}]
                drawings.insert(0, own[0])
            own[0]["title_block"] = {**own[0].get("title_block", {}), **blocks}

    @staticmethod
    def related(drawings: list[dict[str, Any]], row: Mapping[str, Any]) -> dict[str, Any] | None:
        source = hashlib.sha256(str(row["source_path"]).encode()).hexdigest()[:24]
        return next((d for d in drawings if d["id"] == f"related-drawing-{source}"), None)

    @staticmethod
    def sheet(identity: str, row: Mapping[str, Any]) -> dict[str, Any]:
        page = _count(row.get("page"))
        known = {
            "id": identity,
            "name": _text(row.get("name"), 255),
            "page": page if page else None,
            "width_mm": _positive(row.get("width_mm")),
            "height_mm": _positive(row.get("height_mm")),
            "view_count": _count(row.get("view_count")),
            "scale": _text(row.get("scale"), 255),
            "title_block_name": _text(row.get("title_block_name"), 255),
            "model_space": _flag(row.get("is_model_space")),
            "source_path": _text(row.get("source_path")),
            "drawing_name": _text(row.get("drawing_name"), 255),
        }
        used = {*known, "stable_id", "is_model_space", "title_block", "title_block_attributes"}
        extra = _properties({key: value for key, value in row.items() if key not in used})
        return _present({**known, "properties": extra or None})

    def drawing_entity(self, row: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        """The entity, and whether its tolerance is certain."""
        kind = str(row["type"])
        symbol = _text(row.get("symbol_kind"), 255)
        certain = True
        if kind == "GDT":
            kind = _GDT_SYMBOLS.get(symbol or "", "OTHER")
            certain = kind != "OTHER"
        kind = _ENTITY_TYPES.get(kind, kind)
        subtype = _text(row.get("dimension_kind") or row.get("view_kind") or symbol, 255)
        tolerance = row.get("tolerance")
        limits: dict[str, Any] = {}
        words: str | None = None
        if isinstance(tolerance, Mapping):
            enabled = tolerance.get("enabled")
            if enabled is not False:
                limits, words = self._limits(tolerance)
                if not limits and not words:
                    # A tolerance whose size nobody read, or an empty record of none.
                    certain = certain and (enabled is not None or kind != "DIMENSION")
                    if enabled is True:
                        words = _text(tolerance.get("format")) or "with a tolerance"
        elif tolerance is not None:
            limits, words = self._limits({"upper": tolerance})
            certain = certain and bool(limits or words or kind != "DIMENSION")
        entity = self.annotation({**row, **limits, "subtype": subtype}, kind)
        properties = _properties(row.get("properties"))
        for source in ("weld_details",):
            for key, value in _properties(row.get(source)).items():
                properties.setdefault(f"weld_{key}", value)
        for key in ("scale_type", "projection_direction", "rotation_deg"):
            for name, value in _properties({key: row.get(key)}).items():
                properties.setdefault(name, value)
        references = [
            {**_present(reference), "target": target}
            for target in ("model", "drawing")
            for reference in _rows(row.get(f"{target}_references"))
        ]
        return entity | _present(
            {
                "tolerance_text": words[:255] if words else None,
                "page": row["page"],
                "view": _text(row.get("view"), 255),
                "box": row.get("bbox"),
                "scale": _positive(_numeric(row.get("scale"))),
                "item_reference": _text(row.get("item_reference"), 255),
                "references": references or None,
                "properties": properties or None,
            }
        ), certain

    @staticmethod
    def _limits(tolerance: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
        """The limits as numbers, or as words such as "H7" when one of them is no number."""
        upper, lower = tolerance.get("upper"), tolerance.get("lower")
        texts = [text for value in (upper, lower) if (text := _text(value))]
        numbers = [_numeric(text) for text in texts]
        if None in numbers:
            return {}, "/".join(texts)
        if not texts:
            return {}, _text(tolerance.get("text")) or _text(tolerance.get("value"))
        high, low = _numeric(upper), _numeric(lower)
        if high is not None and (lower is None or tolerance.get("symmetric") is True):
            # In v1, an upper limit alone stands for the same limit on both sides.
            return {"upper": abs(high), "lower": -abs(high)}, None
        return _present({"upper": high, "lower": low}), None

    def assembly(self, kind: str) -> dict[str, Any]:
        old = _map(self.old.get("assembly"))
        native = {}
        for row in _component_rows(_rows(self.native.get("occurrences")), kind):
            identity = _text(row.get("id") or row.get("occurrenceId"), 2000)
            if identity:
                native.setdefault(identity, row)
        # A worker that sent no components has them only among the native occurrences.
        sent = _rows(old.get("components")) or [{"occurrence_id": key} for key in native]
        definitions = _Definitions()
        components: list[dict[str, Any]] = []
        ids = {str(row.get("occurrence_id")) for row in sent}
        parents = {
            str(row.get("parent_occurrence_id")) for row in sent if row.get("parent_occurrence_id")
        } | {str(row.get("parent_id") or row.get("parentOccurrenceId")) for row in native.values()}
        lost_placement = False
        for order, row in enumerate(sent):
            identity = str(row.get("occurrence_id"))
            facts = native.get(identity, {})
            definition = self.definition(identity, row, facts, identity in parents)
            component, placed = self.component(identity, row, facts, ids, order)
            lost_placement = lost_placement or not placed
            component["definition_id"] = definitions.id_of(definition)
            components.append(component)
        components = _unique(components)
        if lost_placement:
            self.warn(
                "PLACEMENT_UNKNOWN",
                "assembly",
                "The worker did not say how to read the placements, so they are left out.",
            )
        joints = (
            _rows(self.native.get("assembly_joints"))
            or _rows(self.native.get("mates"))
            or _rows(self.native.get("assembly_relationships"))
        )
        if kind != "assembly" and not components:
            return {}
        return _filled(
            {
                "definitions": definitions.rows,
                "components": components,
                "bom_views": self.bom_views(),
                "joints": [_filled(joint) for joint in joints],
            }
        )

    @staticmethod
    def definition(
        identity: str, row: Mapping[str, Any], native: Mapping[str, Any], has_children: bool
    ) -> dict[str, Any]:
        dependency = _map(native.get("dependency"))
        physical = _map(native.get("physical"))

        def first(*values: Any) -> Any:
            return next((value for value in values if value not in (None, "")), None)

        document = first(
            row.get("dependency_document"),
            dependency.get("document"),
            native.get("document_path"),
            native.get("prototype_path"),
        )
        kind = _text(first(native.get("document_kind"), native.get("kind")))
        assembly = (
            has_children
            or native.get("is_subassembly") is True
            or (kind is not None and "assembly" in kind.casefold())
        )
        material = first(row.get("material"), native.get("material"))
        if isinstance(material, Mapping):
            material = material.get("name")
        configuration = first(
            row.get("configuration"),
            native.get("model_state"),
            native.get("configuration"),
            native.get("arrangement"),
            native.get("member_name"),
        )
        return _present(
            {
                "id": _text(
                    first(
                        row.get("native_prototype_id"),
                        native.get("definition_id"),
                        native.get("prototype_id"),
                        document,
                        f"component:{identity}",
                    ),
                    1900,
                ),
                "kind": "assembly" if assembly else "part" if kind == "part" else None,
                "part_number": _text(
                    first(
                        row.get("part_number"), native.get("part_number"), native.get("partNumber")
                    ),
                    255,
                ),
                "revision": _text(first(row.get("revision"), native.get("revision")), 255),
                "description": _text(first(row.get("description"), native.get("description"))),
                "configuration": _text(configuration, 255),
                "material": _text(material, 255),
                "mass_kg": _positive(first(row.get("mass_kg"), physical.get("mass_kg"))),
                "document": _text(document),
                "external": _flag(
                    first(row.get("dependency_external"), dependency.get("external"))
                ),
                "status": first(row.get("dependency_status"), dependency.get("status")),
                "properties": _properties(native.get("properties")) or None,
            }
        )

    def component(
        self,
        identity: str,
        row: Mapping[str, Any],
        native: Mapping[str, Any],
        ids: Iterable[str],
        order: int,
    ) -> tuple[dict[str, Any], bool]:
        def fact(key: str, *native_keys: str) -> Any:
            if row.get(key) is not None:
                return row[key]
            return next((native[k] for k in native_keys if native.get(k) is not None), None)

        parent = _text(fact("parent_occurrence_id", "parent_id", "parentOccurrenceId"), 2000)
        if parent is not None and parent not in ids:
            self.warn(
                "PARENT_UNKNOWN",
                "assembly",
                f"The parent of component {identity[:200]} is not in the document.",
            )
            parent = None
        matrix = native.get("transform")
        known = self.native.get("transform_convention") == "parent-row-major-mm"
        valid = (
            isinstance(matrix, list)
            and len(matrix) == 16
            and all(_number(value) is not None for value in matrix)
            and matrix[12:] == [0, 0, 0, 1]
        )
        included = row.get("is_bom_occurrence")
        if included is None and native.get("excluded") is True:
            included = False
        bom: dict[str, Any] = _present(
            {
                "included": included,
                "structure": _text(fact("bom_structure", "bom_structure"), 255),
                "quantity": _count(fact("quantity", "quantity")),
                "item_number": _text(native.get("item_number"), 255),
                "key": row.get("bom_occurrence_key"),
                "aliases": row.get("bom_occurrence_aliases") or None,
            }
        )
        if "bom_parent_occurrence_id" in row and row["bom_parent_occurrence_id"] != parent:
            bom["parent_id"] = row["bom_parent_occurrence_id"]
        occurrence_order = _count(fact("occurrence_order", "sibling_order"))
        component = _present(
            {
                "id": identity,
                "parent_id": parent,
                "name": _text(fact("name", "name"), 2000) or identity,
                "transform": list(matrix) if known and valid else None,
                "suppressed": _flag(fact("suppressed", "suppressed")),
                "visible": _flag(fact("visible", "visible")),
                "reference": _flag(fact("reference", "reference", "reference_only")),
                "substitute": _flag(fact("substitute", "substitute")),
                "virtual": _flag(native.get("virtual")),
                "order": occurrence_order,
                "reference_set": _text(fact("reference_set", "reference_set"), 255),
                "representation": _text(fact("representation_mode", "representation_mode"), 255),
                "position_status": _text(fact("position_status", "position_status"), 255),
                "load_diagnostic": _text(fact("load_diagnostic", "load_diagnostic")),
                "bom": bom or None,
            }
        )
        return component, known or matrix is None

    def bom_views(self) -> list[dict[str, Any]]:
        result = []
        for row in _rows(self.native.get("bom_views")):
            name = _text(row.get("name"), 255) or "BOM"
            spelling = re.sub(r"[^A-Z]+", "_", str(row.get("view_type") or name).upper()).strip("_")
            kind = {"PARTSONLY": "PARTS_ONLY", "MODELDATA": "MODEL_DATA"}.get(spelling, spelling)
            if kind not in {"MODEL_DATA", "STRUCTURED", "PARTS_ONLY"}:
                self.warn("BOM_VIEW_UNKNOWN", "assembly", f"The BOM view {name} was left out.")
                continue
            result.append(
                {
                    "name": name,
                    "type": kind,
                    **_present(
                        {
                            "model_state": _text(row.get("model_state_member_name"), 255),
                            "family_member": _text(row.get("iassembly_member_name"), 255),
                        }
                    ),
                    "rows": [dict(value) for value in _rows(row.get("rows"))],
                }
            )
        return result

    def custom_properties(self, drawings: list[dict[str, Any]]) -> dict[str, Any]:
        has_title_block = any(drawing.get("title_block") for drawing in drawings)
        return _properties(
            {
                key: value
                for key, value in self.properties.items()
                if key not in _WORKER_PROPERTIES
                and not (has_title_block and key.startswith("title_block_"))
            }
        )

    def quality(self, result: Mapping[str, Any]) -> dict[str, Any]:
        old = _map(self.old.get("quality"))
        sections: dict[str, dict[str, Any]] = {}
        for name, value in _map(self.extraction.get("sections")).items():
            sections[name] = _present(
                {
                    "status": value.get("status"),
                    "method": _text(value.get("method"), 255),
                    "found": value.get("records_found"),
                    "skipped": value.get("records_skipped"),
                    "confidence": value.get("confidence"),
                }
            )
        for name in ("geometry", "physical", "features", "assembly", "metadata"):
            if name in old:
                sections[name] = {**sections.get(name, {}), "status": old[name]}
        for name, state in _map(self.extraction.get("capabilities")).items():
            sections.setdefault(_CAPABILITY_SECTIONS.get(name, name), {"status": state})
        if "geometry" not in result and sections["geometry"]["status"] in {"complete", "partial"}:
            sections["geometry"]["status"] = "not_applicable"
        return {"sections": sections, "warnings": self.warnings}

    def native_rest(self) -> dict[str, Any]:
        drop = set(_CONSUMED_NATIVE)
        if _SNAPSHOT_MARKS <= self.native.keys():
            drop |= _RAW_SNAPSHOT
        rest = {
            k: v for k, v in self.native.items() if k not in drop and v not in (None, [], {}, "")
        }
        if len(json.dumps(rest, ensure_ascii=False).encode()) > NATIVE_LIMIT_BYTES:
            self.warn(
                "NATIVE_TOO_LARGE",
                "native",
                "The diagnostic data was too large and left out. The worker's file still has it.",
            )
            return {}
        return rest


def _component_rows(rows: list[Mapping[str, Any]], kind: str) -> list[Mapping[str, Any]]:
    """The occurrences without those that only show the model tree.

    Some documents list the file itself, its sketches, features and joints with the components.
    They say so with a node type, which the other documents do not have.
    """
    if not any(row.get("nodeType") for row in rows):
        return rows
    if kind == "part":
        return []
    left = {
        str(row.get("occurrenceId")): row
        for row in rows
        if _map(row.get("source")).get("occurrenceRole") != "navigation"
        and row.get("nodeType") not in {"reference", "joint", "feature"}
    }
    # A group that holds no component, such as the list of the joints.
    while True:
        holders = {str(row.get("parentOccurrenceId")) for row in left.values()}
        empty = {key for key, row in left.items() if row.get("nodeType") == "assembly"} - holders
        if not empty:
            break
        left = {key: row for key, row in left.items() if key not in empty}
    # The file, and one group that holds everything in it, are the assembly itself.
    for _level in range(2):
        top = [key for key, row in left.items() if row.get("parentOccurrenceId") not in left]
        if len(top) == 1 and left[top[0]].get("nodeType") == "assembly":
            del left[top[0]]
            left = {
                key: {**row, "parentOccurrenceId": None}
                if row.get("parentOccurrenceId") == top[0]
                else row
                for key, row in left.items()
            }
    return list(left.values())


class _Definitions:
    """Placements share a definition only when every fact about the part is the same."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self._ids: dict[str, str] = {}
        self._used: dict[str, int] = {}

    def id_of(self, definition: dict[str, Any]) -> str:
        facts = json.dumps(definition, sort_keys=True)
        if facts not in self._ids:
            base = definition["id"]
            number = self._used[base] = self._used.get(base, 0) + 1
            identity = base if number == 1 else f"{base}#{number}"
            self._ids[facts] = identity
            self.rows.append({**definition, "id": identity})
        return self._ids[facts]


def _unique(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for component in components:
        result.setdefault(component["id"], component)
    return list(result.values())
