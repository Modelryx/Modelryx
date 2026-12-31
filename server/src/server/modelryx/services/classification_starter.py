"""A starter class tree for common ISO and DIN standard parts (part classification C5).

An administrator loads it once from Administration > Classification and changes it from there
like any other class. Loading again adds only what is missing: a class whose code exists is
kept as it is, with its attributes, and its new subclasses are added under it. The tree holds
classes and attributes only, no parts and no vendor data.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from modelryx.models import PartClass, PartClassAttribute
from modelryx.services.classification import ClassTree

METRIC_THREADS = ["M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10", "M12", "M16", "M20", "M24"]


def _enum(key, label, values, required=False):
    return {
        "key": key,
        "label": label,
        "data_type": "ENUM",
        "allowed": values,
        "required": required,
    }


def _mm(key, label, required=False):
    return {"key": key, "label": label, "data_type": "NUMBER", "unit": "mm", "required": required}


def _text(key, label):
    return {"key": key, "label": label, "data_type": "TEXT"}


# (code, parent code, name, description, attributes). Parents come before their children.
STARTER_TREE: list[tuple[str, str | None, str, str, list[dict]]] = [
    (
        "FAST",
        None,
        "Fasteners",
        "Screws, nuts, washers, pins and retaining rings.",
        [
            _enum(
                "material",
                "Material",
                [
                    "Steel",
                    "Stainless steel A2",
                    "Stainless steel A4",
                    "Brass",
                    "Aluminium",
                    "Plastic",
                ],
            ),
            _enum(
                "surface",
                "Surface",
                ["Plain", "Zinc plated", "Black oxide", "Hot-dip galvanized"],
            ),
        ],
    ),
    (
        "FAST.SCREW",
        "FAST",
        "Screws",
        "Metric screws and bolts.",
        [
            _enum("thread", "Thread", METRIC_THREADS, required=True),
            _mm("length", "Length", required=True),
            _enum(
                "property_class",
                "Property class",
                ["4.8", "8.8", "10.9", "12.9", "A2-70", "A4-70", "A4-80"],
            ),
        ],
    ),
    (
        "FAST.SCREW.ISO4762",
        "FAST.SCREW",
        "Socket head cap screw (ISO 4762 / DIN 912)",
        "Hexagon socket head cap screw.",
        [],
    ),
    (
        "FAST.SCREW.ISO4017",
        "FAST.SCREW",
        "Hex head screw (ISO 4017 / DIN 933)",
        "Hexagon head screw, threaded to the head.",
        [],
    ),
    (
        "FAST.SCREW.ISO4014",
        "FAST.SCREW",
        "Hex head bolt (ISO 4014 / DIN 931)",
        "Hexagon head bolt with a plain shank.",
        [],
    ),
    (
        "FAST.SCREW.ISO10642",
        "FAST.SCREW",
        "Countersunk socket screw (ISO 10642 / DIN 7991)",
        "Hexagon socket countersunk head screw.",
        [],
    ),
    (
        "FAST.SCREW.ISO7380",
        "FAST.SCREW",
        "Button head socket screw (ISO 7380)",
        "Hexagon socket button head screw.",
        [],
    ),
    (
        "FAST.SCREW.ISO4026",
        "FAST.SCREW",
        "Set screw (ISO 4026 / DIN 913)",
        "Hexagon socket set screw with flat point.",
        [],
    ),
    (
        "FAST.NUT",
        "FAST",
        "Nuts",
        "Metric nuts.",
        [
            _enum("thread", "Thread", METRIC_THREADS, required=True),
            _enum("property_class", "Property class", ["5", "8", "10", "12", "A2-70", "A4-70"]),
        ],
    ),
    (
        "FAST.NUT.ISO4032",
        "FAST.NUT",
        "Hex nut (ISO 4032 / DIN 934)",
        "Hexagon nut, style 1.",
        [],
    ),
    (
        "FAST.NUT.ISO7040",
        "FAST.NUT",
        "Lock nut (ISO 7040 / DIN 982)",
        "Prevailing torque hexagon nut with a nylon insert.",
        [],
    ),
    (
        "FAST.NUT.ISO4035",
        "FAST.NUT",
        "Thin hex nut (ISO 4035 / DIN 439)",
        "Hexagon thin nut (jam nut).",
        [],
    ),
    (
        "FAST.WASHER",
        "FAST",
        "Washers",
        "Plain washers.",
        [
            _enum("nominal_size", "Nominal size", METRIC_THREADS, required=True),
            _mm("inner_diameter", "Inner diameter"),
            _mm("outer_diameter", "Outer diameter"),
            _mm("thickness", "Thickness"),
        ],
    ),
    (
        "FAST.WASHER.ISO7089",
        "FAST.WASHER",
        "Plain washer (ISO 7089 / DIN 125)",
        "Plain washer, normal series.",
        [],
    ),
    (
        "FAST.WASHER.ISO7093",
        "FAST.WASHER",
        "Large washer (ISO 7093 / DIN 9021)",
        "Plain washer, large series.",
        [],
    ),
    (
        "FAST.PIN",
        "FAST",
        "Pins",
        "Dowel and spring pins.",
        [_mm("diameter", "Diameter", required=True), _mm("length", "Length", required=True)],
    ),
    (
        "FAST.PIN.ISO8734",
        "FAST.PIN",
        "Dowel pin (ISO 8734 / DIN 6325)",
        "Hardened parallel pin.",
        [],
    ),
    (
        "FAST.PIN.ISO8752",
        "FAST.PIN",
        "Spring pin (ISO 8752 / DIN 1481)",
        "Slotted spring pin, heavy duty.",
        [],
    ),
    (
        "FAST.RING",
        "FAST",
        "Retaining rings",
        "Circlips for shafts and bores.",
        [_mm("nominal_diameter", "Shaft or bore diameter", required=True)],
    ),
    (
        "FAST.RING.DIN471",
        "FAST.RING",
        "Retaining ring for shafts (DIN 471)",
        "External circlip.",
        [],
    ),
    (
        "FAST.RING.DIN472",
        "FAST.RING",
        "Retaining ring for bores (DIN 472)",
        "Internal circlip.",
        [],
    ),
    (
        "BEAR",
        None,
        "Bearings",
        "Rolling bearings.",
        [
            _mm("bore", "Bore", required=True),
            _mm("outer_diameter", "Outer diameter", required=True),
            _mm("width", "Width"),
            _enum("seal", "Seal", ["Open", "ZZ (shielded)", "2RS (sealed)"]),
            _text("designation", "Designation"),
        ],
    ),
    (
        "BEAR.BALL",
        "BEAR",
        "Deep groove ball bearing (ISO 15)",
        "Single row deep groove ball bearing, for example 6204.",
        [],
    ),
    (
        "BEAR.ROLLER",
        "BEAR",
        "Cylindrical roller bearing (ISO 15)",
        "Single row cylindrical roller bearing, for example NU 204.",
        [],
    ),
    (
        "KEY",
        None,
        "Shaft keys",
        "Keys that connect a shaft and a hub.",
        [
            _mm("width", "Width", required=True),
            _mm("height", "Height", required=True),
            _mm("length", "Length", required=True),
        ],
    ),
    (
        "KEY.DIN6885",
        "KEY",
        "Parallel key (DIN 6885 / ISO 773)",
        "Parallel key, form A.",
        [],
    ),
    (
        "SEAL",
        None,
        "Seals",
        "Static and dynamic seals.",
        [_enum("seal_material", "Material", ["NBR", "FKM", "EPDM", "Silicone", "PTFE"])],
    ),
    (
        "SEAL.ORING",
        "SEAL",
        "O-ring (ISO 3601)",
        "O-ring, sized by inner diameter and cross-section.",
        [
            _mm("inner_diameter", "Inner diameter", required=True),
            _mm("cross_section", "Cross-section", required=True),
        ],
    ),
]


@dataclass
class StarterResult:
    created_classes: list[str] = field(default_factory=list)
    kept_classes: list[str] = field(default_factory=list)
    created_attributes: int = 0
    # Attributes left out because the key is already used on the class's path.
    skipped_attributes: list[str] = field(default_factory=list)


def load_starter_tree(db: Session, actor_id: uuid.UUID) -> StarterResult:
    """Add the classes and attributes of :data:`STARTER_TREE` that are missing. No commit."""
    result = StarterResult()
    tree = ClassTree.load(db)
    by_code = {row.code: row for row in tree.classes.values()}
    now = datetime.now(UTC)
    for order, (code, parent_code, name, description, attributes) in enumerate(STARTER_TREE):
        if code in by_code:
            result.kept_classes.append(code)
            continue
        parent = by_code.get(parent_code) if parent_code else None
        row = PartClass(
            id=uuid.uuid4(),
            code=code,
            name=name,
            description=description,
            parent_id=parent.id if parent else None,
            is_active=True,
            sort_order=order,
            created_by=actor_id,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        by_code[code] = row
        tree.classes[row.id] = row
        result.created_classes.append(code)
        taken = tree.keys_on_path_and_below(row.id)
        for position, spec in enumerate(attributes):
            if spec["key"] in taken:
                result.skipped_attributes.append(f"{code}.{spec['key']}")
                continue
            attribute = PartClassAttribute(
                id=uuid.uuid4(),
                class_id=row.id,
                key=spec["key"],
                label=spec["label"],
                data_type=spec["data_type"],
                unit=spec.get("unit"),
                allowed_values=spec.get("allowed") or [],
                required=spec.get("required", False),
                sort_order=position,
            )
            db.add(attribute)
            tree.attributes.setdefault(row.id, []).append(attribute)
            taken.add(spec["key"])
            result.created_attributes += 1
    db.flush()
    return result
