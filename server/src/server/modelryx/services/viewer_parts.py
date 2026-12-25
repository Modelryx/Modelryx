"""Finds the parts of a 3D preview that somebody names. See docs/ai/viewer-control.md.

A part is found by its name in the 3D file, and by what the parts list says about it.
"""

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import read_bom
from modelryx.api.previews import preview_items
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.models import Item, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.part_data import classes_by_item, physical_by_revision, release_states
from modelryx.services.preview_links import PreviewStructure, link_preview

MAX_PARTS = 2_000
# The longest ID that a 3D view can hold.
MAX_ID = 2_000

_WORD = re.compile(r"[^\W_][\w-]*")
_BETWEEN_NAMES = re.compile(r"\b(?:and|or)\b|[,;&]")
# Words that ask for something in the view but name no part.
_NO_NAME = {
    *("a", "all", "an", "any", "assembly", "called", "can", "component", "components", "could"),
    *("every", "highlight", "in", "isolate", "just", "me", "model", "my", "named", "now"),
    *("occurrence", "occurrences", "of", "only", "our", "part", "parts", "please", "show"),
    *("anything", "are", "everything", "have", "is", "item", "items", "one", "ones", "there"),
    *("that", "the", "these", "this", "those", "to", "view", "viewer", "what", "which"),
    *("you", "3d"),
}


# CAD systems write these when no material is assigned.
_NO_REAL_MATERIAL = re.compile(r"(?:by ?layer|by ?block|global|default)?\Z", re.IGNORECASE)


@dataclass(frozen=True)
class PartQuery:
    """Which parts somebody means. All conditions must be true."""

    # The words of each kind of part; one of the kinds is enough.
    kinds: tuple[tuple[str, ...], ...] = ()
    # Release states, and "STANDARD:" with the status of a standard part. One is enough, or none
    # may be true if ``negated``.
    states: tuple[str, ...] = ()
    negated: bool = False
    materials: tuple[str, ...] = ()
    no_material: bool = False
    no_class: bool = False
    # The number of an engineering change, or its beginning.
    change: str | None = None
    # Since the previous revision of the assembly.
    modified: bool = False
    # What the user has selected. Only the page knows it.
    selected: bool = False

    @property
    def has_condition(self) -> bool:
        return self.about_items or bool(self.materials) or self.no_material

    @property
    def about_items(self) -> bool:
        """The 3D file cannot answer it."""
        return bool(self.states or self.no_class or self.change or self.modified)

    @property
    def empty(self) -> bool:
        return not (self.kinds or self.has_condition or self.selected)


@dataclass
class FindablePart:
    # The ID in the 3D file, or that of the line for a part that is only in the parts list.
    id: str
    name: str
    in_model: bool
    line: Any = None
    # The names that it can be found by, in small letters.
    names: str = ""
    # IDs in the CAD system. A piece of one means nothing.
    keys: str = ""
    # The IDs of what it is inside of.
    above: frozenset[str] = frozenset()
    # As the 3D file says.
    material: str | None = None
    standard_status: str | None = None
    has_class: bool = False


@dataclass
class FoundParts:
    parts: list[FindablePart] = field(default_factory=list)
    # In the parts list, but in the 3D model not at all or not clearly.
    not_in_model: list[FindablePart] = field(default_factory=list)
    # What was asked for but matched nothing.
    unknown: list[str] = field(default_factory=list)
    # Subassemblies that the same is true of. They are not shown, because their parts can differ.
    subassemblies: list[FindablePart] = field(default_factory=list)


def named_parts(message: str) -> list[list[str]]:
    """The words of each kind of part that a request names: "bolts and lock nuts" are two."""
    groups = (
        [word for word in _WORD.findall(group) if word not in _NO_NAME]
        for group in _BETWEEN_NAMES.split(message.casefold())
    )
    return [group for group in groups if group]


def _singular(word: str) -> set[str]:
    forms = {word}
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        forms.add(word[:-1])
        if word.endswith("ies"):
            forms.add(word[:-3] + "y")
        elif re.search(r"(?:ch|sh|ss|x|z)es$", word):
            forms.add(word[:-2])
    return forms


def _pattern(word: str, *, whole: bool) -> re.Pattern[str]:
    forms = "|".join(re.escape(form) for form in sorted(_singular(word), key=len, reverse=True))
    if not whole:
        return re.compile(forms)
    # A number next to a name does not make it another word: Bolt001, M8x20.
    letter, digit = r"[^\W\d_]", r"\d"
    before = digit if word[0].isdigit() else letter
    after = digit if word[-1].isdigit() else letter
    return re.compile(rf"(?<!{before})(?:{forms})(?:e?s)?(?!{after})")


def _searchable(values: Iterable[str | None]) -> str:
    texts = [value for value in values if value]
    # HexBolt is also a bolt.
    split = [re.sub(r"(?<=[^\W\d_A-Z])(?=[A-Z])", " ", value) for value in texts]
    # The line break keeps the end of one value from making a word with the next.
    return "\n".join(dict.fromkeys(value.casefold() for value in [*texts, *split]))


class ViewerParts:
    """The parts of a revision's current 3D preview and parts list."""

    def __init__(
        self, db: Session, principal: Principal, settings: Settings, item: Item, revision: Revision
    ):
        self._db = db
        self.snapshot_id: uuid.UUID | None = latest_content_snapshot_id(db, revision.id)
        lines, self.closed = _parts_list(db, principal, item, revision)
        self.has_lines = bool(lines)
        try:
            items = preview_items(db, revision.id, settings)
        except HTTPException as error:
            if error.status_code != 409:
                raise
            items = None
        self.has_model = items is not None
        self._parts = _model_parts(PreviewStructure(items))
        self._by_line: dict[str, FindablePart] = {}
        if lines:
            self._add_lines(db, lines, link_preview(lines, items).matches)

    def _add_lines(self, db: Session, lines: list, links: dict[str, str]) -> None:
        """Adds what the parts list knows to the parts of the model, and the other parts."""
        found = list(_with_parents(lines))
        classes = classes_by_item(db, {line.child_part.id for line, _ in found})
        for line, parent in found:
            line_id = str(line.id)
            part = self._parts.get(links.get(line_id, ""))
            # A line without a name of its own answers with its key.
            named = line.reference_designator not in {None, line.occurrence_key}
            if part is None:
                holder = self._by_line.get(str(parent.id)) if parent else None
                part = FindablePart(
                    line_id,
                    line.reference_designator if named else line.child_part.name,
                    in_model=False,
                    above=holder.above | {holder.id} if holder else frozenset(),
                )
                self._parts[line_id] = part
            path, part.standard_status = classes.get(line.child_part.id, ([], None))
            part.has_class = bool(path)
            part.line = line
            part.names = _searchable(
                [
                    part.name,
                    line.reference_designator if named else None,
                    line.child_part.part_number,
                    line.child_part.name,
                    line.child_part.category,
                    *(row.name for row in path),
                ]
            )
            part.keys = _searchable(
                # Check-in puts the file of the parent in front, which holds many other parts.
                key.rsplit("::", 1)[-1]
                for key in (line.occurrence_key, line.source_reference or "")
            )
            self._by_line[line_id] = part

    def find(
        self,
        query: PartQuery,
        *,
        items: set[uuid.UUID] | None = None,
        lines: set[str] | None = None,
    ) -> FoundParts:
        """``items`` and ``lines`` are the ones of the engineering change, or that were modified."""
        matched, unknown = self._named(query.kinds)
        if not query.kinds:
            matched = dict(self._parts)
        if items is not None:
            matched = {
                key: part
                for key, part in matched.items()
                if part.line is not None and part.line.child_part.id in items
            }
        if lines is not None:
            chosen = {self._by_line[line].id for line in lines if line in self._by_line}
            matched = {key: part for key, part in matched.items() if key in chosen}
        subassemblies = []
        if query.states or query.materials or query.no_material or query.no_class:
            inside = {
                part.id: part
                for part in self._parts.values()
                if part.id in matched or not part.above.isdisjoint(matched)
            }
            hits = self._with_facts(query, inside)
            matched = {
                part.id: part for part in hits if part.line is None or not part.line.children
            }
            subassemblies = [part for part in hits if part.id not in matched]
        found = _outermost(matched)
        found.unknown = unknown
        found.subassemblies = subassemblies
        return found

    def _with_facts(
        self, query: PartQuery, parts: dict[str, FindablePart]
    ) -> list[FindablePart]:
        """The parts for which all that is asked about them is true."""
        materials = self._materials() if query.materials or query.no_material else {}
        wanted = [
            [_pattern(word, whole=True) for word in _material_words(name)]
            for name in query.materials
        ]
        states = self._release_states() if query.states else {}

        def fits(part: FindablePart) -> bool:
            if query.about_items and part.line is None:
                return False
            if query.states:
                own = {states[part.line.child_revision.id], f"STANDARD:{part.standard_status}"}
                if own.isdisjoint(query.states) != query.negated:
                    return False
            if query.no_class and part.has_class:
                return False
            if part.id not in materials:
                return not (wanted or query.no_material)
            text = " ".join(_material_words(materials[part.id]))
            if query.no_material and text:
                return False
            return not wanted or any(all(p.search(text) for p in name) for name in wanted)

        return [part for part in parts.values() if fits(part)]

    def _release_states(self) -> dict[uuid.UUID, str]:
        ids = {part.line.child_revision.id for part in self._by_line.values()}
        rows = self._db.scalars(select(Revision).where(Revision.id.in_(ids)))
        return release_states(self._db, rows)

    def _materials(self) -> dict[str, str]:
        """The materials of the single parts, each with a line break after it."""
        in_file: dict[str, list[str]] = {}
        holders = set()
        for part in self._parts.values():
            holders |= part.above
            if part.material:
                for key in (part.id, *part.above):
                    in_file.setdefault(key, []).append(part.material)
        single = {
            part.id
            for part in self._by_line.values()
            if not part.line.children and part.line.child_part.part_type != "ASSEMBLY"
        }
        physical = (
            physical_by_revision(
                self._db, {self._parts[key].line.child_revision.id for key in single}
            )
            if single
            else {}
        )
        result = {}
        for part in self._parts.values():
            if part.id in single:
                facts = physical.get(part.line.child_revision.id)
                known = in_file.get(part.id) or [(facts.material if facts else None) or ""]
            elif part.line is None and part.id not in holders and part.above.isdisjoint(single):
                # Nobody knows what a part without a line is made of, except its CAD file.
                known = in_file.get(part.id, [])
                if not known and self.has_lines:
                    continue
            else:
                continue
            result[part.id] = "\n".join(known)
        return result

    def _named(
        self, kinds: Iterable[Iterable[str]]
    ) -> tuple[dict[str, FindablePart], list[str]]:
        """The parts of each kind. Whole words win: "pin" is not a pinion if there is a pin."""
        matched: dict[str, FindablePart] = {}
        unknown = []
        parts = self._parts.values()
        for words in kinds:
            whole = [_pattern(word, whole=True) for word in words]
            some = [_pattern(word, whole=False) for word in words]
            hits = [
                part
                for part in parts
                if all(p.search(part.names) or p.search(part.keys) for p in whole)
            ] or [part for part in parts if all(p.search(part.names) for p in some)]
            if not hits:
                # "The steel bolts" are called bolts, and made of steel.
                made_of = [
                    _pattern(material, whole=True)
                    for word in words
                    for material in _material_words(word)
                ]
                hits = [
                    self._parts[key]
                    for key, material in self._materials().items()
                    if all(
                        name.search(self._parts[key].names)
                        or metal.search(" ".join(_material_words(material)))
                        for name, metal in zip(whole, made_of, strict=True)
                    )
                ]
            if not hits:
                unknown.append(" ".join(words))
            matched.update((part.id, part) for part in hits)
        return matched, unknown

    def names_of(self, ids: Iterable[str]) -> list[str]:
        return [self._parts[key].name for key in ids if key in self._parts]

    def examples(self, count: int = 5) -> list[str]:
        """Names of a few different parts, the main ones that can be shown first."""
        names: dict[str, str] = {}
        for part in sorted(
            self._parts.values(), key=lambda part: (not part.in_model, len(part.above))
        ):
            # Bolt-1 and Bolt-2 are one example.
            names.setdefault(re.sub(r"[\W_]*\d*$", "", part.name).casefold(), part.name)
        return list(names.values())[:count]


def _outermost(matched: dict[str, FindablePart]) -> FoundParts:
    """What is inside a found part is shown with it."""
    found = [part for part in matched.values() if part.above.isdisjoint(matched)]
    parts = [part for part in found if part.in_model]
    # A line that fits several parts of the same name has no part of its own, but is shown.
    shown = {part.name.casefold() for part in parts}
    return FoundParts(
        parts,
        [
            part
            for part in found
            if not part.in_model
            and shown.isdisjoint(
                (name or "").casefold() for name in (part.name, part.line.reference_designator)
            )
        ],
    )


def _material_words(text: str) -> list[str]:
    names = [name for name in text.splitlines() if not _NO_REAL_MATERIAL.match(name.strip())]
    return " ".join(names).casefold().replace("aluminum", "aluminium").split()


def _parts_list(
    db: Session, principal: Principal, item: Item, revision: Revision
) -> tuple[list, bool]:
    """The lines, and whether the list is closed to the user."""
    if item.part_type != "ASSEMBLY":
        return [], False
    try:
        return read_bom(revision.id, db, principal, 20).occurrences, False
    except HTTPException as error:
        # A component of another project closes the parts list, but not the 3D model.
        if error.status_code != 403:
            raise
        return [], True


def _with_parents(lines: list, parent: Any = None) -> Iterable[tuple[Any, Any]]:
    for line in lines:
        yield line, parent
        yield from _with_parents(line.children, line)


def _model_parts(preview: PreviewStructure) -> dict[str, FindablePart]:
    whole = preview.whole()
    parts = {}
    for preview_id, item in preview.items.items():
        name = item.get("name")
        name = name.strip() if isinstance(name, str) else ""
        if (
            not name
            or preview_id == whole
            or not 0 < len(preview_id) <= MAX_ID
            or not preview.is_component(preview_id, (None, "part", "assembly", "body", "mesh"))
            # FreeCAD's coordinate systems, which the viewer leaves out as well.
            or re.fullmatch(r"origin\d*", name, re.IGNORECASE)
        ):
            continue
        parts[preview_id] = FindablePart(
            preview_id,
            name,
            in_model=True,
            names=_searchable([name]),
            above=frozenset(preview.above(preview_id)),
            material=_material_of(item),
        )
    return parts


def _material_of(item: dict) -> str | None:
    properties = item.get("properties")
    value = item.get("material") or (
        properties.get("material") if isinstance(properties, dict) else None
    )
    if not isinstance(value, str) or _NO_REAL_MATERIAL.match(value.strip()):
        return None
    return value.strip()
