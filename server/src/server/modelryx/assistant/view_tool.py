"""The arguments of ``set_3d_view``, the tool with which an AI model changes the 3D view.

The model describes parts and never lists IDs: the server finds them, as for the fixed phrases. See
docs/ai/viewer-control.md.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from modelryx.assistant.view_requests import ClashCheck, Section, ViewRequest
from modelryx.services.model_annotations import AnnotationKind, AnnotationQuery
from modelryx.services.viewer_parts import PartQuery, named_parts

TOOL_NAME = "set_3d_view"

DESCRIPTION = (
    "Change the picture of the 3D model that the user has open: show, hide, isolate or select "
    "parts, cut, explode, color or turn it, show its dimensions and tolerances (PMI), or open a "
    "view of the CAD file. Nothing is stored and the user can undo it. "
    "Describe parts by words of their names, item numbers or classes, or by what is known about "
    "them; the server finds them and returns how many it found and some names. What you leave "
    "out stays as it is. Put everything the user asks for into one call. Also use it when the "
    "user asks which parts of the open model have a state, a material or belong to an "
    "engineering change: do=select."
)

ReleaseState = Literal[
    "WORKING", "IN_APPROVAL", "APPROVED", "RELEASED", "SUPERSEDED", "OBSOLETE"
]
StandardStatus = Literal["PREFERRED", "APPROVED", "RESTRICTED", "OBSOLETE"]


class PartsDescription(BaseModel):
    """All conditions together must be true; within one list, one entry is enough."""

    model_config = ConfigDict(extra="forbid")
    names: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="One entry for each kind of part, such as 'bolt', 'lock nut' or 'BRK-200'",
    )
    release_states: list[ReleaseState] = Field(default_factory=list, max_length=6)
    standard_statuses: list[StandardStatus] = Field(default_factory=list, max_length=4)
    negate_states: bool = Field(default=False, description="Parts that have none of these states")
    materials: list[str] = Field(default_factory=list, max_length=10)
    without_material: bool = False
    without_class: bool = False
    change_number: str | None = Field(
        default=None, max_length=40, description="Parts in this engineering change (ECO-...)"
    )
    modified_since_previous_revision: bool = False
    selected: bool = Field(
        default=False, description="What the user has selected in the view; alone"
    )

    def query(self) -> PartQuery:
        if self.selected:
            return PartQuery(selected=True)
        return PartQuery(
            kinds=tuple(tuple(words) for name in self.names for words in named_parts(name)),
            states=(
                *self.release_states,
                *(f"STANDARD:{status}" for status in self.standard_statuses),
            ),
            negated=self.negate_states,
            materials=tuple(name.strip() for name in self.materials if name.strip()),
            no_material=self.without_material,
            no_class=self.without_class,
            change=(self.change_number or "").strip().upper() or None,
            modified=self.modified_since_previous_revision,
        )

    @classmethod
    def of(cls, query: PartQuery) -> "PartsDescription":
        standard = [state.split(":")[1] for state in query.states if ":" in state]
        return cls(
            names=[" ".join(words) for words in query.kinds][:10],
            release_states=[state for state in query.states if ":" not in state],
            standard_statuses=standard,
            negate_states=query.negated,
            materials=list(query.materials)[:10],
            without_material=query.no_material,
            without_class=query.no_class,
            change_number=query.change,
            modified_since_previous_revision=query.modified,
            selected=query.selected,
        )

    @model_validator(mode="after")
    def describes_something(self) -> "PartsDescription":
        query = self.query()
        if query.empty:
            raise ValueError("describe the parts by a name or a condition")
        others = self.model_dump(exclude={"selected"}, exclude_defaults=True)
        if self.selected and others:
            raise ValueError("selected cannot be combined with other conditions")
        return self


class PartsStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    do: Literal["select", "isolate", "hide", "show"] = Field(
        description="isolate hides all other parts; show brings hidden parts back"
    )
    parts: PartsDescription


class SectionMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    toward: Literal["left", "right", "up", "down", "nearer", "farther"] = Field(
        description="As the user sees it on the screen"
    )
    by: float = Field(
        default=0.1, gt=0, le=1, description="Share of the size of the model; a bit is 0.1"
    )


class SectionArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    axis: Literal["x", "y", "z"] | None = Field(
        default=None, description="Leave out for the axis that faces the user"
    )
    through: PartsDescription | None = None
    position: float | None = Field(
        default=None, ge=0, le=1, description="Place on the axis, as in the workspace view"
    )
    move: SectionMove | None = Field(default=None, description="Moves the cut that is there")
    flip: bool = Field(default=False, description="Removes the other side of the cut")

    @model_validator(mode="after")
    def one_place(self) -> "SectionArguments":
        if sum(value is not None for value in (self.through, self.position, self.move)) > 1:
            raise ValueError("use only one of through, position and move")
        if self.move and self.axis:
            raise ValueError("move keeps the axis of the cut")
        return self


class ClashArguments(BaseModel):
    """Without parts, all visible parts are compared."""

    model_config = ConfigDict(extra="forbid")
    parts: PartsDescription | None = None
    against: PartsDescription | None = Field(
        default=None, description="Only with parts. Without it, all other parts"
    )

    @model_validator(mode="after")
    def has_a_first_side(self) -> "ClashArguments":
        if self.against and not self.parts:
            raise ValueError("name the parts that are compared against these")
        return self


class SetViewArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parts: list[PartsStep] = Field(
        default_factory=list, max_length=5, description="Done one after the other"
    )
    show_all: bool = Field(default=False, description="Shows all hidden parts, before parts")
    clear_selection: bool = False
    section: SectionArguments | None = None
    remove_section: bool = False
    explosion: float | None = Field(
        default=None, ge=0, le=1, description="0 is assembled, 0.5 the usual exploded view"
    )
    color_by: Literal["material", "class", "standard", "release", "cad"] | None = Field(
        default=None, description="cad shows the colors of the CAD file again"
    )
    look_from: Literal["iso", "front", "back", "left", "right", "top", "bottom"] | None = None
    fit: bool = Field(
        default=False,
        description="Brings everything visible into the picture. Selected and isolated parts are "
        "brought into it anyway",
    )
    check_clashes: ClashArguments | None = Field(
        default=None,
        description="Start the check for parts that take up the same space, for all parts ({}), "
        "for some, or between two kinds. The user sees the result, you do not",
    )
    show_pmi: list[AnnotationKind] | None = Field(
        default=None,
        max_length=10,
        description="Show the dimensions, tolerances, datums and notes that are on the model, "
        "only of these kinds; an empty list for all",
    )
    hide_pmi: bool = False
    show_cad_view: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Open a view that the CAD file has, by a name from cad_views in the workspace "
        "view: its direction, its cut and its own annotations; with show_pmi only these of them",
    )

    @model_validator(mode="after")
    def changes_something(self) -> "SetViewArguments":
        if not self.model_dump(exclude_defaults=True):
            raise ValueError("name at least one change of the view")
        if self.section and self.remove_section:
            raise ValueError("use section or remove_section, not both")
        if self.show_pmi is not None and self.hide_pmi:
            raise ValueError("use show_pmi or hide_pmi, not both")
        return self

    def request(self) -> ViewRequest:
        steps = [(step.do, step.parts.query()) for step in self.parts]
        if self.clear_selection:
            steps.insert(0, ("select", PartQuery()))
        section = self.section
        return ViewRequest(
            parts=tuple(steps),
            show_all=self.show_all,
            section="off"
            if self.remove_section
            else section
            and Section(
                section.axis,
                section.through and section.through.query(),
                section.position,
                section.move and (section.move.toward, section.move.by),
                section.flip,
            ),
            explosion=self.explosion,
            color_by=self.color_by,
            look_from=self.look_from,
            fit=self.fit,
            clashes=self.check_clashes
            and ClashCheck(
                self.check_clashes.parts and self.check_clashes.parts.query(),
                self.check_clashes.against and self.check_clashes.against.query(),
            ),
            pmi="off"
            if self.hide_pmi
            else None
            if self.show_pmi is None
            else AnnotationQuery(tuple(dict.fromkeys(self.show_pmi))),
            cad_view=self.show_cad_view,
        )


def as_arguments(request: ViewRequest) -> dict | None:
    """A fixed phrase as the model would have asked it, so that it can build on that."""
    section = request.section if isinstance(request.section, Section) else None
    clashes = request.clashes
    try:
        return SetViewArguments(
            parts=[
                PartsStep(do=do, parts=PartsDescription.of(query))
                for do, query in request.parts
                if not query.empty
            ],
            show_all=request.show_all,
            clear_selection=any(query.empty for _, query in request.parts),
            section=section
            and SectionArguments(
                axis=section.axis, through=section.through and PartsDescription.of(section.through)
            ),
            remove_section=request.section == "off",
            explosion=request.explosion,
            color_by=request.color_by,
            look_from=request.look_from,
            fit=request.fit,
            check_clashes=clashes
            and ClashArguments(
                parts=clashes.first and PartsDescription.of(clashes.first),
                against=clashes.second and PartsDescription.of(clashes.second),
            ),
            show_pmi=list(request.pmi.kinds) if isinstance(request.pmi, AnnotationQuery) else None,
            hide_pmi=request.pmi == "off",
            show_cad_view=request.cad_view,
        ).model_dump(mode="json", exclude_defaults=True)
    except ValueError:
        # More than the tool can take at once.
        return None
