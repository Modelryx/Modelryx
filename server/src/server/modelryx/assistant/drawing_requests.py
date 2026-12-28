"""Requests to make a drawing of a part. See docs/ai/controlled-actions.md.

"Make a drawing of this part" leaves nothing to decide, so Modelryx prepares the proposal itself,
with or without an AI model. The user confirms it like any other.
"""

import re
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.orm import Session

from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import ToolResult
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.core.roles import AUTHOR

_REQUEST = re.compile(
    r"^\s*(?:(?:please|can you|could you|would you|now)[\s,]+)*"
    r"(?:(?:make|create|generate|prepare|produce|draw)\s+(?:me\s+|us\s+)?"
    r"|i\s+(?:need|want|would like)\s+(?:to (?:make|create|have)\s+|you to (?:make|create)\s+)?)"
    r"(?:(?:a|an|the|another|its|new|technical|engineering|2d|cad|automatic|standard|draft|a3|part)"
    r"\s+)*drawing(?:\s+(?:page|sheet|pdf))?\b(?P<rest>.*)$",
    re.I | re.S,
)
# A part number, or another word with a digit in it.
_PLAIN = re.compile(
    r"^(?:\s+(?:again|now))?(?:\s+(?:of|for|from)\s+(?:it|(?:(?:this|the|that|my)\s+)?"
    r"(?:(?:open|current)\s+)?(?:(?:part|item|model|revision)(?![\w.\-])\s*)?"
    r"(?P<number>(?=[\w.\-]*\d)[\w.\-]*\w)?))?"
    # What every drawing has.
    r"(?:\s+with\s+(?:the\s+|all\s+)?(?:(?:hole\s+)?(?:positions|dimensions)|holes))?"
    r"(?:\s+(?:again|now|please))*\s*[.!?]*\s*$",
    re.I,
)
_WISHES = re.compile(
    r"^\s*(?:[,;:]|(?:of|for|from|with|without|in|on|at|as|showing|including|and|that|which|using)\b)",
    re.I,
)
PHRASES = (
    "Open the part and ask “Make a drawing of this part”, or name its item number, for example "
    "“Make a drawing of PART-000123”"
)


@dataclass(frozen=True)
class DrawingRequest:
    # Nothing but the part is named, so there is nothing for a model to work out.
    plain: bool
    number: str | None = None


def parse_drawing_request(message: str) -> DrawingRequest | None:
    """Whether the message asks to make a drawing. A question about one does not."""
    match = _REQUEST.match(message)
    if match is None:
        return None
    rest = match["rest"]
    plain = _PLAIN.match(rest)
    if plain is not None:
        return DrawingRequest(True, plain["number"])
    return DrawingRequest(False) if _WISHES.match(rest) else None


def unavailable_reason(principal: Principal, settings: Settings) -> str | None:
    if not principal.can(AUTHOR):
        return "Only designers can make a drawing"
    if not settings.ai_assistant_actions_enabled or not settings.cad_editing_enabled:
        return "Making drawings is turned off in Ask Modelryx"
    return None


def propose_drawing(
    db: Session,
    principal: Principal,
    settings: Settings,
    context: AssistantContext,
    message: str,
    request: DrawingRequest,
    request_id: str | None,
) -> ToolResult:
    """Prepare the drawing of the part that is meant, or raise the reason why not."""
    from modelryx.actions.models import MakeDrawingArguments
    from modelryx.assistant.follow_up import named_item
    from modelryx.assistant.tools import EngineeringToolRegistry

    pointer = named_item(db, principal, message)
    if pointer is None and request.number:
        # Never draw the open part when another one was named.
        raise HTTPException(422, f"I can't find an item {request.number} that you may read")
    if context.item is not None and (pointer is None or pointer.item_id == context.item.item_id):
        # The revision that is open, which can be another than the current one.
        pointer = context.item
    if pointer is None or not request.plain:
        raise HTTPException(422, PHRASES)
    registry = EngineeringToolRegistry(db, principal, settings)
    registry.enable_proposals(request_id)
    prepared = registry.propose_drawing(
        MakeDrawingArguments(item_id=pointer.item_id, revision_id=pointer.revision_id)
    )
    return ToolResult(
        f"{prepared.data['preview']['title']}: this is prepared. Press Confirm below to start it. "
        "You see the drawing before anything is saved.",
        prepared.references,
        prepared.actions,
        {"proposal_id": prepared.data["proposal_id"]},
        proposals=prepared.proposals,
    )
