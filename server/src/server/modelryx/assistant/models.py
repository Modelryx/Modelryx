import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from modelryx.services.model_view_state import PartId
from modelryx.services.viewer_parts import MAX_ID, MAX_PARTS


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceContext(StrictModel):
    page: str = Field(min_length=1, max_length=100)


class ItemContext(StrictModel):
    item_id: uuid.UUID
    revision_id: uuid.UUID | None = None


class AssemblyContext(StrictModel):
    item_id: uuid.UUID
    revision_id: uuid.UUID | None = None
    selected_occurrence_id: uuid.UUID | None = None


class RepresentationContext(StrictModel):
    type: Literal["MODEL", "DRAWING"] | None = None
    id: uuid.UUID | None = None


class SelectionContext(StrictModel):
    object_ids: list[str] = Field(default_factory=list, max_length=100)


class ValidationContext(StrictModel):
    job_id: uuid.UUID


class SearchContext(StrictModel):
    session_id: uuid.UUID


class ViewSectionContext(StrictModel):
    axis: Literal["x", "y", "z"]
    position: float = Field(ge=0, le=1)
    flipped: bool = False


class ViewContext(StrictModel):
    """What the 3D view of the open item is set to. Its presence says that the page has one."""

    # The model is on the screen, not on another tab.
    open: bool = False
    # The first few, by their IDs in the 3D file.
    selected: list[PartId] = Field(default_factory=list, max_length=20)
    selected_count: int = Field(default=0, ge=0, le=1_000_000)
    section: ViewSectionContext | None = None
    explosion: float = Field(default=0, ge=0, le=1)
    color_by: Literal["material", "class", "standard", "release"] | None = None
    # Dimensions and tolerances are shown on the model.
    pmi: bool = False
    # Those of this view of the CAD file, by its name.
    cad_view: Annotated[str, Field(min_length=1, max_length=255)] | None = None


class AssistantContext(StrictModel):
    workspace: WorkspaceContext | None = None
    item: ItemContext | None = None
    assembly: AssemblyContext | None = None
    representation: RepresentationContext | None = None
    selection: SelectionContext | None = None
    validation: ValidationContext | None = None
    search: SearchContext | None = None
    where_used_scope: Literal["current", "released"] | None = None
    view: ViewContext | None = None


class AssistantMessageRequest(StrictModel):
    conversation_id: uuid.UUID | None = None
    message: str = Field(min_length=2, max_length=4000)
    context: AssistantContext

    @model_validator(mode="after")
    def reject_blank_message(self) -> "AssistantMessageRequest":
        if not self.message.strip():
            raise ValueError("message must contain non-whitespace characters")
        return self


class AssistantReference(StrictModel):
    type: Literal["ITEM", "REVISION", "METADATA", "ASSEMBLY", "SEARCH_RESULT", "VALIDATION"]
    item_id: uuid.UUID
    revision_id: uuid.UUID | None = None
    item_number: str
    revision_code: str | None = None
    label: str


class AssistantSource(StrictModel):
    """A cited passage from the knowledge layer (L1): a procedure, standard, known issue,
    best practice, change record or engineering document, or a revision's indexed record."""

    evidence_id: str | None = Field(default=None, max_length=16)
    source_id: uuid.UUID
    chunk_id: uuid.UUID
    source_type: str = Field(max_length=64)
    title: str = Field(max_length=512)
    section: str | None = Field(default=None, max_length=255)
    page: int | None = None
    lifecycle_state: str | None = Field(default=None, max_length=64)
    item_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None


class AssistantProposal(StrictModel):
    """A change the assistant prepared (L4). Nothing is applied until the user confirms it
    through /api/v1/ai/actions/proposals/{id}/confirm."""

    id: uuid.UUID
    evidence_id: str | None = Field(default=None, max_length=16)
    tool_name: str = Field(max_length=100)
    risk: str = Field(max_length=16)
    status: str = Field(max_length=16)
    preview: dict[str, Any]
    expires_at: datetime


class AssistantAction(StrictModel):
    type: Literal["OPEN_ITEM", "OPEN_REVISION"]
    item_id: uuid.UUID
    revision_id: uuid.UUID | None = None


class AssistantComparisonAction(StrictModel):
    type: Literal["OPEN_COMPARISON"] = "OPEN_COMPARISON"
    item_id: uuid.UUID
    from_revision_id: uuid.UUID
    to_revision_id: uuid.UUID
    comparison_id: uuid.UUID


class AssistantViewerParts(StrictModel):
    # IDs in the structure of the 3D preview, not lines of the parts list.
    ids: list[Annotated[str, Field(min_length=1, max_length=MAX_ID)]] = Field(
        default_factory=list, max_length=MAX_PARTS
    )
    # What the user has selected in the view, instead of IDs.
    selected: bool = False


class AssistantViewerPartsStep(AssistantViewerParts):
    # Selecting no parts clears the selection.
    do: Literal["select", "isolate", "hide", "show"]


class AssistantViewerMove(StrictModel):
    toward: Literal["left", "right", "up", "down", "nearer", "farther"]
    by: float = Field(gt=0, le=1)


class AssistantViewerSection(StrictModel):
    # Without an axis, the one that faces the user the most.
    axis: Literal["x", "y", "z"] | None = None
    # Without parts, a place or a move, through the middle of the model.
    through: AssistantViewerParts | None = None
    # Share of the size of the model on the axis.
    position: float | None = Field(default=None, ge=0, le=1)
    # Moves the cut that is there, as the user sees it.
    move: AssistantViewerMove | None = None
    # Removes the other side of the cut.
    flip: bool = False


class AssistantViewerClashes(StrictModel):
    """Which parts to compare. Without the second ones, with all others; without any, all."""

    first: AssistantViewerParts | None = None
    second: AssistantViewerParts | None = None


class AssistantViewerPmi(StrictModel):
    """Which dimensions, tolerances and notes to show on the model. Without IDs, all."""

    ids: list[Annotated[str, Field(min_length=1, max_length=MAX_ID)]] = Field(
        default_factory=list, max_length=MAX_PARTS
    )


class AssistantViewerAction(StrictModel):
    """Changes the picture of the open 3D model. See docs/ai/viewer-control.md.

    What is null stays as it is.
    """

    type: Literal["SET_VIEW"] = "SET_VIEW"
    # The content that the IDs belong to.
    snapshot_id: uuid.UUID | None
    show_all: bool = False
    # One after the other.
    parts: list[AssistantViewerPartsStep] = Field(default_factory=list, max_length=10)
    section: AssistantViewerSection | Literal["off"] | None = None
    # 0 is assembled, 1 the furthest apart.
    explosion: float | None = Field(default=None, ge=0, le=1)
    color_by: Literal["material", "class", "standard", "release", "cad"] | None = None
    look_from: Literal["iso", "front", "back", "left", "right", "top", "bottom"] | None = None
    fit: bool = False
    # A view of the CAD file, by its name, before everything else. It shows its own annotations,
    # or only those of ``pmi``.
    cad_view: str | None = None
    pmi: AssistantViewerPmi | Literal["off"] | None = None
    # Start the clash check of the page, after everything else.
    clashes: AssistantViewerClashes | None = None


class AssistantExportAction(StrictModel):
    """A button that saves a BOM as a file. See docs/architecture/bom-export.md."""

    type: Literal["EXPORT_BOM"] = "EXPORT_BOM"
    item_id: uuid.UUID
    revision_id: uuid.UUID
    # For the name of the file.
    item_number: str
    revision_code: str
    contents: Literal["parts", "structure", "direct"]
    format: Literal["xlsx", "csv"]


class AssemblyImpactRevision(BaseModel):
    item_id: uuid.UUID
    revision_id: uuid.UUID
    item_number: str
    revision_code: str


class AssemblyUsage(AssemblyImpactRevision):
    direct: bool
    total_quantity: int


class AssemblyUsageCheck(BaseModel):
    evidence_id: str
    depth: int
    partial: bool
    assembly_revision_count: int
    assemblies: list[AssemblyUsage]


class AssemblyImpactMatch(AssemblyImpactRevision):
    search_evidence_id: str
    usage: AssemblyUsageCheck | None


class AssemblyImpactCoverage(BaseModel):
    retrieved_revisions: int = Field(ge=0)
    checked_revisions: int = Field(ge=0)
    status: Literal["complete", "partial", "unverified"]


class AssistantAssemblyImpact(StrictModel):
    """Grouped usage per searched revision, for questions asked with no part open."""

    scope: Literal["current", "released"]
    coverage: AssemblyImpactCoverage
    matches: list[AssemblyImpactMatch]


class AssistantMessageResponse(StrictModel):
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    answer: str
    intent: Literal[
        "TOOL_ASSISTED",
        "GUIDANCE",
        "ITEM_SUMMARY",
        "ITEM_METADATA",
        "REVISION_HISTORY",
        "COMPARE_REVISIONS",
        "BOM_QUERY",
        "WHERE_USED",
        "SELECTED_COMPONENT",
        "ENGINEERING_SEARCH",
        "SIMILAR_PART_SEARCH",
        "VALIDATION_DIAGNOSIS",
        "VIEWER_HIGHLIGHT",
        "VIEWER_ISOLATE",
        "VIEWER_MODIFIED_COMPONENTS",
        "VIEWER_CHANGE",
        "SELECTED_WHERE_USED",
        "CHANGE_IMPACT",
        "SIMILAR_SHAPE_SEARCH",
        "DRAWING_QUESTION",
        "MAKE_DRAWING",
        "NEW_PART",
        "REVISION_INSIGHTS",
        "EXPORT_REQUEST",
        "ASSEMBLY_IMPACT",
        "DOCUMENT_SEARCH",
    ]
    references: list[AssistantReference] = Field(default_factory=list)
    actions: list[
        AssistantAction | AssistantComparisonAction | AssistantViewerAction | AssistantExportAction
    ] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Supported phrasings offered when the question could not be answered as asked.
    suggestions: list[str] = Field(default_factory=list, max_length=8)
    assembly_impact: AssistantAssemblyImpact | None = None
    # Knowledge passages the answer cites (L1).
    sources: list[AssistantSource] = Field(default_factory=list, max_length=20)
    # Changes the assistant prepared for the user to confirm or cancel (L4).
    proposals: list[AssistantProposal] = Field(default_factory=list, max_length=5)
    # How a follow-up question was read against the previous turn (AI-06), when it was.
    follow_up: str | None = None
    trace_id: str


class AssistantStoredMessage(StrictModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    context: dict
    response: dict
    created_at: datetime


class AssistantConversationResponse(StrictModel):
    id: uuid.UUID
    title: str
    messages: list[AssistantStoredMessage]
    created_at: datetime
    updated_at: datetime
