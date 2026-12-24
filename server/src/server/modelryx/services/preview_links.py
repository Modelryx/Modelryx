"""Links the lines of a parts list to the parts of a 3D preview.

See docs/architecture/model-colors.md for the rules. Nothing is guessed from order, position or
shape: a line that cannot be told apart from another one gets no link.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol


class Line(Protocol):
    id: Any
    occurrence_key: str
    source_reference: str | None
    reference_designator: str | None
    children: list


@dataclass
class PreviewLinks:
    """IDs of parts-list lines, and the IDs of the 3D parts they belong to."""

    matches: dict[str, str] = field(default_factory=dict)
    # The links that rest on a name instead of an ID from the CAD system.
    by_name: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)


class PreviewStructure:
    """The structure that a worker wrote for the 3D preview."""

    def __init__(self, items: Any):
        self.items: dict[str, dict] = {}
        self.repeated: set[str] = set()
        self.children: dict[str, list[str]] = defaultdict(list)
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("occurrenceId"), str):
                continue
            preview_id = item["occurrenceId"]
            if preview_id in self.items:
                self.repeated.add(preview_id)
                continue
            self.items[preview_id] = item
        for preview_id, item in self.items.items():
            parent = item.get("parentOccurrenceId")
            if isinstance(parent, str) and parent != preview_id:
                self.children[parent].append(preview_id)

    def below(self, preview_id: str | None) -> list[str]:
        """Everything below an item, from the top down; the whole preview without one."""
        if preview_id is None:
            return list(self.items)
        found: list[str] = []
        seen = {preview_id}
        todo = list(self.children[preview_id])
        while todo:
            current = todo.pop(0)
            if current in seen:
                continue
            seen.add(current)
            found.append(current)
            todo.extend(self.children[current])
        return found

    def above(self, preview_id: str) -> Iterable[str]:
        seen = {preview_id}
        parent = self.items[preview_id].get("parentOccurrenceId")
        while isinstance(parent, str) and parent in self.items and parent not in seen:
            yield parent
            seen.add(parent)
            parent = self.items[parent].get("parentOccurrenceId")

    def whole(self) -> str | None:
        """The model itself, if one item holds all the others. It is not one of its own parts."""
        roots = [i for i in self.items if next(iter(self.above(i)), None) is None]
        return roots[0] if len(roots) == 1 and self.children[roots[0]] else None

    def is_component(
        self, preview_id: str, types: Collection[str | None] = (None, "part", "assembly")
    ) -> bool:
        """A joint repeats the parts that it holds, and features only have the name of a part."""
        if self.items[preview_id].get("nodeType") not in types:
            return False
        return all(
            self.items[parent].get("nodeType") != "joint" for parent in self.above(preview_id)
        )


def _native_keys(line: Line) -> set[str]:
    """What the CAD system calls the occurrence. Check-in puts the file of the parent in front."""
    keys = {str(line.id), line.occurrence_key, line.source_reference}
    if "::" in line.occurrence_key:
        keys.add(line.occurrence_key.split("::", 1)[1])
    return {key for key in keys if key}


def link_preview(lines: list, items: Any) -> PreviewLinks:
    """``items`` is the item list of ``model-preview.json``."""
    preview = PreviewStructure(items)
    links = PreviewLinks()
    _link_level(lines, None, preview, links)
    return links


def _link_level(
    lines: list, scope: str | None, preview: PreviewStructure, links: PreviewLinks
) -> None:
    """Link the lines of one assembly to what is inside its 3D part."""
    inside = preview.below(scope)
    by_key: dict[str, set[str]] = defaultdict(set)
    for preview_id in inside:
        for key in (preview_id, preview.items[preview_id].get("sourceObjectId")):
            if isinstance(key, str) and key:
                by_key[key].add(preview_id)
    options = {
        str(line.id): set().union(*(by_key.get(key, set()) for key in _native_keys(line)))
        for line in lines
    }
    claims = defaultdict(int)
    for found in options.values():
        if len(found) == 1:
            claims[next(iter(found))] += 1
    linked: dict[str, str] = {}
    for line_id, found in options.items():
        preview_id = next(iter(found)) if len(found) == 1 else None
        if preview_id and claims[preview_id] == 1 and preview_id not in preview.repeated:
            linked[line_id] = preview_id

    # By name, for lines without an ID and among the items that no line has yet.
    # The assembly itself is not one of its components, even with the same name.
    whole = preview.whole() if scope is None else None
    names = defaultdict(int)
    for line in lines:
        names[(line.reference_designator or "").strip()] += 1
    named: dict[str, list[str]] = defaultdict(list)
    taken = set(linked.values())
    for preview_id in inside:
        name = preview.items[preview_id].get("name")
        if (
            isinstance(name, str)
            and names.get(name.strip())
            and name.strip()
            and preview_id not in taken
            and preview_id != whole
            and preview.is_component(preview_id)
        ):
            named[name.strip()].append(preview_id)
    # A part inside another component of this level belongs to that component's own parts list.
    components = taken.union(*named.values())
    for line in lines:
        line_id = str(line.id)
        if line_id in linked:
            continue
        name = (line.reference_designator or "").strip()
        found = [
            preview_id
            for preview_id in named.get(name, [])
            if not components.intersection(_until(preview.above(preview_id), scope))
        ]
        if len(found) == 1 and names[name] == 1 and found[0] not in preview.repeated:
            linked[line_id] = found[0]
            links.by_name.append(line_id)
        elif found or options[line_id]:
            links.ambiguous.append(line_id)
        else:
            links.unmapped.append(line_id)

    links.matches.update(linked)
    for line in lines:
        if not line.children:
            continue
        part = linked.get(str(line.id))
        if part is None:
            links.unmapped.extend(str(child.id) for child in _all(line.children))
        else:
            _link_level(line.children, part, preview, links)


def _until(ids: Iterable[str], stop: str | None) -> Iterable[str]:
    for value in ids:
        if value == stop:
            return
        yield value


def _all(lines: list) -> Iterable:
    for line in lines:
        yield line
        yield from _all(line.children)
