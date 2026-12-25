"""Reads what a sentence asks of the 3D view. See docs/ai/viewer-control.md.

Every piece of the sentence must be understood. Otherwise it is not a request for the view, and the
other question types get their turn.
"""

import re
from dataclasses import dataclass, replace
from typing import Literal

from modelryx.assistant.cad_views import CURRENT, split_view, view_to_open
from modelryx.services.model_annotations import AnnotationQuery, parse_annotations
from modelryx.services.viewer_parts import PartQuery, named_parts

PartsDo = Literal["select", "isolate", "hide", "show"]
Axis = Literal["x", "y", "z"]


@dataclass(frozen=True)
class Section:
    axis: Axis | None = None
    # What to cut through. Without it, the middle of the model.
    through: PartQuery | None = None
    # Only an AI model asks for the rest: a place on the axis,
    position: float | None = None
    # a move of the cut that is there, on the screen, by a share of the model,
    move: tuple[str, float] | None = None
    # and the other side of the cut.
    flip: bool = False


@dataclass(frozen=True)
class ClashCheck:
    """Look for parts that take up the same space. The page does it and shows the result."""

    # Only these parts, and only against the second ones. Without them, all.
    first: PartQuery | None = None
    second: PartQuery | None = None


@dataclass(frozen=True)
class ViewRequest:
    """What stays None is left as it is."""

    parts: tuple[tuple[PartsDo, PartQuery], ...] = ()
    show_all: bool = False
    section: Section | Literal["off"] | None = None
    explosion: float | None = None
    color_by: str | None = None
    look_from: str | None = None
    fit: bool = False
    clashes: ClashCheck | None = None
    # Dimensions, tolerances, datums and notes on the model.
    pmi: AnnotationQuery | Literal["off"] | None = None
    # A view of the CAD file, by its name or a part of it. With ``pmi``, only these of its
    # annotations.
    cad_view: str | None = None
    # "Show the notes" can mean something else than parts of the model.
    certain: bool = True

    @property
    def plain(self) -> bool:
        """Only highlights or isolates parts by their names."""
        return (
            len(self.parts) == 1
            and self.parts[0][0] in {"select", "isolate"}
            and not self.parts[0][1].has_condition
            and not self.parts[0][1].empty
            and self == ViewRequest(parts=self.parts, certain=self.certain)
        )

    @property
    def only_shows_pmi(self) -> bool:
        """The answer is then the one to a question about dimensions and tolerances."""
        return isinstance(self.pmi, AnnotationQuery) and self == ViewRequest(
            pmi=self.pmi, cad_view=self.cad_view
        )

    @property
    def view_only(self) -> bool:
        return (
            not self.parts
            and not (isinstance(self.section, Section) and self.section.through)
            and not (self.clashes and self.clashes.first)
        )


_MODEL = r"(?:it|everything|the (?:whole |entire )?(?:model|assembly|part|thing|3d model))"
_OFF = (
    r"(?:remove|close|clear|undo|end|stop|no|hide|turn off|switch off|disable)"
    r"(?: the| any| all)?"
)
_AXIS = r"(?:the )?(?P<axis>[xyz])(?:[- ]?(?:axis|plane|direction))?"
_SIDES = {
    "top": "top", "above": "top", "bottom": "bottom", "below": "bottom", "underneath": "bottom",
    "front": "front", "back": "back", "rear": "back", "behind": "back",
    "left": "left", "right": "right",
    "iso": "iso", "isometric": "iso",
}  # fmt: skip
_SIDE = rf"(?P<side>{'|'.join(sorted(_SIDES, key=len, reverse=True))})(?:[- ](?:hand )?side)?"
_COLORS = (
    (r"materials?", "material"),
    (r"(?:part |item )?class(?:es|ification)?", "class"),
    (r"standard(?: parts?)?(?: status)?", "standard"),
    (r"(?:release |lifecycle |approval )?(?:state|status)|release|lifecycle", "release"),
)

_POLITE = re.compile(
    r"^(?:please|can you|could you|would you|now|then|also|and|ok|okay|so|just|let'?s|i want to|"
    r"i'?d like to)\b[\s,]*"
)
_NOISE = re.compile(
    r"\s*\b(?:please|for me|in (?:the )?(?:3d )?(?:view|viewer|preview|model|assembly)|in 3d|"
    r"(?:in|of) this (?:assembly|model|part))$"
)
_BETWEEN = re.compile(r"(\s*(?:[,;]|\.\s)\s*(?:and\s+|then\s+)*|\s+(?:and then|and|then|or|&)\s+)")


def _full(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?:{pattern})\Z")


_SHOW_ALL = _full(
    r"(?:show|unhide|display|bring back)(?: me)? (?:everything|all(?: of it)?|"
    r"(?:all )?(?:the )?hidden (?:parts|components)|all (?:the )?(?:parts|components)|"
    r"the (?:whole|entire|complete) (?:model|assembly))(?: again)?"
)
_RESET = _full(r"(?:reset|restore)(?: the)? (?:3d )?(?:view|model|picture)|reset(?: everything)?")
_DESELECT = _full(r"(?:deselect|unselect)(?: all| everything| it)?|clear (?:the )?selection")
_FIT = _full(
    rf"fit(?: (?:{_MODEL}|all|the view))?(?: (?:in|into|to)(?: the)? (?:window|screen|view))?|"
    r"zoom to (?:fit|all|everything)|zoom out completely"
)
_LOOK = _full(
    rf"(?:(?:look|view|show|see|turn|rotate|watch)(?: (?:at )?{_MODEL}| me)? )?"
    rf"(?:from|to) (?:the )?{_SIDE}(?: view)?|"
    rf"(?:(?:show|switch to|go to|use|set)(?: me)? )?(?:the |an |a )?"
    rf"{_SIDE.replace('?P<side>', '?P<side2>')} view|isometric"
)
_COLOR = _full(
    rf"(?:colou?r|paint|show)(?: (?:{_MODEL}|(?:all )?(?:the )?(?:parts|components)|them|"
    r"(?:the )?colou?rs))?(?: colou?red)? by (?:the |their )?(?P<by>.+)"
)
_COLOR_OFF = _full(
    r"(?:show|use|restore|go back to|back to)(?: me)?(?: the)? "
    r"(?:cad|original|real|normal|own|default) colou?rs|"
    rf"(?:{_OFF}|reset(?: the)?) (?:colou?rs|colou?ring)"
)
_EXPLODE = _full(
    rf"(?:show )?(?:{_MODEL} |an |the )?explod(?:e|ed)(?: view)?(?: {_MODEL})?"
    r"(?: (?P<how>fully|completely|half|halfway|slightly|a (?:bit|little)|"
    r"(?:(?:by|to|at) )?(?P<percent>\d{1,3}) ?(?:%|percent)))?|"
    rf"(?:pull|take) {_MODEL} apart"
)
_ASSEMBLE = _full(
    rf"(?:put|pull) {_MODEL} (?:back )?together|"
    rf"(?:assemble|reassemble|unexplode|collapse)(?: {_MODEL})?|"
    rf"{_OFF} (?:exploded view|explosion)"
)
_SECTION_OFF = _full(
    rf"{_OFF} (?:cross[- ]?)?(?:section(?: view| cut)?|cut)|"
    r"(?:turn|switch) (?:the )?(?:section(?: view)?|cut) off"
)
# "Show a section view through ..." and "cut through ..." are the same.
_SECTION = re.compile(
    r"(?:(?:show|add|make|open|create)(?: me)? )?(?:a |the )?"
    rf"(?:(?:cross[- ]?)?section(?: view| cut)?|cut|slice)(?: {_MODEL})?"
    r"(?: (?:open|in half|in two))?(?P<rest> .+)?\Z"
)
_ALONG = _full(rf" (?:across|along|through|on|at|in|by) {_AXIS}")
_THROUGH = _full(
    rf" (?:through|across|at|of) (?P<parts>.+?)(?: (?:across|along|on|in) {_AXIS})?"
)
_MIDDLE = _full(rf"{_MODEL}|(?:the )?(?:middle|center|centre)(?: of {_MODEL})?")

_PMI = _full(
    r"(?:(?:show|display|turn on|switch on|enable|see|highlight|isolate)(?: me)?(?: only| just)?|"
    r"only show) (?P<pmi>.+?)(?: only)?|(?:turn|switch) (?P<pmi2>.+) on"
)
_PMI_OFF = _full(rf"{_OFF} (?P<pmi>.+)|(?:turn|switch) (?P<pmi2>.+) off")
# Only all of them can be switched off.
_ALL_PMI = {"dimension", "geometric_tolerance", "toleranced_dimension"}

_OVERLAP = r"(?:clash(?:es)?|collisions?|interferences?|overlaps?|intersections?)"
_MEET = r"(?:touch|overlap|clash|collide|interfere|intersect)"
_MEETS = rf"{_MEET}(?:s|es)?"
_THINGS = r"(?:parts|components|things)"
_ALL_CLASHES = _full(
    rf"(?:(?:check|look|search|test|scan)(?: {_MODEL})?(?: for)?|find|show(?: me)?|list|run|start"
    r"|do)"
    rf"(?: an?| the| all| any)? (?:{_OVERLAP}|(?:overlapping|clashing|colliding) {_THINGS}|"
    r"(?:clash|collision|interference|overlap) (?:check|detection|analysis|test))|"
    r"(?:clash|collision|interference|overlap) (?:check|detection|analysis|test)|"
    rf"(?:are|is) there (?:an? |any )?(?:{_OVERLAP}|"
    rf"(?:overlapping|clashing|colliding) {_THINGS}|"
    rf"{_THINGS} (?:that|which) {_MEET}(?: each other)?)|"
    r"(?:do|does|which|what)(?: any| some)?(?: of the| of these)? ?"
    rf"(?:{_THINGS}|anything|something)"
    rf" {_MEET}(?: each other)?"
)
# These can contain "and", so they are tried on the whole message first.
_CLASHES_OF = tuple(
    _full(pattern)
    for pattern in (
        rf"(?:do|does|check (?:if|whether)) (?P<first>.+?) and (?P<second>.+?) {_MEET}"
        r"(?: each other)?",
        rf"(?:(?:are|is) there|check for|find|look for|show me)(?: an?| any| the)? {_OVERLAP}"
        r" (?:between|of) (?P<first>.+?) (?:and|with) (?P<second>.+)",
        rf"(?:what|which parts) (?:does|do) (?P<first>.+?) {_MEET}(?: with)?",
        rf"(?:what|which parts) {_MEETS}(?: with)? (?P<first>.+)",
        rf"(?:do|does|check (?:if|whether)) (?P<first>.+?) {_MEETS}(?: with| into)? (?P<second>.+)",
        rf"(?:check|test) (?P<first>.+?) for {_OVERLAP}(?: with (?P<second>.+))?",
    )
)
_ANYTHING = _full(
    r"(?:anything|something|everything)(?: else)?|(?:any |another |the )?(?:other )?parts?|the rest"
)

_PARTS_VERBS: tuple[tuple[re.Pattern[str], PartsDo], ...] = (
    (
        _full(
            r"(?:hide (?:everything|all(?: (?:the )?(?:other )?(?:parts|components))?)"
            r"(?: else)? (?:except|but|apart from)(?: for)?|isolate|only show|"
            r"(?:show|display|keep)(?: me)? (?:only|just)) (?P<parts>.+)"
        ),
        "isolate",
    ),
    (_full(r"hide (?P<parts>.+)"), "hide"),
    (_full(r"(?:unhide|bring back) (?P<parts>.+)|show (?:me )?(?P<parts2>.+) again"), "show"),
    (_full(r"(?:highlight|select|zoom (?:in )?(?:to|on|onto)) (?P<parts>.+)"), "select"),
)
_SHOW = _full(r"show (?:me )?(?P<parts>.+)")
# Only with a condition: "which parts are obsolete", not "which parts are there".
_QUESTION = _full(
    r"(?:(?:which|what|how many) "
    r"(?=(?:of (?:the|these) )?(?:standard )?(?:parts|components|items)\b)|"
    r"(?:are|is) there (?:any )?|(?=what does eco)|(?:which|what) (?=.*\beco))(?P<parts>.+)"
)


def parse_view_request(message: str) -> ViewRequest | None:
    """None if any piece of the message is something else."""
    text = re.sub(r"\s+", " ", message.casefold()).strip(" .!?")
    if clashes := _clashes(_clean(text)):
        return ViewRequest(clashes=clashes)
    pieces = _BETWEEN.split(text)
    if text.endswith(" view") and not any(_command(_clean(piece)) for piece in pieces[2::2]):
        # "Show the bore & seat view": the name has the "and".
        pieces = [text]
    # Each request with the text of its parts, which "and ..." can continue.
    found: list[tuple[str, dict]] = []
    for index in range(0, len(pieces), 2):
        piece = _clean(pieces[index])
        if not piece:
            continue
        command = _command(piece)
        if command is not None:
            found.append(command)
        elif found and "text" in found[-1][1]:
            found[-1][1]["text"] += f"{pieces[index - 1]}{pieces[index]}"
        else:
            return None
    if not found:
        return None
    request = ViewRequest(certain=False)
    for kind, values in found:
        added = _add(request, kind, values)
        if added is None:
            return None
        request = added
    return request


def _clean(piece: str) -> str:
    before = None
    while piece != before:
        before = piece
        piece = _NOISE.sub("", _POLITE.sub("", piece)).strip(" .!?")
    return piece


def _clashes(text: str) -> ClashCheck | None:
    if _ALL_CLASHES.match(text):
        return ClashCheck()
    match = next((match for pattern in _CLASHES_OF if (match := pattern.match(text))), None)
    if match is None:
        return None
    names = match.groupdict()
    first = None if _ANYTHING.match(names["first"]) else parse_parts(names["first"])
    second = names.get("second")
    if second == "each other":
        other = first
    elif not second or _ANYTHING.match(second):
        other = None
    else:
        other = parse_parts(second)
    if first is None:
        # "Does anything touch the bolt?"
        first, other = other, None
    if (first and first.empty) or (other and other.empty):
        return None
    return ClashCheck(first, other)


def _command(piece: str) -> tuple[str, dict] | None:
    if clashes := _clashes(piece):
        return "set", {"clashes": clashes}
    if (match := _PMI.match(piece)) and parse_annotations(match["pmi"] or match["pmi2"]):
        return "pmi", {"text": match["pmi"] or match["pmi2"]}
    if (match := _PMI_OFF.match(piece)) and parse_annotations(match["pmi"] or match["pmi2"]):
        return "pmi", {"text": match["pmi"] or match["pmi2"], "off": True}
    if (split := split_view(piece)) and split[1] != CURRENT:
        # The name can go on after an "and", as the names of parts can.
        match = _PMI.match(split[0])
        if match and parse_annotations(match["pmi"] or match["pmi2"]):
            return "pmi in view", {"text": piece}
    if _RESET.match(piece):
        return "reset", {}
    if _SHOW_ALL.match(piece):
        return "set", {"show_all": True}
    if _DESELECT.match(piece):
        return "deselect", {}
    if _FIT.match(piece):
        return "set", {"fit": True}
    if match := _LOOK.match(piece):
        side = match["side"] or match["side2"] or "iso"
        return "set", {"look_from": _SIDES[side]}
    if _COLOR_OFF.match(piece):
        return "set", {"color_by": "cad"}
    if match := _COLOR.match(piece):
        by = next((name for words, name in _COLORS if re.fullmatch(words, match["by"])), None)
        return ("set", {"color_by": by}) if by else None
    if _SECTION_OFF.match(piece):
        return "set", {"section": "off"}
    if _ASSEMBLE.match(piece):
        return "set", {"explosion": 0.0}
    if match := _EXPLODE.match(piece):
        return "set", {"explosion": _amount(match["how"], match["percent"])}
    if match := _SECTION.match(piece):
        return _section(match["rest"])
    if view_to_open(piece):
        return "view", {"text": piece}
    for pattern, do in _PARTS_VERBS:
        if match := pattern.match(piece):
            text = match["parts"] or match.groupdict().get("parts2")
            return "parts", {"do": do, "text": text}
    if match := _SHOW.match(piece):
        return "maybe", {"do": "select", "text": match["parts"]}
    if match := _QUESTION.match(piece):
        return "question", {"do": "select", "text": match["parts"]}
    return None


def _amount(how: str | None, percent: str | None) -> float:
    if percent:
        return min(int(percent), 100) / 100
    if how in {"fully", "completely"}:
        return 1.0
    return 0.2 if how in {"slightly", "a bit", "a little"} else 0.5


def _section(rest: str | None) -> tuple[str, dict] | None:
    if rest is None:
        return "set", {"section": Section()}
    if match := _ALONG.match(rest):
        return "set", {"section": Section(match["axis"])}
    match = _THROUGH.match(rest)
    if match is None:
        return None
    if _MIDDLE.match(match["parts"]) and match["parts"] != "it":
        return "set", {"section": Section(match["axis"])}
    return "section", {"axis": match["axis"], "text": match["parts"]}


def _add(request: ViewRequest, kind: str, values: dict) -> ViewRequest | None:
    if kind == "set":
        return replace(request, certain=True, **values)
    nothing = ("select", PartQuery())
    if kind == "deselect":
        return replace(request, certain=True, parts=(*request.parts, nothing))
    if kind == "reset":
        return replace(
            request,
            certain=True,
            parts=(*request.parts, nothing),
            show_all=True,
            section="off",
            explosion=0.0,
            color_by="cad",
            look_from="iso",
            fit=True,
            pmi="off",
        )
    if kind == "view":
        name = view_to_open(values["text"])
        return replace(request, certain=True, cad_view=name) if name else None
    if kind == "pmi in view":
        rest, name = split_view(values["text"]) or ("", None)
        match = _PMI.match(rest)
        annotations = match and parse_annotations(match["pmi"] or match["pmi2"])
        return (
            replace(request, certain=True, cad_view=name, pmi=annotations)
            if name and annotations
            else None
        )
    if kind == "pmi":
        annotations = parse_annotations(values["text"])
        if annotations is None:
            return None
        if "off" in values:
            if not _ALL_PMI.issuperset(annotations.kinds):
                return None
            annotations = "off"
        return replace(request, certain=True, pmi=annotations)
    text = values["text"]
    query = parse_parts(text)
    if kind == "section":
        # "... through the bearing and the pin along x"
        if match := re.search(rf" (?:across|along) {_AXIS}\Z", text):
            query = parse_parts(text[: match.start()])
            values["axis"] = match["axis"]
        if query.empty:
            return None
        return replace(request, certain=True, section=Section(values["axis"], query))
    if kind == "question" and not query.has_condition:
        return None
    if query.empty:
        return None
    return replace(
        request,
        parts=(*request.parts, (values["do"], query)),
        certain=request.certain or kind != "maybe" or query.has_condition,
    )


# ------------------------------------------------------------------ which parts

_SELECTED = _full(
    r"it|them|this|these|those|that|(?:the |my |current )*selection|"
    r"(?:the |this |these |that |those )?(?:currently )?selected"
    r"(?: (?:part|component|item|one)s?)?|"
    r"(?:this|these|those|that) (?:part|component|item|one)s?"
)
_STATES = {
    "released": ("RELEASED",),
    "in approval": ("IN_APPROVAL",),
    "in review": ("IN_APPROVAL",),
    "approved": ("APPROVED",),
    "superseded": ("SUPERSEDED",),
    "obsolete": ("OBSOLETE", "STANDARD:OBSOLETE"),
    "working": ("WORKING",),
    "in work": ("WORKING",),
    "in progress": ("WORKING",),
    "preferred": ("STANDARD:PREFERRED",),
    "restricted": ("STANDARD:RESTRICTED",),
}
# "Approved standard parts" are approved as standard parts.
_STANDARD = re.compile(r"\bstandard (?=parts?\b|components?\b)")
_STATE = re.compile(
    r"\b(?P<not>not (?:yet |been )*|un(?=released|approved))?"
    rf"(?P<state>{'|'.join(_STATES)})\b"
)
_NO = r"(?:without|with no|have no|has no|missing|lacking)(?: an?| any| the)?"
_NO_MATERIAL = re.compile(rf"\b{_NO}(?: assigned)? material\b")
_NO_CLASS = re.compile(rf"\b{_NO} class(?:ification)?\b|\b(?:unclassified|not classified)\b")
_MATERIAL = re.compile(
    r"\b(?:(?:made|built)(?: out)? (?:of|from|in)|with (?:the )?material|whose material is)"
    r" (?P<material>.+)"
)
_CHANGE = re.compile(r"\beco[- ]?(?P<number>(?=[a-z-]*\d)[0-9a-z][0-9a-z-]{0,30})\b")
_CHANGE_WORDS = re.compile(
    r"\b(?:affects?|affected|changes?|changed|by|from|for|with|does|do|will|engineering|orders?|"
    r"revisions?|belongs?)\b"
)
_MODIFIED = re.compile(
    r"\b(?:modified|changed) (?=components?\b|parts?\b)|\b(?:were |was |are |have )?"
    r"(?:modified|changed)\Z|\bsince (?:the )?(?:previous|last) revision\b"
)
_FILLER = re.compile(
    r"\b(?:are|is|were|was|been|have|has|be|that|which|who|what|there|still|already|currently|yet|"
    r"everything|anything|items?|ones?|status|state|here|but|else)\b"
)


def parse_parts(text: str) -> PartQuery:
    text = _clean(text)
    if _SELECTED.match(text):
        return PartQuery(selected=True)
    query = PartQuery()
    if match := _CHANGE.search(text):
        query = replace(query, change=f"ECO-{match['number'].upper()}")
        text = _CHANGE_WORDS.sub(" ", text[: match.start()] + " " + text[match.end() :])
    elif _MODIFIED.search(text):
        query = replace(query, modified=True)
        text = re.sub(r"\b(?:modified|changed)\b", " ", _MODIFIED.sub(" ", text))
    if _NO_MATERIAL.search(text):
        query = replace(query, no_material=True)
        text = _NO_MATERIAL.sub(" ", text)
    if _NO_CLASS.search(text):
        query = replace(query, no_class=True)
        text = _NO_CLASS.sub(" ", text)
    text, states, negated = _take_states(text)
    query = replace(query, states=states, negated=negated)
    if match := _MATERIAL.search(text):
        material = named_parts(_FILLER.sub(" ", match["material"]))
        query = replace(query, materials=tuple(" ".join(words) for words in material))
        text = text[: match.start()]
    if query.has_condition:
        text = _FILLER.sub(" ", text)
    return replace(query, kinds=tuple(tuple(words) for words in named_parts(text)))


def _take_states(text: str) -> tuple[str, tuple[str, ...], bool]:
    """A state is one only where it cannot be the name of a part, like "working cylinder"."""
    found = list(_STATE.finditer(text))
    if not found:
        return text, (), False
    standard = _STANDARD.search(text)
    rest = _STANDARD.sub(" ", _STATE.sub(" ", text))
    alone = not named_parts(_FILLER.sub(" ", _MATERIAL.sub(" ", rest)))
    taken = [
        match
        for match in found
        if alone
        or match["not"]
        or match["state"] in {"obsolete", "superseded"}
        or re.search(r"\b(?:are|is|were|been)(?: \w+)? \Z", text[: match.start()])
    ]
    if not taken:
        return text, (), False
    for match in reversed(taken):
        text = text[: match.start()] + " " + text[match.end() :]
    states = tuple(
        dict.fromkeys(state for match in taken for state in _STATES[match["state"]])
    )
    if standard:
        text = _STANDARD.sub(" ", text)
        states = tuple(dict.fromkeys(f"STANDARD:{state.split(':')[-1]}" for state in states))
    return text, states, any(match["not"] for match in taken)
