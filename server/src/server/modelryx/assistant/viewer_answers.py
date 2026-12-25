"""Answers questions that change the 3D view. See docs/ai/viewer-control.md.

The server finds the parts and says what it asks of the view. Only the page knows what it can show,
and adds that below the answer.
"""

import re
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import read_bom
from modelryx.api.engineering_changes import _read_targets, can_read_changes
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.models import EngineeringChange, Item, Revision
from modelryx.services.model_annotations import (
    AnnotationQuery,
    annotation_lines,
    annotations_of,
    count_text,
)
from modelryx.services.viewer_parts import (
    MAX_PARTS,
    FindablePart,
    FoundParts,
    PartQuery,
    ViewerParts,
    named_parts,
)

from .cad_views import annotations_in, find_view, hidden_text, no_such_view, views_of
from .drawing_questions import current_metadata
from .models import (
    AssistantReference,
    AssistantViewerAction,
    AssistantViewerClashes,
    AssistantViewerMove,
    AssistantViewerParts,
    AssistantViewerPartsStep,
    AssistantViewerPmi,
    AssistantViewerSection,
)
from .view_requests import Section, ViewRequest, parse_view_request

# Links below an answer about the 3D view. The answer itself counts all parts.
MAX_REFERENCES = 20
MAX_STEPS = 10

_COLORED = {
    "material": "colored by material",
    "class": "colored by class",
    "standard": "colored by standard status",
    "release": "colored by release state",
    "cad": "with the colors of the CAD file",
}
_WAYS = {
    "left": "to the left",
    "right": "to the right",
    "up": "up",
    "down": "down",
    "nearer": "towards you",
    "farther": "away from you",
}
_EFFECTS = {
    "hide": "hidden",
    "show": "visible again",
    "isolate": "all that stays visible",
    "select": "selected",
}


class NothingToShow(Exception):
    """Why these parts cannot be found, as a sentence for the user."""


@dataclass
class _Answer:
    """What the pieces of a request add up to."""

    sentences: list[str] = field(default_factory=list)
    components: dict[uuid.UUID, Any] = field(default_factory=dict)
    summary: dict = field(default_factory=lambda: {"match_count": 0, "in_model_count": 0})
    # What an AI model gets to see of the parts: names of those that match, no others.
    details: list[dict] = field(default_factory=list)


def view_request(message: str) -> ViewRequest:
    """For a message that asks to show parts, even if a piece of it is not understood."""
    request = parse_view_request(message)
    if request is not None:
        return request
    kinds = named_parts(message)
    if not kinds:
        raise HTTPException(
            status_code=422,
            detail="Name the components to show, for example bearings or bolts",
        )
    do = "isolate" if re.search(r"\bisolate\b", message, re.IGNORECASE) else "select"
    return ViewRequest(parts=((do, PartQuery(kinds=tuple(map(tuple, kinds)))),))


def pmi_to_show(found: list[dict], everything: list[dict]) -> AssistantViewerPmi:
    """For the 3D view: what was found of the annotations of a model, which must not be nothing."""
    if len(found) == len(everything):
        return AssistantViewerPmi()
    return AssistantViewerPmi(ids=[str(entry["stable_id"]) for entry in found[:MAX_PARTS]])


class ViewerAnswers:
    def __init__(
        self,
        db: Session,
        principal: Principal,
        settings: Settings,
        item: Item,
        revision: Revision,
        # All readable revisions of the item, oldest first.
        revisions: list[Revision],
    ):
        self.db = db
        self.principal = principal
        self.item = item
        self.revision = revision
        self.revisions = revisions
        self.parts = ViewerParts(db, principal, settings, item, revision)
        self.details: list[dict] = []

    def answer(self, request: ViewRequest):
        from .service import ToolResult

        queries = [query for _, query in request.parts]
        if isinstance(request.section, Section) and request.section.through:
            queries.append(request.section.through)
        clash_queries = (
            [query for query in (request.clashes.first, request.clashes.second) if query]
            if request.clashes
            else []
        )
        queries.extend(clash_queries)
        if self.item.part_type != "ASSEMBLY" and any(query.about_items for query in queries):
            raise HTTPException(status_code=409, detail="Current item is not an assembly")
        if not self.parts.has_model:
            if request.view_only:
                return ToolResult(
                    "This revision has no 3D preview, so there is no view to change.", [], [], {}
                )
            if self.item.part_type != "ASSEMBLY":
                raise HTTPException(status_code=409, detail="This revision has no 3D preview")

        answer = _Answer()
        self.details = answer.details
        view = self._cad_view(request.cad_view, answer) if request.cad_view else None
        steps = []
        alone = len(request.parts) == 1
        for do, query in request.parts[:MAX_STEPS]:
            if query.empty:
                steps.append(AssistantViewerPartsStep(do=do))
                continue
            chosen = self._choose(
                query, answer, effect=None if alone and do in {"select", "isolate"} else do
            )
            if chosen:
                steps.append(AssistantViewerPartsStep(**chosen.model_dump(), do=do))
        section = request.section
        if isinstance(section, Section):
            through = None
            if section.through:
                through = self._choose(section.through, answer)
            section = (
                AssistantViewerSection(
                    axis=section.axis,
                    through=through,
                    position=section.position,
                    move=section.move
                    and AssistantViewerMove(toward=section.move[0], by=section.move[1]),
                    flip=section.flip,
                )
                if through or not section.through
                else None
            )
        clashes = None
        if request.clashes:
            sides = [self._choose(query, answer) for query in clash_queries]
            # Comparing only one of two sides would answer another question.
            if all(sides):
                first, second = [*sides, None, None][:2]
                clashes = AssistantViewerClashes(first=first, second=second)
        pmi = request.pmi
        if isinstance(pmi, AnnotationQuery):
            # Without the view, these would be the annotations of the whole model.
            if request.cad_view and not view:
                pmi = None
            else:
                pmi = self._annotations(pmi, answer, view)
        # Nothing was found, so there is nothing to clear the selection or fit the picture for.
        lost = (
            any(not query.empty for query in queries)
            and pmi is None
            and view is None
            and not any(step.ids or step.selected for step in steps)
            and not isinstance(section, AssistantViewerSection)
            and clashes is None
            and _only_prepares(request)
        )
        if lost:
            steps = []
        action = AssistantViewerAction(
            snapshot_id=self.parts.snapshot_id,
            show_all=request.show_all,
            parts=steps,
            section=section,
            explosion=request.explosion,
            color_by=request.color_by,
            look_from=request.look_from,
            fit=request.fit and not lost,
            clashes=clashes,
            cad_view=view and view["name"],
            pmi=pmi,
        )
        changes = action.model_dump(
            mode="json", exclude_defaults=True, exclude={"snapshot_id", "parts"}
        )
        if changes and self.parts.has_model:
            # What is found on the model is described already.
            if set(changes) - {"clashes", "cad_view"} - ({"pmi"} if pmi != "off" else set()):
                answer.sentences.append(_describe(action))
            if clashes:
                answer.sentences.append(_describe_check(clashes))
        elif not steps and (queries or request.pmi or request.cad_view) and self.parts.has_model:
            answer.sentences.append("The 3D view stays as it is.")
        if queries and not self.parts.has_model:
            answer.sentences.append("This revision has no 3D preview to show them in.")
        if isinstance(changes.get("section"), dict):
            # The parts are counted already.
            changes["section"].pop("through", None)
        if "clashes" in changes:
            changes["clashes"] = sorted(changes["clashes"])
        if isinstance(pmi, AssistantViewerPmi):
            changes["pmi"] = len(pmi.ids) or "all"
        return ToolResult(
            " ".join(answer.sentences),
            [_reference(line) for line in list(answer.components.values())[:MAX_REFERENCES]],
            [action] if self.parts.has_model and (steps or changes) else [],
            {
                **answer.summary,
                "revision_id": str(self.revision.id),
                "action": request.parts[0][0] if alone else None,
                "part_ids": [part_id for step in steps for part_id in step.ids][:100],
                "view": changes,
            },
        )

    def _cad_view(self, name: str, answer: _Answer) -> dict | None:
        """Adds the view of the CAD file with this name to the answer. None if there is none."""
        metadata, _ = current_metadata(self.db, self.revision)
        views = views_of(metadata)
        view = find_view(views, name)
        if view is None:
            sentence = no_such_view(name, views)
            answer.summary["unresolved"] = True
            answer.details.append({"problem": sentence})
        else:
            shown = annotations_in(view, annotations_of(metadata))
            cut = ", with its cut" if view.get("section") else ""
            sentence = f'View "{view["name"]}" of the CAD file{cut}: {count_text(shown)}.'
            if hidden := hidden_text(view):
                sentence += f" It hides {hidden}."
            answer.details.append({"cad_view": view["name"], "annotations": len(shown)})
        answer.sentences.append(sentence)
        return view

    def _annotations(
        self, query: AnnotationQuery, answer: _Answer, view: dict | None = None
    ) -> AssistantViewerPmi | None:
        """Adds what is on the model of these kinds to the answer. None if there is nothing."""
        metadata, reason = current_metadata(self.db, self.revision)
        everything = annotations_of(metadata)
        where = "The 3D model"
        if view:
            everything, where = annotations_in(view, everything), "This view"
        found = query.find(everything)
        lines = annotation_lines(found)
        detail: dict = {"annotations": len(found), "texts": lines[:20]}
        if found:
            shown = "; ".join(lines[:5]) + (f"; and {len(lines) - 5:,} more" if lines[5:] else "")
            sentence = f"{where} has {len(found):,} {query.describe(len(found))}: {shown}."
        elif everything:
            sentence = f"{where} has no {query.describe(0)}."
        else:
            because = f": {reason}" if reason else ""
            sentence = f"No dimensions or tolerances on the 3D model are recorded{because}."
        if not found:
            detail["problem"] = sentence
        answer.sentences.append(sentence)
        answer.details.append(detail)
        return pmi_to_show(found, everything) if found else None

    def _choose(
        self, query: PartQuery, answer: _Answer, *, effect: str | None = None
    ) -> AssistantViewerParts | None:
        """Adds what was found to the answer. None if there is nothing for the 3D view."""
        if query.selected:
            return AssistantViewerParts(selected=True)
        summary = answer.summary
        summary.setdefault("terms", []).extend(" ".join(words) for words in query.kinds)
        try:
            found, one, many, noun = self._find(query)
        except NothingToShow as reason:
            answer.sentences.append(str(reason))
            answer.details.append({"count": 0, "problem": str(reason)})
            return None
        everything = [*found.parts, *found.not_in_model]
        unknown = " or ".join(f'"{name}"' for name in found.unknown)
        if found.unknown:
            summary["unresolved"] = True
        answer.details.append(
            {
                "count": len(everything),
                "matching": many,
                "names": _first_names(everything),
                **({"not_found": found.unknown} if found.unknown else {}),
                **(
                    {"not_in_3d_model": _first_names(found.not_in_model)}
                    if found.not_in_model
                    else {}
                ),
                **(
                    {"subassemblies_not_shown": _first_names(found.subassemblies)}
                    if found.subassemblies
                    else {}
                ),
            }
        )
        summary["match_count"] += len(everything)
        summary["in_model_count"] += len(found.parts)
        if not everything:
            if found.unknown and not query.has_condition:
                examples = self.parts.examples()
                answer.sentences.append(
                    f"I found no part that matches {unknown}."
                    + (f" Some parts that are there: {', '.join(examples)}." if examples else "")
                )
            else:
                answer.sentences.append(f"I found no single part that {one}.")
        else:
            count = len(everything)
            answer.sentences.append(
                f"{count:,} {noun if count == 1 else noun + 's'} {one if count == 1 else many}: "
                f"{_some_names(everything)}."
            )
        if found.subassemblies:
            ending = "y" if len(found.subassemblies) == 1 else "ies"
            answer.sentences.append(
                f"The same is true of the subassembl{ending} {_some_names(found.subassemblies)}, "
                "not shown as a whole because the parts inside can differ."
            )
        if everything and self.parts.has_model and found.not_in_model:
            answer.sentences.append(
                f"{_some_names(found.not_in_model)}"
                f"{' is' if len(found.not_in_model) == 1 else ' are'}"
                " in the parts list, but not clearly in the 3D model."
            )
        if everything and unknown:
            answer.sentences.append(f"I found no part that matches {unknown}.")
        shown = found.parts[:MAX_PARTS]
        if len(shown) < len(found.parts):
            answer.sentences.append(f"The 3D view gets the first {len(shown):,} of them.")
        for part in everything:
            if part.line is not None:
                answer.components.setdefault(part.line.child_revision.id, part.line)
        if not shown or not self.parts.has_model:
            return None
        if effect:
            answer.sentences.append(
                f"{'It is' if len(shown) == 1 else 'They are'} {_EFFECTS[effect]}."
            )
        return AssistantViewerParts(ids=[part.id for part in shown])

    # -------------------------------------------------------------- the parts

    def _find(self, query: PartQuery) -> tuple[FoundParts, str, str, str]:
        """The parts, what they have in common for one and for several, and what they are."""
        if query.about_items and not self.parts.has_lines:
            raise NothingToShow(
                "You cannot read all components of this assembly, so I cannot tell."
                if self.parts.closed
                else "This assembly has no parts list in Modelryx, so I cannot tell."
            )
        one: list[str] = []
        many: list[str] = []
        items = lines = None
        if query.modified:
            lines, code = self._modified_lines()
            one.append(f"was added or changed since assembly revision {code}")
            many.append(f"were added or changed since assembly revision {code}")
        if query.change:
            change, items = self._change(query.change)
            one.append(f'is in {change.number} "{change.title}"')
            many.append(f'are in {change.number} "{change.title}"')
        found = self.parts.find(query, items=items, lines=lines)
        known = " or ".join(
            f'"{name}"' for name in map(" ".join, query.kinds) if name not in found.unknown
        )
        if known or query.kinds:
            wanted = known or " or ".join(f'"{name}"' for name in map(" ".join, query.kinds))
            one.insert(0, f"matches {wanted}")
            many.insert(0, f"match {wanted}")
        if query.states:
            names = " or ".join(
                dict.fromkeys(
                    state.split(":")[-1].lower().replace("_", " ") for state in query.states
                )
            )
            names = {"working": "in work"}.get(names, names)
            one.append(f"is {'not ' if query.negated else ''}{names}")
            many.append(f"are {'not ' if query.negated else ''}{names}")
        if query.materials:
            names = " or ".join(f'"{name}"' for name in query.materials)
            one.append(f"is made of {names}")
            many.append(f"are made of {names}")
        for missing, name in ((query.no_material, "material"), (query.no_class, "class")):
            if missing:
                one.append(f"has no {name}")
                many.append(f"have no {name}")
        noun = "component" if query.modified else "part"
        return found, " and ".join(one), " and ".join(many), noun

    def _change(self, number: str) -> tuple[EngineeringChange, set[uuid.UUID]]:
        """The change with this number, or the only one that begins with it, and its items."""
        if not can_read_changes(self.principal):
            raise NothingToShow(
                "Engineering changes can only be read by designers, reviewers and administrators."
            )
        rows = self.db.scalars(
            select(EngineeringChange)
            .where(func.upper(EngineeringChange.number).startswith(number, autoescape=True))
            .order_by(func.length(EngineeringChange.number), EngineeringChange.number)
            .limit(20)
        ).all()
        readable = []
        for change in rows:
            try:
                targets = _read_targets(self.db, change.id, self.principal)
            except HTTPException:
                # A change with an item that the user cannot read does not exist for them.
                continue
            items = {target.item_id for target, _, _ in targets}
            if change.number.upper() == number:
                return change, items
            readable.append((change, items))
        if not readable:
            raise NothingToShow(f"I found no engineering change {number} that you can read.")
        if len(readable) > 1:
            raise NothingToShow(
                f"Several engineering changes begin with {number}. Use the whole number."
            )
        return readable[0]

    def _modified_lines(self) -> tuple[set[str], str]:
        index = next(
            (index for index, row in enumerate(self.revisions) if row.id == self.revision.id), -1
        )
        if index <= 0:
            raise NothingToShow("There is no earlier readable assembly revision to compare.")
        previous = self.revisions[index - 1]
        before = dict(_bom_paths(read_bom(previous.id, self.db, self.principal, 20).occurrences))
        now = _bom_paths(read_bom(self.revision.id, self.db, self.principal, 20).occurrences)
        modified = {
            str(row.id)
            for path, row in now
            if (old := before.get(path)) is None
            or old.child_revision.id != row.child_revision.id
            or old.quantity != row.quantity
        }
        if not modified:
            raise NothingToShow(
                f"No current components changed from revision {previous.revision_code}."
            )
        return modified, previous.revision_code


def _only_prepares(request: ViewRequest) -> bool:
    """Besides parts, the request changes nothing that somebody can have asked for by itself."""
    return (
        not request.show_all
        and request.section != "off"
        and request.explosion is None
        and request.color_by is None
        and request.look_from is None
    )


def _describe_check(clashes: AssistantViewerClashes) -> str:
    """The page does the check, so the result is not known here."""
    if clashes.second:
        what = "compares them with each other"
    elif clashes.first:
        what = "compares them with all other parts"
    else:
        what = "compares all visible parts"
    return (
        f"The clash check {what}. It finds parts that take up the same space, not parts that "
        "only touch. The result is shown below."
    )


def _describe(action: AssistantViewerAction) -> str:
    """The view without its parts, in one sentence."""
    pieces = []
    if action.show_all:
        pieces.append("everything visible")
    if action.section == "off":
        pieces.append("without a cut")
    elif action.section:
        cut = action.section
        axis = f" across {action.section.axis.upper()}" if action.section.axis else ""
        through = " through the part" if action.section.through else " through the middle"
        if action.section.through and len(action.section.through.ids) != 1:
            through = " through the parts"
        if cut.move:
            pieces.append(f"the cut moved {_WAYS[cut.move.toward]}")
        elif cut.position is not None:
            pieces.append(f"cut{axis} at {cut.position:.0%}")
        elif not cut.flip or cut.through or cut.axis:
            pieces.append(f"cut{axis}{through}")
        if cut.flip:
            pieces.append("the other side of the cut removed")
    if action.explosion is not None:
        pieces.append(f"exploded by {action.explosion:.0%}" if action.explosion else "assembled")
    if action.color_by:
        pieces.append(_COLORED[action.color_by])
    if action.look_from:
        pieces.append(
            "in the isometric view"
            if action.look_from == "iso"
            else f"seen from the {action.look_from}"
        )
    # "Reset the view" says enough without it.
    if action.pmi == "off" and not (action.show_all and action.fit):
        pieces.append("without dimensions and tolerances")
    if action.fit:
        pieces.append("fitted to the window")
    return f"3D view: {', '.join(pieces)}."


def _reference(line: Any) -> AssistantReference:
    return AssistantReference(
        type="ITEM",
        item_id=line.child_part.id,
        revision_id=line.child_revision.id,
        item_number=line.child_part.part_number,
        revision_code=line.child_revision.revision_code,
        label=(
            f"{line.child_part.part_number} — {line.child_part.name}, "
            f"revision {line.child_revision.revision_code}"
        ),
    )


def merge_views(actions: list[AssistantViewerAction]) -> AssistantViewerAction | None:
    """Several changes for one answer, as one step with one undo. The last word counts."""
    if not actions:
        return None
    values: dict = {}
    steps: list = []
    for action in actions:
        if action.show_all:
            # Everything comes first in a step, and would bring back what was hidden before.
            steps = []
        steps.extend(action.parts)
        for name, value in action:
            if name not in {"type", "parts"} and value is not None and value is not False:
                values[name] = value
    return AssistantViewerAction(
        **{"snapshot_id": actions[-1].snapshot_id, **values, "parts": steps[-MAX_STEPS:]}
    )


def _first_names(parts: list[FindablePart], limit: int = 20) -> list[str]:
    return list(dict.fromkeys(part.name for part in parts))[:limit]


def _some_names(parts: Iterable[FindablePart], limit: int = 5) -> str:
    """The first few names, each once, and how many parts there are besides."""
    counts: dict[str, int] = {}
    for part in parts:
        counts[part.name] = counts.get(part.name, 0) + 1
    # "And 1 more" is no shorter than its name.
    if len(counts) == limit + 1:
        limit += 1
    named = [f"{name} ({n}×)" if n > 1 else name for name, n in list(counts.items())[:limit]]
    rest = sum(list(counts.values())[limit:])
    if rest:
        named.append(f"{rest:,} more")
    return " and ".join([", ".join(named[:-1]), named[-1]] if len(named) > 1 else named)


def _bom_paths(lines: list, above: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every line with its place. Two subassemblies can use the same key for different parts."""
    for line in lines:
        path = (*above, line.occurrence_key)
        yield path, line
        yield from _bom_paths(line.children, path)
