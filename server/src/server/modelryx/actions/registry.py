from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from modelryx.actions.models import (
    CreateChangeRequestArguments,
    CreatePartArguments,
    EditCADArguments,
    MakeDrawingArguments,
    RequestReviewArguments,
    RequestValidationArguments,
    ToolDescription,
    UpdateItemPropertiesArguments,
)
from modelryx.core.roles import AUTHOR, ROLES_WITH


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    version: str
    description: str
    category: str
    mode: Literal["READ", "PROPOSE", "EXECUTE"]
    risk: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    requires_confirmation: bool
    required_permission: str
    input_model: type[BaseModel]

    def public(self) -> ToolDescription:
        return ToolDescription(
            name=self.name,
            version=self.version,
            description=self.description,
            category=self.category,
            mode=self.mode,
            risk=self.risk,
            requires_confirmation=self.requires_confirmation,
            required_roles=list(ROLES_WITH[self.required_permission]),
            input_schema=self.input_model.model_json_schema(),
        )


TOOL_REGISTRY: dict[str, ToolDefinition] = {
    "request_validation": ToolDefinition(
        name="request_validation",
        version="1.0",
        description="Create a new deterministic validation run for an editable staging session.",
        category="validation",
        mode="PROPOSE",
        risk="LOW",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=RequestValidationArguments,
    ),
    "update_item_properties": ToolDefinition(
        name="update_item_properties",
        version="1.0",
        description=(
            "Fix an item's name, description or category. Shows the before and after values; "
            "nothing changes until the user confirms."
        ),
        category="metadata",
        mode="PROPOSE",
        risk="MEDIUM",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=UpdateItemPropertiesArguments,
    ),
    "create_change_request": ToolDefinition(
        name="create_change_request",
        version="1.0",
        description=(
            "Open a draft engineering change (ECO) with a title, reason, priority and the "
            "working revisions it affects. It is not submitted for review."
        ),
        category="change",
        mode="PROPOSE",
        risk="MEDIUM",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=CreateChangeRequestArguments,
    ),
    "request_review": ToolDefinition(
        name="request_review",
        version="1.0",
        description=(
            "Submit the current working revision for review, with an optional comment and "
            "reviewer group. Uses the same rules as the revision page; emergency reviews stay "
            "manual."
        ),
        category="review",
        mode="PROPOSE",
        risk="MEDIUM",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=RequestReviewArguments,
    ),
    "edit_cad_parameter": ToolDefinition(
        name="edit_cad_parameter",
        version="1.0",
        description=(
            "Change one dimension or the material of a native CAD part. After confirmation the "
            "CAD worker applies it to a working copy and checks the rebuild; the user then "
            "reviews the result and saves it as a new version or revision."
        ),
        category="cad",
        mode="PROPOSE",
        risk="MEDIUM",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=EditCADArguments,
    ),
    "make_drawing": ToolDefinition(
        name="make_drawing",
        version="1.0",
        description=(
            "Add a drawing page with views, overall size and holes to a native CAD part. After "
            "confirmation the CAD worker makes it in a working copy; the user then reviews the "
            "PDF and saves the result as a new version or revision."
        ),
        category="cad",
        mode="PROPOSE",
        risk="MEDIUM",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=MakeDrawingArguments,
    ),
    "create_part": ToolDefinition(
        name="create_part",
        version="1.0",
        description=(
            "Build a new part from a form with its shape, sizes, holes, pockets and slots. After "
            "confirmation the CAD worker builds it. It becomes an Item only when the user checks "
            "it in."
        ),
        category="cad",
        mode="PROPOSE",
        risk="LOW",
        requires_confirmation=True,
        required_permission=AUTHOR,
        input_model=CreatePartArguments,
    ),
}


def tool_for(name: str) -> ToolDefinition:
    try:
        return TOOL_REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"Unknown or disabled tool: {name}") from exc
