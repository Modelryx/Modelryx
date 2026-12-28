import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


class RequestValidationArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    staging_id: uuid.UUID


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class UpdateItemPropertiesArguments(BaseModel):
    """Fix an item's name, description or category. Lifecycle and status stay manual."""

    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=10_000)
    category: str | None = Field(default=None, max_length=100)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str | None) -> str:
        if value is None or not (value := value.strip()):
            raise ValueError("name must not be null or blank")
        return value

    @model_validator(mode="after")
    def changes_something(self) -> "UpdateItemPropertiesArguments":
        if not self.model_fields_set & {"name", "description", "category"}:
            raise ValueError("propose at least one of name, description or category")
        return self


class ChangeRequestRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    revision_id: uuid.UUID  # the working revision that will carry the change
    impact: Notes


class CreateChangeRequestArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Text
    reason: Notes
    priority: Literal["LOW", "NORMAL", "HIGH", "URGENT"] = "NORMAL"
    revisions: list[ChangeRequestRevision] = Field(default_factory=list, max_length=32)


class RequestReviewArguments(BaseModel):
    """Submit the current working revision for review. Emergency reviews stay manual."""

    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    revision_id: uuid.UUID
    comment: str | None = Field(default=None, max_length=2000)
    reviewer_group_id: uuid.UUID | None = None


class EditCADArguments(BaseModel):
    """Change one dimension, the material, or a drawing title block value through the CAD worker.

    The worker applies it to a working copy; saving the result as a version or revision is a
    second confirmation on the CAD review page.
    """

    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    revision_id: uuid.UUID
    target_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description=(
            "Feature ID from get_cad_parameters (omit for a material change; title-block for a "
            "title block value)"
        ),
    )
    parameter: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description=(
            "Parameter name from get_cad_parameters, e.g. length_mm or Constraints[9], or the "
            "title block attribute tag"
        ),
    )
    value: float | None = Field(default=None, ge=-1_000_000_000, le=1_000_000_000)
    unit: Literal["mm", "deg"] | None = None
    material: str | None = Field(
        default=None, min_length=1, max_length=255, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._+()/-]*$"
    )
    text: str | None = Field(
        default=None,
        max_length=255,
        pattern=r"^[^\x00-\x1f\x7f]*$",
        description="New text for a title block attribute (target_id title-block)",
    )

    @model_validator(mode="after")
    def one_change(self) -> "EditCADArguments":
        named = self.target_id is not None and self.parameter is not None
        if self.text is not None:
            if self.target_id != "title-block" or self.parameter is None:
                raise ValueError("a title block change needs target_id title-block and parameter")
            if self.value is not None or self.material is not None:
                raise ValueError("give one change: a value, a material or a title block text")
            return self
        if named == (self.material is not None) or (named and self.value is None):
            raise ValueError("give either target_id, parameter and value, or material (not both)")
        return self


class MakeDrawingArguments(BaseModel):
    """Add a drawing page to a part through the CAD worker, to review before it is saved."""

    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    revision_id: uuid.UUID


class CreatePartArguments(BaseModel):
    """Build a new part from a form through the CAD worker, to look at before the check-in."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    form: dict[str, Any]
    # Values that the user did not give, such as "corner_radius" or "BaseHole.positions".
    assumed: list[Annotated[str, StringConstraints(max_length=80)]] = Field(
        default_factory=list, max_length=100
    )
    # What they asked for that the form has no place for.
    left_out: list[Annotated[str, StringConstraints(max_length=80)]] = Field(
        default_factory=list, max_length=8
    )

    @field_validator("name")
    @classmethod
    def name_is_readable(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or not value.isprintable():
            raise ValueError("the name must have characters that can be shown")
        return value


class ProposalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any]


class ProposalConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]
    idempotency_key: str = Field(
        min_length=8, max_length=255, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
    )
    # Today where the user is, for a record that shows a date. The server only knows it in UTC.
    local_date: date | None = None


class ToolDescription(BaseModel):
    name: str
    version: str
    description: str
    category: str
    mode: str
    risk: str
    requires_confirmation: bool
    required_roles: list[str]
    input_schema: dict[str, Any]


class ProposalResponse(BaseModel):
    id: uuid.UUID
    tool_name: str
    tool_version: str
    risk: str
    status: str
    arguments: dict[str, Any]
    preview: dict[str, Any]
    target_type: str
    target_id: uuid.UUID
    requested_by: uuid.UUID
    confirmed_by: uuid.UUID | None
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None


class ExecutionResponse(BaseModel):
    id: uuid.UUID
    proposal_id: uuid.UUID
    idempotency_key: str
    status: str
    result: dict[str, Any]
    error: dict[str, Any]
    executed_by: uuid.UUID
    started_at: datetime
    completed_at: datetime | None
