"""Drawing and PMI questions (L2): dimensions, tolerances, GD&T, notes and title blocks.

Answers come only from the structured drawing records a CAD worker stored in the revision's
current metadata extraction (``metadata_json["drawings"]``, PartMetadata v1 section 13.2):
entities of type DIMENSION, TOLERANCE, GDT, ANNOTATION, VIEW, WELD and FINISH, and text
sections such as NOTES and TITLE_BLOCK. Today the Inventor and AutoCAD workers emit these for
drawing documents. A PDF without structured entities, and PMI inside 3D models, are not read.

Nothing is inferred: a dimension that is not recorded is reported as not found, and a
tolerance count is "unknown" when the worker did not report complete drawing coverage.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy.orm import Session

from modelryx.metadata.derived import _drawing_tolerance_count
from modelryx.models import Item, MetadataExtraction, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id

Focus = Literal["summary", "dimensions", "tolerances", "notes", "title_block"]
ENTITY_TYPES = ("DIMENSION", "TOLERANCE", "GDT", "ANNOTATION", "VIEW", "WELD", "FINISH")
MAX_ENTITIES = 40
MAX_SECTION_CHARS = 1200
VALUE_TOLERANCE_MM = 0.01

_NUMBER = re.compile(r"(?<![\w.])(?:ø|⌀|r)?\s*(\d+(?:\.\d+)?)\s*(mm|millimet(?:er|re)s?)?", re.I)
_TOLERANCE_WORDS = re.compile(
    r"\b(?:tolerances?|toleranced|gd&t|gdt|geometric tolerance|datums?|flatness|"
    r"perpendicularity|parallelism|position(?:al)? tolerance|runout|concentricity|pmi)\b",
    re.I,
)
_NOTES_WORDS = re.compile(r"\b(?:notes?|general notes|instructions?|remarks?)\b", re.I)
_TITLE_WORDS = re.compile(
    r"\b(?:title block|drawn by|checked by|approved by|designed by|drafted by|drawing number|"
    r"scale|sheet size|who (?:drew|drafted|checked|approved|designed|signed))\b",
    re.I,
)
_DIMENSION_WORDS = re.compile(
    r"\b(?:dimensions?|dimensioned|diameter|radius|length|width|thickness|sizes?|holes?)\b", re.I
)


def question_focus(message: str) -> Focus:
    if _TOLERANCE_WORDS.search(message):
        return "tolerances"
    if _TITLE_WORDS.search(message):
        return "title_block"
    if _NOTES_WORDS.search(message):
        return "notes"
    if _DIMENSION_WORDS.search(message):
        return "dimensions"
    return "summary"


def requested_values_mm(message: str) -> list[float]:
    """Explicit lengths in the question, such as "8 mm" or "Ø12.5"."""
    values = []
    for match in _NUMBER.finditer(message):
        prefix = match.group(0).strip()[:1].casefold()
        if match.group(2) or prefix in {"ø", "⌀"}:
            values.append(float(match.group(1)))
    return values[:5]


def _tolerance_number(value) -> float | None:
    """A finite number, also when a worker sent it as text; None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _signed(value: float) -> str:
    return f"{value:+g}" if value else "0"


def _tolerance_limits(upper, lower) -> str | None:
    """Upper and lower limits; text that is not a number, such as "H7", is quoted unchanged."""
    high, low = _tolerance_number(upper), _tolerance_number(lower)
    if high is not None and low is not None:
        return f"±{abs(high):g}" if abs(high + low) < 1e-12 else f"{_signed(high)}/{_signed(low)}"
    if high is not None and lower is None:
        return f"±{abs(high):g}"
    parts = []
    for value, number in ((upper, high), (lower, low)):
        text = _signed(number) if number is not None else str(value if value is not None else "")
        if text.strip():
            parts.append(text.strip()[:40])
    return "/".join(parts) or None


def _tolerance_text(entity: dict) -> str | None:
    tolerance = entity.get("tolerance")
    if isinstance(tolerance, dict):
        if tolerance.get("enabled") is False:
            return None
        limits = _tolerance_limits(tolerance.get("upper"), tolerance.get("lower"))
        if limits is not None:
            return limits
        text = tolerance.get("text") or tolerance.get("value")
        return str(text) if text not in (None, "") else None
    if isinstance(tolerance, (int, float)) and not isinstance(tolerance, bool):
        return f"±{abs(float(tolerance)):g}"
    if isinstance(tolerance, str) and tolerance.strip():
        return tolerance.strip()[:80]
    return None


@dataclass(frozen=True)
class DrawingEntity:
    drawing: str
    stable_id: str
    type: str
    page: int
    value: float | None
    unit: str | None
    text: str | None
    view: str | None
    tolerance: str | None
    symbol: str | None

    def describe(self) -> str:
        parts = [self.type.lower()]
        if self.value is not None:
            parts.append(f"{self.value:g}" + (f" {self.unit}" if self.unit else ""))
        if self.tolerance:
            parts.append(self.tolerance)
        if self.text and (self.value is None or self.text not in parts[1:]):
            parts.append(f'"{self.text}"')
        if self.symbol:
            parts.append(self.symbol.replace("_", " "))
        location = f"sheet {self.page}" + (f", view {self.view}" if self.view else "")
        return " ".join(parts) + f" ({location})"

    def data(self) -> dict:
        return {
            "drawing": self.drawing,
            "stable_id": self.stable_id,
            "type": self.type,
            "page": self.page,
            "value": self.value,
            "unit": self.unit,
            "text": self.text,
            "view": self.view,
            "tolerance": self.tolerance,
            "symbol": self.symbol,
        }


@dataclass
class DrawingReport:
    item: Item
    revision: Revision
    focus: Focus
    values_mm: list[float]
    unavailable_reason: str | None = None
    drawings: list[dict] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    entities: list[DrawingEntity] = field(default_factory=list)
    matched: list[DrawingEntity] = field(default_factory=list)
    sections: list[dict] = field(default_factory=list)
    tolerance_count: int | None = None
    truncated: bool = False

    def data(self) -> dict:
        return {
            "item_id": str(self.item.id),
            "revision_id": str(self.revision.id),
            "item_number": self.item.part_number,
            "revision_code": self.revision.revision_code,
            "focus": self.focus,
            "requested_values_mm": self.values_mm,
            "unavailable_reason": self.unavailable_reason,
            "drawings": self.drawings,
            "entity_counts": dict(self.counts),
            "verified_tolerance_count": self.tolerance_count,
            "entities": [entity.data() for entity in self.matched[:MAX_ENTITIES]],
            "sections": self.sections,
            "truncated": self.truncated or len(self.matched) > MAX_ENTITIES,
            "pmi_in_3d_models": "not extracted",
        }


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value, limit: int = 200) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


def drawing_report(
    db: Session, item: Item, revision: Revision, message: str = "", focus: Focus | None = None
) -> DrawingReport:
    """Callers must already have authorized ``revision``."""
    report = DrawingReport(
        item=item,
        revision=revision,
        focus=focus or question_focus(message),
        values_mm=requested_values_mm(message),
    )
    extraction = (
        db.get(MetadataExtraction, revision.current_metadata_extraction_id)
        if revision.current_metadata_extraction_id
        else None
    )
    if extraction is None or extraction.revision_id != revision.id:
        report.unavailable_reason = "no CAD metadata has been extracted for this revision"
        return report
    if extraction.status not in {"READY", "PARTIAL"}:
        report.unavailable_reason = "its CAD metadata extraction did not succeed"
        return report
    snapshot = latest_content_snapshot_id(db, revision.id)
    if extraction.snapshot_id is not None and snapshot != extraction.snapshot_id:
        report.unavailable_reason = "its metadata describes older content; reprocess the revision"
        return report
    metadata = extraction.metadata_json or {}
    drawings = [value for value in metadata.get("drawings") or [] if isinstance(value, dict)]
    if not drawings:
        report.unavailable_reason = "no structured drawing data is recorded for it"
        return report

    all_entities: list[dict] = []
    for drawing in drawings:
        name = _text(drawing.get("filename"), 255) or _text(drawing.get("stable_id"), 255) or ""
        entities = [value for value in drawing.get("entities") or [] if isinstance(value, dict)]
        all_entities.extend(entities)
        report.drawings.append(
            {
                "filename": name,
                "page_count": drawing.get("page_count"),
                "entity_count": len(entities),
            }
        )
        for entity in entities:
            kind = str(entity.get("type") or "UNKNOWN_ENTITY").upper()
            report.counts[kind] += 1
            properties = entity.get("properties")
            properties = properties if isinstance(properties, dict) else {}
            report.entities.append(
                DrawingEntity(
                    drawing=name,
                    stable_id=str(entity.get("stable_id") or "")[:255],
                    type=kind,
                    page=entity.get("page") if isinstance(entity.get("page"), int) else 1,
                    value=_number(entity.get("value")),
                    unit=_text(entity.get("unit"), 20),
                    text=_text(entity.get("text")),
                    view=_text(entity.get("view"), 100),
                    tolerance=_tolerance_text(entity),
                    symbol=_text(entity.get("symbol_kind") or properties.get("symbol_kind"), 60),
                )
            )
        for section in drawing.get("sections") or []:
            if not isinstance(section, dict):
                continue
            kind = str(section.get("kind") or "OTHER").upper()
            text = _text(section.get("text"), MAX_SECTION_CHARS)
            if text:
                report.sections.append(
                    {"drawing": name, "kind": kind, "page": section.get("page"), "text": text}
                )
    report.tolerance_count = _drawing_tolerance_count(metadata, all_entities)

    if report.values_mm:
        report.matched = [
            entity
            for entity in report.entities
            if entity.type == "DIMENSION"
            and entity.value is not None
            and (entity.unit in (None, "mm"))
            and any(abs(entity.value - value) <= VALUE_TOLERANCE_MM for value in report.values_mm)
        ]
    elif report.focus == "tolerances":
        report.matched = [
            entity
            for entity in report.entities
            if entity.type in {"TOLERANCE", "GDT"}
            or (entity.type == "DIMENSION" and entity.tolerance)
        ]
    elif report.focus in {"dimensions", "summary"}:
        report.matched = [entity for entity in report.entities if entity.type == "DIMENSION"]
    if report.focus in {"notes", "title_block"}:
        wanted = "NOTES" if report.focus == "notes" else "TITLE_BLOCK"
        report.sections = [section for section in report.sections if section["kind"] == wanted]
    else:
        report.sections = report.sections[:6]
    return report


def _bullets(entities: list[DrawingEntity]) -> list[str]:
    lines = [f"- {entity.describe()}" for entity in entities[:MAX_ENTITIES]]
    if len(entities) > MAX_ENTITIES:
        lines.append(f"- … and {len(entities) - MAX_ENTITIES} more")
    return lines


def render_drawing_report(report: DrawingReport) -> str:
    head = f"{report.item.part_number} revision {report.revision.revision_code}"
    if report.unavailable_reason:
        return (
            f"I can't answer drawing questions for {head}: {report.unavailable_reason}. "
            "Dimensions, tolerances and notes come from structured drawing data that the "
            "Inventor and AutoCAD workers extract from drawing files; a PDF alone and PMI "
            "inside 3D models are not read yet."
        )
    names = ", ".join(
        drawing["filename"]
        + (f" ({drawing['page_count']} sheet(s))" if drawing["page_count"] else "")
        for drawing in report.drawings
    )
    counts = (
        ", ".join(f"{count} {kind.lower()}" for kind, count in sorted(report.counts.items()))
        or "no annotations"
    )
    lines = [f"The drawing data for {head} ({names}) records {counts}."]

    if report.values_mm:
        asked = " and ".join(f"{value:g} mm" for value in report.values_mm)
        if report.matched:
            lines.append(f"Dimensions matching {asked}:")
            lines.extend(_bullets(report.matched))
        else:
            lines.append(
                f"No recorded dimension equals {asked} (within {VALUE_TOLERANCE_MM} mm). "
                "Dimensions the worker did not extract are not checked."
            )
    elif report.focus == "tolerances":
        known = (
            f"{report.tolerance_count} verified tolerance(s)"
            if report.tolerance_count is not None
            else "a tolerance count that is unknown (drawing coverage is incomplete)"
        )
        lines.append(f"It has {known}.")
        if report.matched:
            lines.append("Tolerances, GD&T frames and toleranced dimensions:")
            lines.extend(_bullets(report.matched))
        else:
            lines.append("No tolerance or GD&T entities are recorded.")
    elif report.focus in {"notes", "title_block"}:
        label = "notes" if report.focus == "notes" else "title block"
        if report.sections:
            for section in report.sections:
                lines.append(f"Drawing {label} (sheet {section['page']}): {section['text']}")
        else:
            lines.append(f"No {label} text is recorded.")
    else:
        if report.matched:
            lines.append("Recorded dimensions:")
            lines.extend(_bullets(report.matched))
        else:
            lines.append("No dimensions are recorded.")
    lines.append(
        "Values are as extracted from the drawing; dimensions the worker did not extract and "
        "PMI inside 3D models are not included."
    )
    return "\n".join(lines)
