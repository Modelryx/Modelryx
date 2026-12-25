"""The views that a CAD file has for its dimensions and tolerances, in questions and requests.

They are the list ``pmi_views`` of PartMetadata v1. Their names are free text, so the sentence has
to say "view": "show view MBD_B", "which tolerances are in the MBD_B view?". Which names exist is
only known once the revision is. See docs/architecture/model-cad-views.md.
"""

import re

# "Which tolerances are in this view?"
CURRENT = "this"

_CALLED = r"(?:the )?(?P<cad>cad )?view (?:called |named )?(?P<name>.+)"
_FROM_FILE = r"(?: (?:of|from|in) (?:the |this )?(?:cad|step) file)?"
_OPEN = (
    r"(?:show|open|display|see|use|select|activate|look at|(?:go|switch|change|turn) to)(?: me)? "
)
_SHOW = re.compile(rf"{_OPEN}{_CALLED}\Z", re.I)
_SHOW_NAMED = re.compile(rf"{_OPEN}(?:the )?(?P<name>.+?) view{_FROM_FILE}\Z", re.I)
_IN = r"(?P<rest>.*?)\s*\b(?:in|on|of|from|for)"
_IN_CURRENT = re.compile(rf"{_IN} (?:this|the (?:current|open)) view\Z", re.I)
_IN_VIEW = re.compile(rf"{_IN} {_CALLED}\Z", re.I)
_IN_NAMED = re.compile(
    rf"{_IN} (?:the )?(?P<name>(?:(?!\b(?:in|on|of|from|for)\b).)+?) view{_FROM_FILE}\Z", re.I
)
_VIEW_HAS = re.compile(
    r"(?P<rest>(?:what|which|how many)\b.*?) (?:does|do|is|has) (?:the )?(?:cad )?view "
    r"(?P<name>.+?)(?: (?:show|contain|have|include)s?)?\Z",
    re.I,
)
# Views of another kind, or no names.
_SIDES = {
    "top", "bottom", "front", "back", "rear", "left", "right", "side", "iso", "isometric", "above",
    "below", "underneath", "behind",
}  # fmt: skip
_OTHER_VIEWS = {
    "3d", "2d", "section", "cross", "cross-section", "cut", "exploded", "drawing", "sheet",
    "detail", "saved", "shared", "default", "normal", "original", "whole", "full", "previous",
    "last", "next", "same", "other", "another", "this", "that", "current", "open", "new", "a",
    "an", "any", "cad", "model", "assembly", "tree", "list", "bom", "structure", "revision",
    "material", "all", "no",
}  # fmt: skip
_NOT_A_NAME = re.compile(r"(?:from|of|in|on|by|as|with|without|to|and|for|is|are)\b", re.I)

_VIEWS = re.compile(
    r"(?:(?:which|what|how many|list|show(?: me)?|are there|does (?:it|this \w+|the \w+) have)"
    r"(?: all| any| the| of the)*) (?:cad |mbd |pmi )?views"
    r"(?: (?:are|does|do|has|have|is|there|it|this|the|model|part|assembly|file|cad|step|in|on|of|"
    r"from|with|pmi|available|exist|can|i|open|see))*",
    re.I,
)
# What is asked of a view, when the question names no kind of annotation.
_EVERYTHING = re.compile(
    r"(?:what(?:'s| is| are| can i see| do i see)?|(?:show|list)(?: me)?(?: everything| all)?"
    r"(?: that is| what is)?|(?:which|what|how many|list|show)(?: me)?(?: all)?(?: the)? "
    r"(?:dimensions?|annotations?|notes?|symbols?)(?: are| is)?(?: there)?)",
    re.I,
)


def _plain(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" .!?")
    return re.sub(r"^(?:(?:please|now|then|and|also|ok|okay|so)\b[\s,]*)+", "", text, flags=re.I)


def _name(match: re.Match[str] | None, *, before: bool = False) -> str | None:
    """The name in a match, or None if the words mean another kind of view."""
    if match is None:
        return None
    name = match["name"].strip(" \"'“”„«».!?")
    words = name.casefold().split()
    if not words or _NOT_A_NAME.match(name):
        return None
    if "cad" in match.groupdict() and match["cad"]:
        return name
    if words[-1] in {"drawing", "sheet"}:
        # "Show view A on the drawing"
        return None
    if words[0] in _SIDES and len(words) == 1:
        return None
    if before and not _OTHER_VIEWS.isdisjoint(words):
        return None
    return None if len(words) == 1 and words[0] in _OTHER_VIEWS - {"a"} else name


def view_to_open(text: str) -> str | None:
    """The name of the view that a request such as "show view MBD_B" wants to see."""
    text = _plain(text)
    return _name(_SHOW.fullmatch(text)) or _name(_SHOW_NAMED.fullmatch(text), before=True)


def split_view(text: str) -> tuple[str, str] | None:
    """What a question asks, and of which view: its name, or ``CURRENT``."""
    text = _plain(text)
    if match := _IN_CURRENT.fullmatch(text):
        return match["rest"], CURRENT
    for pattern, before in ((_IN_VIEW, False), (_IN_NAMED, True), (_VIEW_HAS, False)):
        match = pattern.fullmatch(text)
        if name := _name(match, before=before):
            return match["rest"], name
    return None


def asks_for_everything(rest: str) -> bool:
    return _EVERYTHING.fullmatch(rest.strip()) is not None


def asks_for_views(text: str) -> bool:
    """Such as "which views does the CAD file have?"."""
    return _VIEWS.fullmatch(_plain(text)) is not None


# ------------------------------------------------------------------ in the metadata


def views_of(metadata: dict | None) -> list[dict]:
    entries = (metadata or {}).get("pmi_views")
    return [
        entry
        for entry in entries or []
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    ]


def _comparable(name: str) -> str:
    return re.sub(r"[\s_-]+", " ", name.casefold()).strip()


def find_view(views: list[dict], name: str) -> dict | None:
    """The view with this name, or the only one that has it as a part of its name."""
    wanted = _comparable(name)
    if not wanted:
        return None
    exact = [view for view in views if view["name"].casefold() == name.casefold()]
    same = exact or [view for view in views if _comparable(view["name"]) == wanted]
    if same:
        return same[0]
    longer = [view for view in views if f" {wanted} " in f" {_comparable(view['name'])} "]
    return longer[0] if len(longer) == 1 else None


def annotations_in(view: dict, entries: list[dict]) -> list[dict]:
    ids = set(view.get("annotations") or [])
    return [entry for entry in entries if entry.get("stable_id") in ids]


def hidden_text(view: dict, limit: int = 5) -> str:
    """The parts of an assembly that the view hides, such as "2 parts: Cover:1, Pin:3"."""
    parts = [part for part in view.get("hidden_parts") or [] if part.get("path")]
    names = ", ".join(part["path"][-1] for part in parts[:limit])
    more = f" and {len(parts) - limit:,} more" if len(parts) > limit else ""
    return f"{len(parts):,} part{'' if len(parts) == 1 else 's'}: {names}{more}" if parts else ""


def no_such_view(name: str, views: list[dict], limit: int = 10) -> str:
    """For the user, with the names that exist."""
    if not views:
        return f'The CAD file has no view "{name}", and no other views with dimensions.'
    names = [f'"{view["name"]}"' for view in views[:limit]]
    more = f" and {len(views) - limit:,} more" if len(views) > limit else ""
    return f'The CAD file has no view "{name}". Its views are {", ".join(names)}{more}.'
