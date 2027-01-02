"""Drawing and PMI questions (L2): dimensions, tolerances, GD&T, notes and title blocks.

Answers come only from what a CAD worker stored in the revision's current metadata extraction:

- ``metadata_json["drawings"]`` of PartMetadata: entities of type DIMENSION, GDT, DATUM, NOTE,
  VIEW, WELD and FINISH, the title block, and text sections such as NOTES and TITLE_BLOCK.
  Today the Inventor and AutoCAD workers emit these for drawing documents. A PDF
  without structured entities is not read.
- ``metadata_json["pmi"]``: what a CAD system placed on the 3D model. The STEP
  worker reads it from AP242 files, also from those of the Inventor worker.

Nothing is inferred: a dimension that is not recorded is reported as not found, and a
tolerance count is "unknown" when the worker did not report complete drawing coverage.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy.orm import Session

from modelryx.assistant.cad_views import (
    annotations_in,
    find_view,
    hidden_text,
    no_such_view,
    views_of,
)
from modelryx.metadata.derived import tolerance_count
from modelryx.metadata.reading import warning_text
from modelryx.models import Item, MetadataExtraction, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.model_annotations import (
    AnnotationQuery,
    annotation_lines,
    annotation_text,
    annotations_of,
    as_written,
    count_text,
    is_length,
    kind_counts,
    named_kinds,
)

Focus = Literal["summary", "dimensions", "tolerances", "notes", "title_block"]
MAX_ENTITIES = 40
# What a general answer lists as symbols. Some workers record a block or a cosmetic feature
# without saying what it is, which tells people nothing.
SYMBOLS = {"WELD", "FINISH"}
NAMED_SYMBOLS = {"COSMETIC", "OTHER"}
MAX_SECTION_CHARS = 1200
CUT = " … (cut)"
VALUE_TOLERANCE_MM = 0.01

_NUMBER = re.compile(r"(?<![\w.])(?:ø|⌀|r)?\s*(\d+(?:\.\d+)?)\s*(mm|millimet(?:er|re)s?)?", re.I)
_TOLERANCE_WORDS = re.compile(
    r"\b(?:tolerances?|toleranced|gd&t|gdt|geometric tolerance|datums?|flatness|"
    r"perpendicularity|parallelism|position(?:al)? tolerance|runout|concentricity)\b",
    re.I,
)
_BOTH_WORDS = re.compile(
    r"\bdimensions?(?:,| and| or) (?:the )?tolerances?\b|\btolerances?(?:,| and| or) "
    r"(?:the )?dimensions?\b",
    re.I,
)
_INCHES = re.compile(r"(?<![\w./])(?:ø|⌀)?\s*(\d*\.?\d+)[- ]?(?:inch(?:es)?\b|\"|″)", re.I)
_NAMES_DRAWING = re.compile(r"\b(?:drawings?|sheets?|title block)\b", re.I)
_NAMES_MODEL = re.compile(r"\b(?:pmi|3d|on (?:the|this) model)\b", re.I)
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
    if _BOTH_WORDS.search(message):
        return "summary"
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
    """Explicit lengths in the question, such as "8 mm", "Ø12.5" or "0.5 inch"."""
    values = [round(float(match.group(1)) * 25.4, 6) for match in _INCHES.finditer(message)]
    message = _INCHES.sub(" ", message)
    for match in _NUMBER.finditer(message):
        prefix = match.group(0).strip()[:1].casefold()
        if match.group(2) or prefix in {"ø", "⌀"}:
            values.append(float(match.group(1)))
    return values[:5]


def _signed(value: float) -> str:
    return f"{value:+g}" if value else "0"


def _tolerance_text(entity: dict) -> str | None:
    """The tolerance of a dimension, in the unit of ``entity``."""
    high, low = _number(entity.get("upper")), _number(entity.get("lower"))
    if high is not None and low is not None:
        return f"±{abs(high):g}" if abs(high + low) < 1e-12 else f"{_signed(high)}/{_signed(low)}"
    if high is not None or low is not None:
        return _signed(high if high is not None else low or 0)
    limits = [
        f"{name} {limit:g}"
        for name, key in (("min.", "minimum"), ("max.", "maximum"))
        if (limit := _number(entity.get(key))) is not None
    ]
    if limits:
        return " ".join(limits)
    text = entity.get("fit") or entity.get("tolerance_text")
    return str(text).strip()[:80] if text else None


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
    # Related drawings that the CAD worker could not export.
    failed_drawings: str | None = None
    drawings: list[dict] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    entities: list[DrawingEntity] = field(default_factory=list)
    matched: list[DrawingEntity] = field(default_factory=list)
    sections: list[dict] = field(default_factory=list)
    tolerance_count: int | None = None
    truncated: bool = False
    # Notes of the drawing that the answer leaves out.
    omitted_notes: int = 0
    # On the 3D model (PMI): which kinds were asked for, all there are, and those that match.
    query: AnnotationQuery = AnnotationQuery()
    annotations: list[dict] = field(default_factory=list)
    matched_annotations: list[dict] = field(default_factory=list)
    # The question is only about one of the two, and that one has something.
    only: Literal["drawing", "model"] | None = None
    names_drawing: bool = False
    # The views of the CAD file, the one that was asked about, or a name that none of them has.
    # With a view, ``annotations`` are only its own.
    views: list[dict] = field(default_factory=list)
    view: dict | None = None
    missing_view: str | None = None

    def data(self) -> dict:
        return {
            "item_id": str(self.item.id),
            "revision_id": str(self.revision.id),
            "item_number": self.item.part_number,
            "revision_code": self.revision.revision_code,
            "focus": self.focus,
            "requested_values_mm": self.values_mm,
            "unavailable_reason": self.unavailable_reason,
            "failed_drawings": self.failed_drawings,
            "drawings": self.drawings,
            "entity_counts": dict(self.counts),
            "verified_tolerance_count": self.tolerance_count,
            "entities": [entity.data() for entity in self.matched[:MAX_ENTITIES]],
            "sections": self.sections,
            "truncated": self.truncated or len(self.matched) > MAX_ENTITIES,
            "cad_views": [
                {
                    "name": view["name"],
                    "annotations": len(view.get("annotations") or []),
                    "cut": bool(view.get("section")),
                    "hidden_parts": len(view.get("hidden_parts") or []),
                }
                for view in self.views[:MAX_ENTITIES]
            ],
            "cad_view": self.view and self.view["name"],
            "missing_cad_view": self.missing_view,
            "model_annotations": {
                "counts": kind_counts(self.annotations),
                "matching": len(self.matched_annotations),
                "entries": [
                    {
                        "stable_id": str(entry.get("id") or "")[:255],
                        "type": entry.get("type"),
                        "kind": entry.get("subtype"),
                        "text": annotation_text(entry),
                        "hidden_in_cad": entry.get("hidden") is True,
                    }
                    for entry in self.matched_annotations[:MAX_ENTITIES]
                ],
                "truncated": len(self.matched_annotations) > MAX_ENTITIES,
            }
            if self.annotations
            else None,
        }


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value, limit: int = 200) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()[:limit]


def _section_text(value) -> str | None:
    """The text of a note or section. An ending shows that it was cut."""
    text = _text(value, MAX_SECTION_CHARS + 1)
    if text and len(text) > MAX_SECTION_CHARS:
        return text[: MAX_SECTION_CHARS - len(CUT)] + CUT
    return text


def current_metadata(db: Session, revision: Revision) -> tuple[dict | None, str | None]:
    """What the CAD worker recorded for the current content, or why there is nothing."""
    extraction = (
        db.get(MetadataExtraction, revision.current_metadata_extraction_id)
        if revision.current_metadata_extraction_id
        else None
    )
    if extraction is None or extraction.revision_id != revision.id:
        return None, "no CAD metadata has been extracted for this revision"
    if extraction.status not in {"READY", "PARTIAL"}:
        return None, "its CAD metadata extraction did not succeed"
    snapshot = latest_content_snapshot_id(db, revision.id)
    if extraction.snapshot_id is not None and snapshot != extraction.snapshot_id:
        return None, "its metadata describes older content; reprocess the revision"
    return extraction.metadata_json or {}, None


def _match_annotations(report: DrawingReport) -> list[dict]:
    """What the question asks for, of the annotations on the 3D model."""
    found = report.query.find(report.annotations)
    if report.values_mm:
        return [
            entry
            for entry in found
            if (report.query.kinds or entry.get("type") == "DIMENSION")
            and is_length(entry, report.values_mm, VALUE_TOLERANCE_MM)
        ]
    if report.query.kinds or report.focus == "summary":
        return found
    kinds: dict[str, tuple[str, ...]] = {
        "tolerances": ("geometric_tolerance", "toleranced_dimension"),
        "dimensions": ("dimension",),
        "notes": ("note",),
    }
    return AnnotationQuery(kinds[report.focus]).find(found) if report.focus in kinds else []


def drawing_report(
    db: Session,
    item: Item,
    revision: Revision,
    message: str = "",
    focus: Focus | None = None,
    kinds: tuple[str, ...] | None = None,
    view: str | None = None,
) -> DrawingReport:
    """Callers must already have authorized ``revision``. ``view`` is one of the CAD file."""
    report = DrawingReport(
        item=item,
        revision=revision,
        focus=focus or question_focus(message),
        values_mm=requested_values_mm(message),
        query=AnnotationQuery(named_kinds(message) if kinds is None else kinds),
    )
    metadata, report.unavailable_reason = current_metadata(db, revision)
    if metadata is None:
        return report
    drawings = [value for value in metadata.get("drawings") or [] if isinstance(value, dict)]
    report.annotations = annotations_of(metadata)
    report.failed_drawings = warning_text(metadata, "RELATED_DRAWINGS_INCOMPLETE")
    if not drawings and not report.annotations:
        report.unavailable_reason = (
            "no structured drawing data is recorded for it, and no dimensions, tolerances or notes "
            "on a 3D model (PMI)"
        )
        return report
    report.views = views_of(metadata) if report.annotations else []
    if view is not None:
        report.view = find_view(report.views, view)
        if report.view:
            report.annotations = annotations_in(report.view, report.annotations)
            report.only = "model"
        elif report.views or not drawings:
            report.missing_view = view
            return report
        # Otherwise it can be a view of the drawing, which the answer names with each entry.
    report.names_drawing = bool(_NAMES_DRAWING.search(message))
    if report.view:
        pass
    elif drawings and report.names_drawing:
        report.only = "drawing"
    elif report.annotations and _NAMES_MODEL.search(message):
        report.only = "model"
    if report.only != "drawing":
        report.matched_annotations = _match_annotations(report)

    notes: list[dict] = []
    for drawing in drawings:
        name = _text(drawing.get("filename"), 255) or _text(drawing.get("id"), 255) or ""
        # The answer has the numbers of the drawing, also when that is in inches.
        entities = [as_written(value) for value in drawing.get("entities") or []]
        report.drawings.append(
            {
                "filename": name,
                "page_count": drawing.get("page_count"),
                "entity_count": len(entities),
            }
        )
        for entity in entities:
            kind = str(entity.get("type") or "OTHER").upper()
            report.counts[kind] += 1
            report.entities.append(
                DrawingEntity(
                    drawing=name,
                    stable_id=str(entity.get("id") or "")[:255],
                    type=kind,
                    page=entity.get("page") if isinstance(entity.get("page"), int) else 1,
                    value=_number(entity.get("value")),
                    unit=_text(entity.get("unit"), 20),
                    text=_text(entity.get("text")),
                    view=_text(entity.get("view"), 100),
                    tolerance=_tolerance_text(entity),
                    symbol=_text(entity.get("subtype"), 60),
                )
            )
            # Workers record a table as a note too, but its title is not one.
            if kind == "NOTE" and entity.get("subtype") != "table":
                if text := _section_text(entity.get("text")):
                    page = report.entities[-1].page
                    notes.append({"drawing": name, "kind": "NOTES", "page": page, "text": text})
        for section in drawing.get("sections") or []:
            if not isinstance(section, dict):
                continue
            kind = str(section.get("kind") or "OTHER").upper()
            text = _section_text(section.get("text"))
            if text:
                report.sections.append(
                    {"drawing": name, "kind": kind, "page": section.get("page"), "text": text}
                )
        block = "; ".join(f"{key}: {text}" for key, text in drawing.get("title_block", {}).items())
        if block and all(
            (section["drawing"], section["kind"]) != (name, "TITLE_BLOCK")
            for section in report.sections
        ):
            report.sections.append(
                {
                    "drawing": name,
                    "kind": "TITLE_BLOCK",
                    "page": 1,
                    "text": block[:MAX_SECTION_CHARS],
                }
            )
    report.tolerance_count = tolerance_count(metadata)

    if report.values_mm:
        report.matched = [
            entity
            for entity in report.entities
            if entity.type == "DIMENSION"
            and is_length(
                {"value": entity.value, "unit": entity.unit}, report.values_mm, VALUE_TOLERANCE_MM
            )
        ]
    elif report.focus == "tolerances":
        report.matched = [
            entity
            for entity in report.entities
            if entity.type in {"GDT", "DATUM"}
            or (entity.type == "DIMENSION" and entity.tolerance)
        ]
        # Not every worker says what kind of tolerance a frame has.
        report.matched = _of_kinds(report.matched, report.query) or report.matched
    elif report.focus == "summary":
        report.matched = [
            entity for entity in report.entities if entity.type in {"DIMENSION", "GDT"}
        ]
    elif report.focus == "dimensions":
        report.matched = [entity for entity in report.entities if entity.type == "DIMENSION"]
    if report.focus == "notes":
        # Some exporters provide individual note entities without a notes section.
        recorded = {
            (section["drawing"], section["page"], section["text"])
            for section in report.sections
            if section["kind"] == "NOTES"
        }
        shown = len(recorded)
        for note in notes:
            key = (note["drawing"], note["page"], note["text"])
            if key in recorded:
                continue
            recorded.add(key)
            if shown < MAX_ENTITIES:
                shown += 1
                report.sections.append(note)
            else:
                report.omitted_notes += 1
        report.truncated = report.omitted_notes > 0
    if report.focus in {"notes", "title_block"}:
        wanted = "NOTES" if report.focus == "notes" else "TITLE_BLOCK"
        report.sections = [section for section in report.sections if section["kind"] == wanted]
    else:
        report.sections = report.sections[:6]
    return report


def _of_kinds(entities: list[DrawingEntity], query: AnnotationQuery) -> list[DrawingEntity]:
    """Drawing records say their kind in their words, such as "Flatness 0.05"."""
    words = [kind.replace("_", " ") for kind in query.kinds]
    return [
        entity
        for entity in entities
        if any(
            word in f"{entity.symbol or ''} {entity.text or ''}".replace("_", " ").casefold()
            for word in words
        )
    ]


def _bullets(lines: list[str], limit: int = MAX_ENTITIES, more: str = "") -> list[str]:
    shown = [f"- {line}" for line in lines[:limit]]
    if len(lines) > limit:
        shown.append(f"- … and {len(lines) - limit:,} more{more}")
    return shown


def _render_annotations(report: DrawingReport, *, shown: bool) -> list[str]:
    """What the 3D model says. If it is shown there, a few lines are enough."""
    head = f"{report.item.part_number} revision {report.revision.revision_code}"
    if report.view:
        name = report.view["name"]
        cut = ", with a cut" if report.view.get("section") else ""
        shows = count_text(report.annotations) or "nothing that is recorded"
        lines = [f'View "{name}" in the CAD file of {head} shows {shows}{cut}.']
        if hidden := hidden_text(report.view):
            lines[0] += f" It hides {hidden}."
    else:
        lines = [f"The 3D model of {head} has {count_text(report.annotations)}."]
    where = "in this view" if report.view else "on the 3D model"
    found = report.matched_annotations
    values = " or ".join(f"{value:g} mm" for value in report.values_mm)
    focus = {
        "tolerances": "tolerances",
        "dimensions": "dimensions",
        "notes": "notes",
        "title_block": "title block",
    }.get(report.focus, "dimensions, tolerances or notes")
    # What the question names, but the model does not have.
    missing = [kind for kind in report.query.kinds if not AnnotationQuery((kind,)).find(found)]
    if found:
        there = AnnotationQuery(tuple(kind for kind in report.query.kinds if kind not in missing))
        what = there.describe() if there.kinds else focus.replace(" or ", " and ")
        title = f"{what[0].upper()}{what[1:]} {where}"
        lines.append(f"{title}, {values}:" if values else f"{title}:")
        limit = 10 if shown else MAX_ENTITIES
        if report.view:
            # The view shows them, also if the CAD system hides them elsewhere.
            found = [{**entry, "hidden": False} for entry in found]
        found = sorted(found, key=lambda entry: entry.get("hidden") is True)
        lines.extend(
            _bullets(annotation_lines(found), limit, " in the list next to it" if shown else "")
        )
        if missing and not values:
            lines.append(f"It has no {AnnotationQuery(tuple(missing)).describe(0)}.")
    elif values:
        what = report.query.describe(1) if report.query.kinds else "dimension"
        place = "in" if report.view else "on"
        lines.append(f"No {what} {place} it equals {values} (within {VALUE_TOLERANCE_MM} mm).")
    else:
        lines.append(f"It has no {report.query.describe(0) if report.query.kinds else focus}.")
    ending = "Values are as written in the CAD file."
    if found and (report.focus == "notes" or report.query.kinds == ("note",)):
        ending = "These are the notes of the CAD file, not those that people write in Modelryx."
    if report.item.part_type == "ASSEMBLY":
        ending += " What is on the single parts is not included; open them to ask about it."
    return [*lines, ending]


def render_drawing_report(report: DrawingReport, *, shown: bool = False) -> str:
    """``shown`` says that the 3D view shows what matches."""
    head = f"{report.item.part_number} revision {report.revision.revision_code}"
    if report.unavailable_reason and report.failed_drawings:
        return (
            f"I can't answer this for {head}: its related drawings could not all be read, and no "
            f"other dimensions, tolerances or notes are recorded. {report.failed_drawings} "
            "Check that these drawings open in the CAD system, then generate the metadata and "
            "preview again."
        )
    if report.unavailable_reason:
        return (
            f"I can't answer this for {head}: {report.unavailable_reason}. "
            "Dimensions, tolerances and notes come from drawing files that the Inventor and "
            "AutoCAD workers read, and from 3D models: STEP files (AP242) and Inventor models that "
            "have them. They are not read from a PDF alone. A model that was uploaded before "
            "Modelryx could read them needs a new preview."
        )
    if report.missing_view is not None:
        return no_such_view(report.missing_view, report.views)
    lines = []
    if report.drawings and report.only != "model":
        lines += _render_drawings(report, head)
    elif _asks_for_drawing(report):
        lines.append(
            f"The related drawings could not all be read. {report.failed_drawings}"
            if report.failed_drawings
            else "No structured drawing data is recorded for this revision."
        )
    if report.annotations and report.only != "drawing":
        lines += _render_annotations(report, shown=shown)
    return "\n".join(lines)


def render_cad_views(report: DrawingReport) -> str:
    """The views of the CAD file, by name."""
    head = f"{report.item.part_number} revision {report.revision.revision_code}"
    count = len(report.views)
    if not count:
        return (
            f"The CAD file of {head} has no views with dimensions and tolerances that Modelryx "
            "knows. They are read from STEP files (AP242), and from Inventor for design views with "
            "Publish on. An older preview has to be generated again."
        )
    lines = [
        f'"{view["name"]}": {len(view.get("annotations") or []):,} '
        f"annotation{'' if len(view.get('annotations') or []) == 1 else 's'}"
        + (", with a cut" if view.get("section") else "")
        for view in report.views
    ]
    return "\n".join(
        [
            f"The CAD file of {head} has {count:,} view{'' if count == 1 else 's'} with dimensions "
            "and tolerances:",
            *_bullets(lines),
            f'Ask for example "show view {report.views[0]["name"]}". Views that people saved in '
            "Modelryx are in the list Views of the 3D preview.",
        ]
    )


def _asks_for_drawing(report: DrawingReport) -> bool:
    return not report.drawings and (report.names_drawing or report.focus == "title_block")


def _render_drawings(report: DrawingReport, head: str) -> list[str]:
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
    if report.failed_drawings:
        lines.append(f"Some related drawings are missing here. {report.failed_drawings}")
    if report.focus == "summary" and not report.values_mm:
        symbols = [
            entity.describe()
            for entity in report.entities
            if entity.type in SYMBOLS or (entity.type in NAMED_SYMBOLS and entity.symbol)
        ]
        if symbols:
            lines.append("Recorded drawing symbols:")
            lines.extend(_bullets(symbols))
    matched = [entity.describe() for entity in report.matched]

    if report.values_mm:
        asked = " and ".join(f"{value:g} mm" for value in report.values_mm)
        if report.matched:
            lines.append(f"Dimensions matching {asked}:")
            lines.extend(_bullets(matched))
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
            lines.extend(_bullets(matched))
        else:
            lines.append("No tolerance or GD&T entities are recorded.")
    elif report.focus in {"notes", "title_block"}:
        label = "notes" if report.focus == "notes" else "title block"
        if report.sections:
            for section in report.sections:
                lines.append(f"Drawing {label} (sheet {section['page']}): {section['text']}")
            if report.omitted_notes:
                plural = "" if report.omitted_notes == 1 else "s"
                lines.append(f"… and {report.omitted_notes:,} more note{plural} on the drawing.")
        else:
            lines.append(f"No {label} text is recorded.")
    else:
        if report.matched:
            both = any(entity.type != "DIMENSION" for entity in report.matched)
            lines.append(f"Recorded dimensions{' and tolerances' if both else ''}:")
            lines.extend(_bullets(matched))
        else:
            lines.append("No dimensions are recorded.")
    lines.append(
        "Values are as extracted from the drawing; dimensions the worker did not extract are not "
        "included."
    )
    if not report.annotations and report.only != "drawing":
        lines.append("No dimensions or tolerances on a 3D model (PMI) are recorded.")
    return lines
