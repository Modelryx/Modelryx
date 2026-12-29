"""The dimensions, tolerances, datums and notes on a 3D model (PMI), as words and by their kinds.

They are the list ``pmi`` of PartMetadata. The 3D preview writes them in the same
way (``front/src/pages/pmiText.ts``). See docs/architecture/model-pmi.md.
"""

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, get_args

MM_PER_UNIT = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "inch": 25.4, "ft": 304.8}

GeometricTolerance = Literal[
    "position", "flatness", "straightness", "roundness", "cylindricity", "parallelism",
    "perpendicularity", "angularity", "surface_profile", "line_profile", "circular_runout",
    "total_runout", "concentricity", "coaxiality", "symmetry",
]  # fmt: skip
OtherKind = Literal[
    "dimension", "toleranced_dimension", "basic_dimension", "diameter", "radius", "angle",
    "geometric_tolerance", "datum", "note",
]  # fmt: skip
AnnotationKind = OtherKind | GeometricTolerance
GEOMETRIC_TOLERANCES: tuple[str, ...] = get_args(GeometricTolerance)

_NAMES = {
    "toleranced_dimension": "dimension with a tolerance",
    "basic_dimension": "basic dimension",
    "geometric_tolerance": "geometric tolerance",
    "surface_profile": "surface profile tolerance",
    "line_profile": "line profile tolerance",
    "other": "other symbol",
    **{kind: kind for kind in ("dimension", "diameter", "radius", "angle", "datum", "note")},
}
_PLURALS = {"toleranced_dimension": "dimensions with a tolerance", "radius": "radii"}
_TYPES = {
    "DIMENSION": "dimension",
    "GDT": "geometric_tolerance",
    "DATUM": "datum",
    "NOTE": "note",
}


def kind_name(kind: str, count: int = 2) -> str:
    name = _NAMES.get(kind) or f"{kind.replace('_', ' ')} tolerance"
    return name if count == 1 else _PLURALS.get(kind, f"{name}s")


def listed(words: list[str], last: str = "and") -> str:
    return f" {last} ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def annotations_of(metadata: dict | None) -> list[dict]:
    entries = (metadata or {}).get("pmi")
    return [entry for entry in entries or [] if isinstance(entry, dict)]


@dataclass(frozen=True)
class AnnotationQuery:
    """Annotations of any of these kinds; without kinds, all."""

    kinds: tuple[str, ...] = ()

    def find(self, entries: Iterable[dict]) -> list[dict]:
        return [
            entry
            for entry in entries
            if not self.kinds or any(_is(entry, kind) for kind in self.kinds)
        ]

    def describe(self, count: int = 2) -> str:
        """Such as "position tolerances", to follow a number."""
        if not self.kinds:
            return "annotation" if count == 1 else "annotations"
        return listed([kind_name(kind, count) for kind in self.kinds], "and" if count > 1 else "or")


def _is(entry: dict, kind: str) -> bool:
    type_, subtype = str(entry.get("type")), str(entry.get("subtype") or "")
    if kind in GEOMETRIC_TOLERANCES:
        return type_ == "GDT" and subtype == kind
    if kind in {"geometric_tolerance", "datum", "note"}:
        return _TYPES.get(type_) == kind
    if type_ != "DIMENSION":
        return False
    if kind == "toleranced_dimension":
        limits = ("fit", "lower", "upper", "minimum", "maximum")
        return any(entry.get(name) not in (None, "") for name in limits)
    if kind == "basic_dimension":
        return entry.get("basic") is True
    if kind == "angle":
        return subtype.startswith("angle") or entry.get("unit") == "deg"
    # "Diameter" also means "spherical_diameter".
    return kind == "dimension" or subtype.endswith(kind)


# ------------------------------------------------------------------ in questions

_TOLERANCE = r"(?: tolerances?| callouts?)"
_DIMENSION = r" dimensions?"
# What can also be a word in the name of a part, such as "position", needs "tolerance" after it.
_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (rf"(?:true )?position(?:al)?{_TOLERANCE}", ("position",)),
    (rf"flatness{_TOLERANCE}?", ("flatness",)),
    (rf"straightness{_TOLERANCE}?", ("straightness",)),
    (rf"(?:roundness|circularity){_TOLERANCE}?", ("roundness",)),
    (rf"cylindricity{_TOLERANCE}?", ("cylindricity",)),
    (rf"parallelism{_TOLERANCE}?", ("parallelism",)),
    (rf"(?:perpendicularity|squareness){_TOLERANCE}?", ("perpendicularity",)),
    (rf"angularity{_TOLERANCE}?", ("angularity",)),
    (rf"surface profile{_TOLERANCE}|profile of (?:a |the )?surface", ("surface_profile",)),
    (rf"line profile{_TOLERANCE}|profile of (?:a |the )?line", ("line_profile",)),
    (rf"profile{_TOLERANCE}", ("surface_profile", "line_profile")),
    (rf"circular run-?out{_TOLERANCE}?", ("circular_runout",)),
    (rf"total run-?out{_TOLERANCE}?", ("total_runout",)),
    (rf"run-?out{_TOLERANCE}?", ("circular_runout", "total_runout")),
    (rf"concentricity{_TOLERANCE}?", ("concentricity",)),
    (rf"coaxiality{_TOLERANCE}?", ("coaxiality",)),
    (rf"symmetry{_TOLERANCE}", ("symmetry",)),
    (rf"geometric(?:al)?{_TOLERANCE}|gd ?& ?t|gd and t|gdt", ("geometric_tolerance",)),
    (
        rf"toleranced{_DIMENSION}|dimensional tolerances?|dimensions with (?:a )?tolerances?|"
        r"size tolerances?",
        ("toleranced_dimension",),
    ),
    (rf"(?:basic|theoretically exact){_DIMENSION}", ("basic_dimension",)),
    (rf"diameters|diameter(?:{_DIMENSION}|{_TOLERANCE})", ("diameter",)),
    (rf"radii|radius(?:{_DIMENSION}|{_TOLERANCE})", ("radius",)),
    (rf"(?:angular|angle)(?:{_DIMENSION}|{_TOLERANCE})", ("angle",)),
    (r"datums?(?: features?| targets?)?", ("datum",)),
)
_KINDS = tuple((re.compile(rf"\b(?:{words})(?!\w)", re.I), kinds) for words, kinds in _WORDS)


def _take_kinds(text: str) -> tuple[tuple[str, ...], str]:
    """The kinds that the text names, in its order, and what is left of it."""
    found: list[tuple[int, tuple[str, ...]]] = []
    for pattern, kinds in _KINDS:
        found.extend((match.start(), kinds) for match in pattern.finditer(text))
        # "Total runout" is not all runout. The places of the other words stay the same.
        text = pattern.sub(lambda match: " " * len(match.group()), text)
    names = [kind for _, kinds in sorted(found) for kind in kinds]
    return tuple(dict.fromkeys(names)), text


def named_kinds(message: str) -> tuple[str, ...]:
    """The kinds of annotations that a question names, such as position tolerances."""
    return _take_kinds(message)[0]


_ON_THE_MODEL = re.compile(
    r"\s+(?:on|in|of|from|to) (?:the |this )?(?:3d )?(?:model|part|assembly|view|preview)\Z"
)
_FILLER = re.compile(r"\A(?:(?:all|any|only|just|of|the|its|these|those)\b\s*)+")
_ALL = {"pmi", "3d pmi", "annotations", "3d annotations", "cad annotations", "pmi annotations"}
_GROUPS = {
    "dimension": ("dimension",),
    "dimensions": ("dimension",),
    "tolerances": ("geometric_tolerance", "toleranced_dimension"),
    # The notes that people write in Modelryx are something else.
    "pmi notes": ("note",),
    "cad notes": ("note",),
}
_JOINED = re.compile(r"\s*(?:,|&|\band\b|\bor\b|\bplus\b)\s*")


def parse_annotations(text: str) -> AnnotationQuery | None:
    """Which annotations a text in small letters names, if it names nothing else."""
    kinds, rest = _take_kinds(_ON_THE_MODEL.sub("", text.strip()))
    everything = False
    for piece in _JOINED.split(rest):
        piece = _FILLER.sub("", piece.strip()).strip()
        if piece in _ALL:
            everything = True
        elif piece in _GROUPS:
            kinds += _GROUPS[piece]
        elif piece:
            return None
    if everything:
        return AnnotationQuery()
    if "dimension" in kinds:
        kinds = tuple(kind for kind in kinds if kind != "toleranced_dimension")
    return AnnotationQuery(tuple(dict.fromkeys(kinds))) if kinds else None


# ------------------------------------------------------------------ as words

_PREFIXES = {
    "diameter": "Ø ",
    "radius": "R ",
    "spherical_diameter": "SØ ",
    "spherical_radius": "SR ",
}
_ZONES = {"diameter": "Ø ", "spherical": "SØ "}
_KIND_TEXT = {
    "line_profile": "Profile of a line",
    "surface_profile": "Profile of a surface",
    "geometric": "Tolerance",
}
_LETTERS = {
    "maximum_material_requirement": "Ⓜ",
    "maximum_material_condition": "Ⓜ",
    "least_material_requirement": "Ⓛ",
    "least_material_condition": "Ⓛ",
    "reciprocity_requirement": "Ⓡ",
    "free_state": "Ⓕ",
    "tangent_plane": "Ⓣ",
}


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _rounded(value: float, places: int) -> str:
    """Half a digit counts up, also where a computer stores 0.2375 as slightly less."""
    return f"{math.floor((value + 1e-12) * 10**places + 0.5) / 10**places:.{places}f}"


def number_text(value: float, decimals: int | None = None) -> str:
    """With the decimals of the file, and more of them until the number is right within 2%."""
    if decimals is None:
        return f"{value:.6g}"
    size, places = abs(value), max(0, decimals)
    while places < 8 and abs(float(_rounded(size, places)) - size) > size * 0.02:
        places += 1
    return ("-" if value < 0 else "") + _rounded(size, places)


def _modifiers(names) -> str:
    return " ".join(
        _LETTERS.get(name, name.replace("_", " "))
        for name in names or []
        if isinstance(name, str) and name != "projected"
    )


def _details(entry: dict, decimals: int | None) -> str:
    per = _number(entry.get("per"))
    pieces = [
        "" if per is None else f"/ {number_text(per, decimals)}",
        _modifiers(entry.get("modifiers")),
    ]
    for name, letter in (("projected", "Ⓟ"), ("unequal", "Ⓤ")):
        if (value := _number(entry.get(name))) is not None:
            pieces.append(f"{letter} {number_text(value, decimals)}")
    return " ".join(filter(None, pieces))


def as_written(entry: dict) -> dict:
    """The numbers in the unit of the CAD file, which is what people see on the drawing.

    PartMetadata has them in mm or degrees, and the original value and unit next to it.
    """
    value, original = _number(entry.get("value")), _number(entry.get("source_value"))
    result = {key: item for key, item in entry.items() if not key.startswith("source_")}
    if not value or original is None or not entry.get("source_unit"):
        return result
    factor = original / value
    for name in ("lower", "upper", "minimum", "maximum", "projected", "unequal", "per"):
        if (number := _number(entry.get(name))) is not None:
            result[name] = round(number * factor, 9)
    return {**result, "value": original, "unit": entry["source_unit"]}


def _dimension(entry: dict, decimals: int | None) -> str:
    unit = entry.get("unit")
    degrees = "°" if unit == "deg" else ""

    def size(value: float) -> str:
        return number_text(value, decimals) + degrees

    def signed(value: float) -> str:
        return ("+" if value > 0 else "") + size(value) if value else "0" + degrees

    value, lower, upper, least, most = (
        _number(entry.get(name)) for name in ("value", "lower", "upper", "minimum", "maximum")
    )
    limits = ""
    if least is not None and most is not None:
        limits = f"{size(least)} to {size(most)}"
    elif most is not None:
        limits = f"max. {size(most)}"
    elif least is not None:
        limits = f"min. {size(least)}"
    deviations = ""
    if lower is not None and upper is not None:
        deviations = (
            f"±{size(upper)}" if upper and lower == -upper else f"{signed(upper)}/{signed(lower)}"
        )
    parts = [
        limits if value is None else size(value),
        entry.get("fit"),
        deviations,
        f"({limits})" if value is not None and limits else "",
        "" if degrees else unit,
    ]
    text = " ".join(filter(None, parts))
    if not text:
        return "Dimension without a value"
    text = _PREFIXES.get(entry.get("subtype") or "", "") + text
    if entry.get("reference") is True:
        text = f"({text})"
    if entry.get("basic") is True:
        text = f"{text} (basic)"
    return " ".join(filter(None, [text, _details(entry, decimals)]))


def _tolerance(entry: dict, decimals: int | None) -> str:
    value, subtype = _number(entry.get("value")), str(entry.get("subtype") or "tolerance")
    size = "" if value is None else number_text(value, decimals)
    kind = _KIND_TEXT.get(subtype) or subtype.replace("_", " ").capitalize()
    frame = [_ZONES.get(entry.get("zone") or "", "") + size, entry.get("unit")]
    datums = [
        f"{datum.get('label') or ''} {_modifiers(datum.get('modifiers'))}".strip()
        for datum in entry.get("datums") or []
        if isinstance(datum, dict)
    ]
    text = " ".join(filter(None, [kind, *frame, _details(entry, decimals)]))
    return " | ".join([text, *filter(None, datums)])


def annotation_text(entry: dict, limit: int = 300) -> str:
    """One annotation in one line, such as "Position Ø 0.2 mm Ⓜ | A | B Ⓜ"."""
    entry = as_written(entry)
    type_, subtype = entry.get("type"), entry.get("subtype")
    text = re.sub(r"\s+", " ", str(entry.get("text") or "")).strip()
    decimals = entry.get("decimals") if isinstance(entry.get("decimals"), int) else None
    if type_ == "DIMENSION":
        line = _dimension(entry, decimals)
    elif type_ == "GDT":
        line = _tolerance(entry, decimals)
    elif type_ == "DATUM":
        line = f"{'Datum target' if subtype == 'target' else 'Datum'} {text}".strip()
    elif type_ == "NOTE":
        line = f'"{text}"'
    else:
        line = str(entry.get("name") or "Symbol")
    count = entry.get("count")
    if type_ in {"DIMENSION", "GDT"} and isinstance(count, int) and count > 1:
        line = f"{count} × {line}"
    return line if len(line) <= limit else line[: limit - 1] + "…"


def annotation_lines(entries: Iterable[dict]) -> list[str]:
    """Each text once, with how often it is there."""
    counts = Counter(
        annotation_text(entry)
        + (" (hidden in the CAD system)" if entry.get("hidden") is True else "")
        for entry in entries
    )
    return [f"{text} ({count} times)" if count > 1 else text for text, count in counts.items()]


def kind_counts(entries: Iterable[dict]) -> dict[str, int]:
    counts = Counter(_TYPES.get(str(entry.get("type")), "other") for entry in entries)
    return {kind: counts[kind] for kind in (*_TYPES.values(), "other") if counts[kind]}


def count_text(entries: Iterable[dict]) -> str:
    """Such as "5 dimensions, 3 geometric tolerances and 1 datum"."""
    return listed(
        [f"{count:,} {kind_name(kind, count)}" for kind, count in kind_counts(entries).items()]
    )


def is_length(entry: dict, lengths_mm: Iterable[float], tolerance_mm: float) -> bool:
    """Whether its value, or a limit if it has no value, is one of these lengths."""
    factor = MM_PER_UNIT.get(str(entry.get("unit") or "mm").casefold())
    if factor is None:
        return False
    values = [_number(entry.get("value"))]
    if values[0] is None:
        values = [_number(entry.get(name)) for name in ("minimum", "maximum")]
    return any(
        value is not None and abs(value * factor - length) <= tolerance_mm
        for value in values
        for length in lengths_mm
    )
