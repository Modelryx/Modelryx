"""Requests for a new part in words. See docs/ai/controlled-actions.md.

"Make a 100 x 60 x 10 mm plate with a 6 mm hole in every corner" is answered with a prepared action
that shows every size. The model fills in the form (``part_forms.py``); the text of the answer and
the list of missing or assumed sizes come from Modelryx.
"""

import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.assistant.follow_up import TurnState
from modelryx.assistant.part_forms import Outcome, fill_in
from modelryx.assistant.service import ToolResult
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.core.roles import AUTHOR
from modelryx.models import AIActionProposal
from modelryx.services.ai_adapters import ChatAdapter

INTENT = "NEW_PART"
MAX_MESSAGES = 12

_NOUN = (
    r"(?:plates?|sheets?|blocks?|cubes?|cuboids?|bars?|strips?|brackets?|angles?|channels?|u-?profiles?|"
    r"l-?profiles?|dis[ck]s?|flanges?|washers?|spacers?|rings?|shims?|cylinders?|rods?|shafts?|pins?|"
    r"bush(?:es|ings?)|gears?|housings?|enclosures?|box(?:es)?|tubes?|pipes?|covers?|lids?|adapters?|"
    r"mounts?|clamps?|parts?)"
)
# Words that make it another request: "make a list of plates", "create a copy of the bracket".
_OTHER = (
    r"(?:list|table|copy|copies|drawing|drawings|report|request|order|change|changes|revision|"
    r"version|review|item|items|assembly|assemblies|bom|export|link|note|view|search|collection|"
    r"project|class|number|numbers|name|summary|comparison|of|for|from|in|on|like|similar)"
)
_POLITE = r"^\s*(?:(?:please|can you|could you|would you|now|hi|hello)[\s,]+)*"
_WORDS = rf"(?:(?!{_OTHER}\b)[^\s?]+\s+){{0,9}}?"
_MAKE = re.compile(
    rf"{_POLITE}(?:make|create|design|build|model|generate|construct|produce|draft)\s+"
    rf"(?:me\s+|us\s+)?(?!(?:the|this|that|these|those|its?|my|our)\b){_WORDS}{_NOUN}"
    rf"(?!\s+(?:list|number|numbers|class|classes|family|drawing|drawings|longer|thicker|wider|"
    rf"thinner|shorter)\b)\b",
    re.I,
)
# "I need a bracket" can also be a search, so this has to be about something new or have sizes.
_NEED = re.compile(
    rf"{_POLITE}(?:i\s+(?:need|want|would like)|i'd like|we need|give me)\s+"
    rf"(?:to (?:make|create|design|build)\s+|you to (?:make|create|design|build)\s+)?"
    rf"(?!(?:the|this|that|these|those)\b)"
    rf"{_WORDS}{_NOUN}\b",
    re.I,
)
_NEW = re.compile(r"\bnew\b|\bto (?:make|create|design|build)\b", re.I)
_DIMENSIONS = re.compile(r"\d\s*(?:x|×|\*|by)\s*\d|\d\s*(?:mm|cm|inch|in\b|\")|\d\s*x\s*\d", re.I)
_QUESTION = re.compile(
    r"\?\s*$|^\s*(?:which|what|where|who|when|why|how|is|are|does|do|did|has|have|show|find|search|"
    r"list|compare|open|export)\b",
    re.I,
)
_SHAPE = re.compile(rf"\b{_NOUN}\b", re.I)
_CORRECTION = re.compile(
    r"^\s*(?:(?:please|ok(?:ay)?|yes|no|but|and|also|then|now|actually|sorry)[\s,]+)*"
    r"(?:make|change|set|use|add|remove|move|with|without|instead|put|give|drop|leave|round|rename|"
    r"call|replace|it|the|a|an|one|two|three|four|\d|m\d|⌀|ø)",
    re.I,
)
EXAMPLE = (
    "Describe it with its sizes, for example “Make a 100 x 60 x 10 mm plate with a 6 mm hole in "
    "every corner”"
)
SHAPES_TEXT = (
    "Modelryx can make plates, blocks, L brackets, U channels and discs, with holes, threads, "
    "pockets and slots"
)


def asks_for_new_part(message: str) -> bool:
    """Whether the message asks to make a part that does not exist yet."""
    if _MAKE.match(message):
        return not re.search(r"\?\s*$", message) or bool(re.match(rf"{_POLITE}make", message, re.I))
    if _NEED.match(message):
        return bool(_NEW.search(message) or _DIMENSIONS.search(message))
    return False


def continues(message: str, state: dict[str, Any]) -> bool:
    """Whether the message answers the question about the last part, or corrects it."""
    if _QUESTION.search(message) or len(message) > 1000:
        return False
    if _CORRECTION.match(message):
        return True
    # "8 mm", "thickness 8" or "an L bracket" can only be the answer to the question.
    return bool(state.get("waiting") and (re.search(r"\d", message) or _SHAPE.search(message)))


def without_numbers(message: str) -> str:
    """To look for item numbers: the 120 in "make it 120 wide" is none, even if an item has it."""
    return re.sub(r"(?<![\w.,-])\d+(?:[.,]\d+)?(?![\w-])", " ", message)


def unavailable_reason(
    db: Session, principal: Principal, settings: Settings, tools_enabled: bool
) -> str | None:
    from modelryx.cad.part_drafts import offering_worker

    if not principal.can(AUTHOR):
        return "Only designers can make a new part"
    if not settings.ai_assistant_actions_enabled or not settings.cad_editing_enabled:
        return "Making new parts is turned off in Ask Modelryx"
    try:
        offering_worker(db, settings)
    except ValueError as error:
        return str(error)
    if not tools_enabled:
        return "Making a part from a description needs an AI provider, which is not set up"
    return None


def answer_new_part(
    db: Session,
    principal: Principal,
    settings: Settings,
    adapter: ChatAdapter,
    message: str,
    turn: TurnState | None,
    request_id: str,
) -> tuple[ToolResult, dict[str, Any]]:
    """The answer, and what the next message about the same part builds on."""
    from modelryx.actions.models import CreatePartArguments
    from modelryx.assistant.tools import EngineeringToolRegistry
    from modelryx.services.ai_capacity import REQUEST_SCOPE

    before = turn.new_part if turn is not None and turn.new_part else {}
    messages = [*before.get("messages", []), message.strip()][-MAX_MESSAGES:]
    deadline = time.monotonic() + settings.ai_tool_timeout_seconds

    def remaining() -> float:
        scope = REQUEST_SCOPE.get()
        if scope is not None and scope.cancelled.is_set():
            return 0
        return min(deadline, scope.deadline if scope else deadline) - time.monotonic()

    # Do not hold a database transaction's locks longer than the model needs.
    outcome = fill_in(adapter, messages, before.get("words"), remaining)
    summary = {
        "outcome": outcome.kind,
        "missing": outcome.missing,
        "problems": outcome.problems,
        "assumed": outcome.assumed,
        "model_turns": outcome.turns,
    }
    state = {
        "messages": messages,
        "words": outcome.words or before.get("words"),
        "waiting": outcome.kind != "ready",
    }
    if outcome.kind != "ready":
        # The earlier proposal stays: it is still a valid part.
        state["proposal_id"] = before.get("proposal_id")
        return ToolResult(explain(outcome), [], [], summary), state
    registry = EngineeringToolRegistry(db, principal, settings)
    registry.enable_proposals(request_id)
    try:
        prepared = registry.propose_new_part(
            CreatePartArguments(
                name=outcome.name,
                form=outcome.form,
                assumed=outcome.assumed,
                left_out=outcome.left_out,
            )
        )
    except HTTPException as error:
        if error.status_code not in {409, 422} or not isinstance(error.detail, str):
            raise
        outcome = Outcome("impossible", problems=[error.detail], turns=outcome.turns)
        return ToolResult(explain(outcome), [], [], summary), {**state, "waiting": True}
    _replace(db, principal, before.get("proposal_id"), request_id)
    state["proposal_id"] = prepared.data["proposal_id"]
    summary["proposal_id"] = prepared.data["proposal_id"]
    return ToolResult(explain(outcome), [], [], summary, proposals=prepared.proposals), state


def _replace(db: Session, principal: Principal, proposal_id: str | None, request_id: str) -> None:
    """Withdraw the version of the part that this one corrects, so that nobody confirms it."""
    if not proposal_id:
        return
    user = user_for_principal(db, principal)
    proposal = db.scalar(
        select(AIActionProposal)
        .where(
            AIActionProposal.id == uuid.UUID(proposal_id),
            AIActionProposal.requested_by == user.id,
            AIActionProposal.status == "PENDING",
        )
        .with_for_update()
    )
    if proposal is None:
        return
    proposal.status = "CANCELLED"
    proposal.decided_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=user.id,
        action="ai_action.cancelled",
        entity_type="ai_action_proposal",
        entity_id=proposal.id,
        request_id=request_id,
        details={"tool": proposal.tool_name, "reason": "corrected"},
    )


def _listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def explain(outcome: Outcome) -> str:
    left_out = (
        f" The form has no place for: {', '.join(outcome.left_out)}. Add that in the CAD system."
        if outcome.left_out
        else ""
    )
    if outcome.kind == "ready":
        assumed = (
            " The values marked “assumed” were not in your description, so check them."
            if outcome.assumed
            else ""
        )
        return (
            f"{outcome.name} is prepared.{assumed}{left_out} Press Confirm below to build it, or "
            "tell me what to change. Nothing becomes an Item yet."
        )
    if outcome.kind == "question":
        if outcome.missing == ["the shape"]:
            return f"What shape is the part? {SHAPES_TEXT}. {EXAMPLE}."
        return f"I still need {_listed(outcome.missing)}. What should I use?{left_out}"
    if outcome.kind == "other":
        return f"I can't make this part. {SHAPES_TEXT}. {EXAMPLE}."
    if outcome.kind == "impossible":
        return (
            "This part can't be made as described:\n"
            + "\n".join(f"- {problem}" for problem in outcome.problems[:8])
            + "\nWhat should I change?"
        )
    return (
        "The AI provider did not give a usable answer. Try again, or describe the part differently."
    )
