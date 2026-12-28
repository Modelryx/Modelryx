"""Follow-up questions in one assistant conversation (AI-06, plan S7).

Each assistant answer stores a small *turn state*: the intent it answered, the question it
answered (the user's own words, or the earlier question a follow-up re-ran), the validated search
request, the subject item revision and the evidence references. Never the answer text.

A short follow-up such as "now only the released ones", "what about rev B?", "where is it used?"
or "what about OSP-1001?" is resolved against the latest state of the same conversation:

* a search is refined with the same deterministic merge as the search page's refinements;
* a revision, part or where-used scope switch re-runs the earlier question with the new
  revision, part or scope, through the normal assistant routing;
* "it" / "this one" carries the earlier subject over when nothing is open.

Earlier states are used only while the stored message is still visible to the caller (the same
re-authorization as history replay), and every re-run reads the data again under the caller's
permissions. A changed workspace (another item open) drops the inherited subject.

With tool calling on, the model also receives the last few states as ``previous_turns`` so it can
resolve other references itself; it must still read facts again through tools.
"""

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.items import readable_item_revision
from modelryx.assistant.export_requests import parse_export_request
from modelryx.assistant.history import visible_message
from modelryx.assistant.models import AssistantContext, AssistantReference, ItemContext
from modelryx.core.auth import Principal
from modelryx.engineering_search.interpreter import refine_displayed_search
from modelryx.engineering_search.models import AISearchRequest, SearchRequest
from modelryx.models import AiMessage, Item, Revision

STATE_KEY = "follow_up_state"
MAX_FOLLOW_UP_WORDS = 12
MAX_STATE_EVIDENCE = 20

_LEAD = re.compile(
    r"^\s*(?:ok(?:ay)?|so|and|also|then|now|but|what about|how about|same (?:for|with)|instead)\b",
    re.I,
)
_RESTRICT = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|so|and|also|then|now|but)\b[\s,]*)*"
    r"(?:only|just|exclude|without|with|show only|keep only|filter to)\b",
    re.I,
)
_REFERENCE = re.compile(
    r"\b(?:those|these|them|they|the ones|that one|this one|it|its|that part|the same)\b", re.I
)
_CONNECTIVES = re.compile(r"^\s*(?:(?:ok(?:ay)?|so|and|also|then|now|but)\b[\s,]*)+", re.I)
_SINGULAR = re.compile(r"\b(?:it|its|that one|this one|that part)\b", re.I)
_SWITCH = re.compile(r"^\s*(?:and|also|then|now|what about|how about|same (?:for|with))\b", re.I)
_REVISION = re.compile(
    r"\brev(?:ision)?\.?\s*([A-Z0-9][A-Z0-9.\-]{0,9})\b(?!\s*(?:history|list|timeline))", re.I
)
_RELEASED = re.compile(r"\b(?:released|production)\b", re.I)
_CURRENT = re.compile(r"\b(?:current|working|latest|unreleased)\b", re.I)
# Conversational filler that a refinement may carry and the search parser would otherwise
# treat as unapplied text terms. Words that change meaning (not, exclude, without) stay.
_FILLER = re.compile(
    r"\b(?:ok(?:ay)?|so|and|also|then|now|but|please|just|only|show|me|which|of|"
    r"what about|how about|the|those|these|them|they|ones|one|are|instead|keep)\b|[?,.!]",
    re.I,
)
_WHERE_USED_INTENTS = {"WHERE_USED", "SELECTED_WHERE_USED", "ASSEMBLY_IMPACT"}
_SEARCH_TOOLS = {"search_parts", "search_items"}
_REGISTRY_TOOLS = {
    "search_items",
    "get_item_revision",
    "get_where_used",
    "get_bom",
    "get_revision_history",
    "get_item_properties",
    "get_processing_status",
    "find_similar_parts",
    "search_documents",
    "analyze_change_impact",
    "find_similar_shapes",
    "get_drawing_annotations",
    "find_standard_parts",
    "get_revision_insights",
    "set_3d_view",
}


@dataclass
class TurnState:
    """One earlier answer, restored from storage and re-authorized."""

    intent: str
    question: str
    context: dict[str, Any]
    search_request: dict[str, Any] | None = None
    subject: dict[str, str] | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    # The part that is being described (part_requests.py): the messages about it and its form.
    new_part: dict[str, Any] | None = None

    def for_model(self) -> dict[str, Any]:
        """Validated requests and evidence identifiers only; no question or answer text."""
        return {
            "intent": self.intent,
            **({"subject": self.subject} if self.subject else {}),
            **({"search_request": self.search_request} if self.search_request else {}),
            "tools": self.tools,
            "evidence": self.evidence,
        }


@dataclass
class FollowUp:
    """How the new message was resolved against the latest turn."""

    kind: str  # search | revision | part | scope | subject
    message: str
    context: AssistantContext
    note: str
    state: TurnState
    search_request: SearchRequest | None = None
    unavailable: str | None = None  # explanation when the follow-up cannot be applied


def looks_like_follow_up(message: str) -> bool:
    words = message.split()
    if not words or len(words) > MAX_FOLLOW_UP_WORDS:
        return False
    return bool(
        _LEAD.search(message) or _RESTRICT.search(message) or _REFERENCE.search(message)
    )


# --------------------------------------------------------------------------- storing


def build_turn_state(
    *,
    intent: str,
    question: str,
    context: AssistantContext,
    executions: list,
    references: list[AssistantReference],
    new_part: dict[str, Any] | None = None,
) -> dict[str, Any]:
    search_request = None
    for execution in reversed(executions):
        if execution.status != "COMPLETED" or execution.name not in _SEARCH_TOOLS:
            continue
        raw = (
            (execution.summary or {}).get("interpretation")
            if execution.name == "search_parts"
            else (execution.arguments or {}).get("request")
        )
        if isinstance(raw, dict):
            try:
                search_request = SearchRequest.model_validate(raw).model_dump(
                    mode="json", exclude_defaults=True
                )
            except ValidationError:
                search_request = None
            break
    # Deterministic handlers record the browser context as their arguments; only registry
    # tool arguments (validated against each tool's schema) are replayed to the model.
    # A fixed phrase about the 3D view notes what the model would have asked instead.
    tools = [
        {
            "name": "set_3d_view" if (view := (execution.summary or {}).get("request"))
            else execution.name,
            "arguments": view or execution.arguments,
        }
        for execution in executions
        if execution.status == "COMPLETED"
        and ((execution.summary or {}).get("request") or execution.name in _REGISTRY_TOOLS)
    ][:8]
    evidence = [
        {
            "item_id": str(ref.item_id),
            **({"revision_id": str(ref.revision_id)} if ref.revision_id else {}),
            "item_number": ref.item_number,
            **({"revision_code": ref.revision_code} if ref.revision_code else {}),
        }
        for ref in references
    ][:MAX_STATE_EVIDENCE]
    return {
        "intent": intent,
        "question": question[:2000],
        "context": context.model_dump(mode="json", exclude_none=True),
        **({"search_request": search_request} if search_request else {}),
        **(
            {"subject": subject}
            if (subject := _subject(executions, context, references))
            else {}
        ),
        "tools": tools,
        "evidence": evidence,
        **({"new_part": new_part} if new_part else {}),
    }


def _subject(executions, context: AssistantContext, references) -> dict[str, str] | None:
    pairs = {
        (str(args["item_id"]), str(args["revision_id"]))
        for execution in executions
        if execution.status == "COMPLETED" and execution.name not in _SEARCH_TOOLS
        for args in [execution.arguments or {}]
        if isinstance(args, dict) and args.get("item_id") and args.get("revision_id")
    }
    if len(pairs) == 1:
        item_id, revision_id = pairs.pop()
        return {"item_id": item_id, "revision_id": revision_id}
    if context.item is not None:
        revision_id = context.item.revision_id or next(
            (ref.revision_id for ref in references if ref.item_id == context.item.item_id), None
        )
        if revision_id:
            return {"item_id": str(context.item.item_id), "revision_id": str(revision_id)}
    items = {(ref.item_id, ref.revision_id) for ref in references if ref.revision_id}
    if len({item_id for item_id, _ in items}) == 1 and len(items) == 1:
        item_id, revision_id = items.pop()
        return {"item_id": str(item_id), "revision_id": str(revision_id)}
    return None


# --------------------------------------------------------------------------- restoring


def recent_turns(
    db: Session, principal: Principal, conversation_id: uuid.UUID, limit: int
) -> list[TurnState]:
    """The last ``limit`` answers that carry a state and are still visible, newest first."""
    if limit <= 0:
        return []
    messages = db.scalars(
        select(AiMessage)
        .where(AiMessage.conversation_id == conversation_id, AiMessage.role == "assistant")
        .order_by(AiMessage.created_at.desc(), AiMessage.id.desc())
        .limit(limit)
    )
    turns = []
    for message in messages:
        raw = (message.response_json or {}).get(STATE_KEY)
        if not isinstance(raw, dict):
            continue
        if not visible_message(db, principal, message):
            # Source access changed: the turn can no longer be built on.
            continue
        try:
            turns.append(
                TurnState(
                    intent=str(raw["intent"]),
                    question=str(raw["question"]),
                    context=dict(raw.get("context") or {}),
                    search_request=raw.get("search_request"),
                    subject=raw.get("subject"),
                    tools=list(raw.get("tools") or []),
                    evidence=list(raw.get("evidence") or []),
                    new_part=raw.get("new_part"),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return turns


def _readable_subject(db, principal, subject) -> tuple[Item, Revision] | None:
    try:
        item_id = uuid.UUID(subject["item_id"])
        item = db.get(Item, item_id)
        if item is None or item.status != "ACTIVE":
            return None
        revision = readable_item_revision(
            db, item_id, uuid.UUID(subject["revision_id"]), principal
        )
    except (HTTPException, KeyError, ValueError, TypeError):
        return None
    return item, revision


def visible_revisions(db, principal, item: Item) -> list[Revision]:
    visible = []
    for revision in db.scalars(
        select(Revision)
        .where(Revision.part_id == item.id)
        .order_by(Revision.created_at, Revision.revision_code)
    ):
        try:
            visible.append(readable_item_revision(db, item.id, revision.id, principal))
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
    return visible


def _context_with(state: TurnState, current: AssistantContext, **changes) -> AssistantContext:
    base = AssistantContext.model_validate(state.context)
    updates = {"workspace": current.workspace, "view": current.view, **changes}
    return base.model_copy(update=updates)


def _item_pointer(item_id, revision_id) -> ItemContext:
    return ItemContext(item_id=item_id, revision_id=revision_id)


def named_item(db: Session, principal: Principal, message: str) -> ItemContext | None:
    """The readable current revision of the one part number named in ``message``."""
    from modelryx.assistant.global_answers import exact_part_number

    number = exact_part_number(db, message)
    if number is None:
        return None
    item = db.scalar(select(Item).where(Item.part_number == number, Item.status == "ACTIVE"))
    if item is None or item.current_revision_id is None:
        return None
    try:
        readable_item_revision(db, item.id, item.current_revision_id, principal)
    except HTTPException:
        return None
    return ItemContext(item_id=item.id, revision_id=item.current_revision_id)


def resolve_follow_up(
    db: Session,
    principal: Principal,
    message: str,
    context: AssistantContext,
    turns: list[TurnState],
) -> FollowUp | None:
    """Resolve ``message`` against the latest turn, or return None for a new question."""
    from modelryx.assistant.suggestions import is_change_request
    from modelryx.assistant.view_requests import parse_view_request

    view = parse_view_request(message) if context.item is not None else None
    if view is not None and view.certain:
        # "Now look from the top" is about the 3D view, not about the previous answer.
        return None
    exporting = parse_export_request(message) is not None
    if exporting and context.item is not None:
        return None
    if (
        not turns
        or not looks_like_follow_up(message)
        or is_change_request(_CONNECTIVES.sub("", message))
    ):
        # "Now release them" stays a change request: the assistant is read-only.
        return None
    state = turns[0]
    subject = _readable_subject(db, principal, state.subject) if state.subject else None
    if context.item is not None and subject is not None and context.item.item_id != subject[0].id:
        # Another item is open now: identifiers inherited from the earlier subject no longer
        # fit the workspace, so the question is about what is open.
        subject = None
    state_context_item = (state.context.get("item") or {}).get("item_id")
    if (
        context.item is not None
        and state_context_item
        and str(context.item.item_id) != state_context_item
    ):
        return None

    # 1. Another revision of the same subject: "what about rev B?"
    revision_match = _REVISION.search(message)
    if revision_match and subject is not None and not exporting:
        item, _ = subject
        code = revision_match.group(1).rstrip(".?").casefold()
        revisions = visible_revisions(db, principal, item)
        target = next((row for row in revisions if row.revision_code.casefold() == code), None)
        if target is None:
            codes = ", ".join(row.revision_code for row in revisions) or "none"
            return FollowUp(
                "revision",
                state.question,
                context,
                f"Follow-up on {item.part_number}",
                state,
                unavailable=(
                    f"{item.part_number} has no revision {revision_match.group(1)} that you "
                    f"can read. Readable revisions: {codes}."
                ),
            )
        return FollowUp(
            "revision",
            state.question,
            _context_with(state, context, item=_item_pointer(item.id, target.id)),
            f"Follow-up: your previous question for {item.part_number}, revision "
            f"{target.revision_code}.",
            state,
        )

    # 2. Another part: "what about OSP-1001?"
    if _SWITCH.search(message) and subject is not None and not exporting:
        pointer = named_item(db, principal, message)
        old_item, _ = subject
        if pointer is not None and pointer.item_id != old_item.id:
            new_item = db.get(Item, pointer.item_id)
            # The earlier question is asked again about the new part: its part number replaces
            # the old one in the question, and the new part becomes the open item.
            question = re.sub(
                re.escape(old_item.part_number), new_item.part_number, state.question, flags=re.I
            )
            return FollowUp(
                "part",
                question,
                _context_with(
                    state,
                    context,
                    item=pointer,
                    assembly=None,
                    selection=None,
                    validation=None,
                ),
                f"Follow-up: your previous question for {new_item.part_number}.",
                state,
            )

    # 3. Where-used scope: "only the released ones" after a where-used answer.
    where_used = state.intent in _WHERE_USED_INTENTS or any(
        tool.get("name") == "get_where_used" for tool in state.tools
    )
    if where_used and not exporting and (_RELEASED.search(message) or _CURRENT.search(message)):
        scope = "released" if _RELEASED.search(message) else "current"
        return FollowUp(
            "scope",
            state.question,
            _context_with(state, context, where_used_scope=scope),
            f"Follow-up: your previous where-used question, {scope} assemblies.",
            state,
        )

    # 4. Refine the previous search: "now only the released ones", "only the steel ones".
    if state.search_request and not exporting:
        try:
            previous = SearchRequest.model_validate(state.search_request)
            cleaned = re.sub(r"\s+", " ", _FILLER.sub(" ", message)).strip()
            if len(cleaned) >= 2:
                request, _, _, _ = refine_displayed_search(
                    AISearchRequest(query=cleaned, limit=previous.limit), previous
                )
                return FollowUp(
                    "search",
                    state.question,
                    context,
                    f"Follow-up: refined your previous search with “{cleaned}”.",
                    state,
                    search_request=request,
                )
        except (HTTPException, ValidationError, ValueError):
            pass

    # 5. "Where is it used?" or "Export its parts list" with nothing open: carry the earlier
    # subject over.
    if subject is not None and context.item is None and _SINGULAR.search(message):
        item, revision = subject
        return FollowUp(
            "subject",
            message,
            context.model_copy(update={"item": _item_pointer(item.id, revision.id)}),
            f"Follow-up about {item.part_number}, revision {revision.revision_code}.",
            state,
        )
    return None
