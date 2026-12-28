import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.assistant.assembly_impact import lookup_assembly_impact_by_part_number
from modelryx.assistant.drawing_requests import (
    parse_drawing_request,
    propose_drawing,
    unavailable_reason,
)
from modelryx.assistant.feedback import (
    AssistantFeedbackRequest,
    create_assistant_candidate,
    delete_conversation_feedback,
    seal_exchange,
)
from modelryx.assistant.follow_up import (
    STATE_KEY,
    build_turn_state,
    named_item,
    recent_turns,
    resolve_follow_up,
)
from modelryx.assistant.global_answers import (
    assembly_impact_available,
    assembly_impact_result,
    document_search_result,
    exact_part_number,
)
from modelryx.assistant.history import WITHHELD, expire_history, visible_message
from modelryx.assistant.models import (
    AssistantConversationResponse,
    AssistantMessageRequest,
    AssistantMessageResponse,
    AssistantStoredMessage,
)
from modelryx.assistant.part_requests import INTENT as NEW_PART_INTENT
from modelryx.assistant.part_requests import (
    answer_new_part,
    asks_for_new_part,
    continues,
    without_numbers,
)
from modelryx.assistant.part_requests import unavailable_reason as new_part_unavailable_reason
from modelryx.assistant.progress import FILLING_IN_FORM, LOOKING_UP, READING_QUESTION
from modelryx.assistant.service import (
    COMPOUND_WHERE_USED,
    AssistantToolGateway,
    UnsupportedQuestion,
    classify_intent,
)
from modelryx.assistant.suggestions import (
    guidance_result,
    is_action_request,
    is_change_request,
)
from modelryx.assistant.tool_loop import ToolExecution, run_tool_loop
from modelryx.assistant.tools import EngineeringToolRegistry
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.core.roles import AUTHOR
from modelryx.engineering_search.feedback import expire_feedback
from modelryx.engineering_search.models import SearchFeedbackResponse
from modelryx.models import AiConversation, AiMessage, AiToolExecution
from modelryx.services.ai import AiGateway
from modelryx.services.ai_capacity import REQUEST_SCOPE
from modelryx.services.artifact_content import latest_content_snapshot_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/ai/assistant", tags=["ai-assistant"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]
# Problems with an understood question that the assistant explains instead of failing.
GUIDANCE_STATUSES = frozenset({409, 422})
# Item-scoped questions that, with nothing open, are about the one part number they name.
NAMED_PART_INTENTS = frozenset(
    {"ITEM_METADATA", "ITEM_SUMMARY", "REVISION_HISTORY", "BOM_QUERY", "SIMILAR_PART_SEARCH"}
)


def owned_conversation(
    db: Session, conversation_id: uuid.UUID, user_id: uuid.UUID, *, lock=False, settings=None
) -> AiConversation:
    settings = settings or get_settings()
    statement = select(AiConversation).where(
        AiConversation.id == conversation_id,
        AiConversation.created_by == user_id,
        AiConversation.updated_at
        >= datetime.now(UTC) - timedelta(days=settings.ai_assistant_retention_days),
    )
    conversation = db.scalar(statement.with_for_update() if lock else statement)
    if conversation is None or conversation.created_by != user_id:
        raise HTTPException(status_code=404, detail="Assistant conversation not found")
    return conversation


@router.get("/conversations")
def list_assistant_conversations(
    db: Db,
    principal: Actor,
    settings: Config,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> list[dict]:
    expire_history(db, settings)
    db.commit()
    user = user_for_principal(db, principal)
    conversations = db.scalars(
        select(AiConversation)
        .where(
            AiConversation.created_by == user.id,
            AiConversation.updated_at
            >= datetime.now(UTC) - timedelta(days=settings.ai_assistant_retention_days),
        )
        .order_by(AiConversation.updated_at.desc(), AiConversation.id)
        .offset(offset)
        .limit(limit)
    )
    # Titles may quote revoked source content; do not replay raw query-derived titles.
    # The preview is the first question, shown only when that message is still visible
    # under the same rules as replay (its item context must still be readable).
    rows = []
    for value in conversations:
        first = db.scalar(
            select(AiMessage)
            .where(AiMessage.conversation_id == value.id, AiMessage.role == "user")
            .order_by(AiMessage.created_at, AiMessage.id)
            .limit(1)
        )
        preview = (
            first.content[:120]
            if first is not None and visible_message(db, principal, first)
            else None
        )
        rows.append(
            {
                "id": value.id,
                "title": "Modelryx Assistant",
                "preview": preview,
                "created_at": value.created_at,
                "updated_at": value.updated_at,
            }
        )
    return rows


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_assistant_conversation(
    conversation_id: uuid.UUID, db: Db, principal: Actor, settings: Config
) -> Response:
    user = user_for_principal(db, principal)
    conversation = owned_conversation(db, conversation_id, user.id, lock=True, settings=settings)
    delete_conversation_feedback(db, [conversation.id])
    db.delete(conversation)
    db.commit()
    return Response(status_code=204)


@router.post(
    "/messages",
    response_model=AssistantMessageResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_assistant_message(
    payload: AssistantMessageRequest,
    request: Request,
    db: Db,
    principal: Actor,
    settings: Config,
) -> AssistantMessageResponse:
    return answer_assistant_message(payload, request.state.request_id, db, principal, settings)


class AnswerCancelled(Exception):
    """The browser stopped a streamed answer; nothing from the exchange is saved."""


def answer_assistant_message(
    payload: AssistantMessageRequest,
    trace_id: str,
    db: Session,
    principal: Principal,
    settings: Settings,
    progress: "EventStream | None" = None,
) -> AssistantMessageResponse:
    """Answer one question and save the exchange. ``progress`` receives streaming events."""
    # Only streamed answers report progress; plain calls (and test doubles of the tool
    # loop) keep their exact arguments.
    reporting = {"progress": progress} if progress is not None else {}
    expire_history(db, settings)
    user = user_for_principal(db, principal)
    if payload.conversation_id is None:
        conversation = AiConversation(
            created_by=user.id,
            title=payload.message.strip()[:80],
        )
        db.add(conversation)
        db.flush()
    else:
        conversation = owned_conversation(
            db, payload.conversation_id, user.id, lock=True, settings=settings
        )
    conversation.updated_at = datetime.now(UTC)

    context_snapshot = payload.context.model_dump(mode="json", exclude_none=True)
    user_message = AiMessage(
        conversation_id=conversation.id,
        role="user",
        content=payload.message.strip(),
        context_snapshot_json=context_snapshot,
    )
    db.add(user_message)
    db.flush()

    gateway = AiGateway(settings)
    tools_enabled = settings.ai_tool_calling_enabled and gateway.chat_enabled
    # AI-06: a short follow-up ("now only the released ones", "what about rev B?") builds on
    # the latest still-visible turn of this conversation. Re-runs go through the normal
    # routing below with the earlier question and the new revision, part or scope.
    turns = (
        recent_turns(db, principal, conversation.id, settings.ai_assistant_follow_up_turns)
        if payload.conversation_id is not None
        else []
    )
    asked = payload.message
    drawing = parse_drawing_request(payload.message)
    # Only the answer just before: "8 mm" after another question is not about the part.
    continued = (
        turns[0]
        if drawing is None
        and turns
        and turns[0].new_part
        and continues(payload.message, turns[0].new_part)
        and named_item(db, principal, without_numbers(payload.message)) is None
        else None
    )
    new_part = drawing is None and asks_for_new_part(payload.message)
    if new_part:
        continued = None  # Another part.
    new_part = new_part or continued is not None
    follow_up = (
        resolve_follow_up(db, principal, payload.message, payload.context, turns)
        if drawing is None and not new_part
        else None
    )
    preset = None
    new_part_state = None
    if new_part:
        reason = new_part_unavailable_reason(db, principal, settings, tools_enabled)
        if reason is not None:
            preset = (
                "GUIDANCE",
                "suggest_questions",
                guidance_result(asked, payload.context, reason),
            )
        else:
            if progress is not None:
                progress.status(FILLING_IN_FORM)
            result, new_part_state = answer_new_part(
                db,
                principal,
                settings,
                gateway.chat_adapter,
                payload.message,
                continued,
                trace_id,
            )
            preset = (NEW_PART_INTENT, "create_part", result)
    if drawing is not None:
        # "Make a drawing of this part" is no question about the drawings that there are.
        reason = unavailable_reason(principal, settings)
        try:
            if reason is not None:
                raise HTTPException(422, reason)
            preset = (
                "MAKE_DRAWING",
                "propose_drawing",
                propose_drawing(
                    db, principal, settings, payload.context, payload.message, drawing, trace_id
                ),
            )
        except HTTPException as exc:
            if exc.status_code not in GUIDANCE_STATUSES or not isinstance(exc.detail, str):
                raise
            # A model can find a part that is only described, or explain what cannot be drawn.
            if reason is not None or drawing.plain or not tools_enabled:
                preset = (
                    "GUIDANCE",
                    "suggest_questions",
                    guidance_result(asked, payload.context, exc.detail),
                )
    if follow_up is not None:
        if follow_up.unavailable:
            preset = (
                "GUIDANCE",
                "suggest_questions",
                guidance_result(asked, payload.context, follow_up.unavailable),
            )
        elif follow_up.search_request is not None:
            preset = (
                "ENGINEERING_SEARCH",
                "search_parts",
                AssistantToolGateway(db, principal, settings).refined_search(
                    follow_up.search_request
                ),
            )
        else:
            payload = payload.model_copy(
                update={"message": follow_up.message, "context": follow_up.context}
            )
    if preset is not None:
        intent = preset[0]
    else:
        try:
            intent = classify_intent(payload.message, payload.context)
        except UnsupportedQuestion:
            # Never reject a question: let the model try when tools are on, otherwise
            # answer with supported phrasings close to what was asked.
            intent = "TOOL_ASSISTED" if tools_enabled else "GUIDANCE"
    if (
        preset is None
        and tools_enabled
        and settings.ai_assistant_actions_enabled
        and principal.can(AUTHOR)
        and intent != "EXPORT_REQUEST"
        and (drawing is not None or is_action_request(payload.message))
    ):
        # L4: "Set the category of PRB-100 to Brackets", "Open a change request for ...":
        # the model reads the item and prepares a proposal the user confirms.
        intent = "TOOL_ASSISTED"
    if (
        preset is None
        and not tools_enabled
        and intent in NAMED_PART_INTENTS
        and payload.context.item is None
        and payload.context.assembly is None
        and not is_change_request(payload.message)
    ):
        # "What material is KST-1001 made of?" with nothing open: the named part is the
        # subject, so the deterministic handler answers it (and a follow-up can build on it).
        # With tools on, the model resolves the part through search instead.
        named = named_item(db, principal, payload.message)
        if named is not None:
            payload = payload.model_copy(
                update={"context": payload.context.model_copy(update={"item": named})}
            )
    warnings = []
    where_used_checks = []
    require_where_used = intent == "WHERE_USED" and (
        payload.context.item is None or COMPOUND_WHERE_USED.search(payload.message) is not None
    )
    executions = []

    def run_tools():
        registry = EngineeringToolRegistry(db, principal, settings)
        registry.enable_proposals(trace_id)
        context = registry.validate_context(payload.context)
        if payload.context.view is not None:
            view = registry.enable_viewer(payload.context)
            if view is not None:
                context["view"] = view
        return run_tool_loop(
            gateway.chat_adapter,
            registry,
            settings,
            payload.message,
            context,
            require_where_used=require_where_used,
            previous_turns=[turn.for_model() for turn in turns],
            **reporting,
        )

    # Deterministic handlers answer the questions they recognize in context (BOM, viewer,
    # validation, comparisons, feature/material). The model gets searches, summaries,
    # unrecognized questions, and any recognized question that lacks the context the
    # deterministic handler needs (for example a material question with no item open).
    tool_result = None
    no_item = payload.context.item is None and payload.context.assembly is None
    if intent == "ITEM_METADATA" and no_item and not tools_enabled:
        # A material question with nothing open ("Which parts are made of stainless steel?")
        # is a library-wide search. With tools on, the model answers it instead.
        intent = "ENGINEERING_SEARCH"
    impact_run = None
    if intent == "WHERE_USED" and no_item:
        # Assembly impact with no part open (formerly a separate mode of the Ask Modelryx
        # page): an exact part number is checked deterministically; a description needs the
        # model to search first, then check each match.
        impact_scope = AssistantToolGateway._where_used_scope(payload.context, payload.message)
        part_number = exact_part_number(db, payload.message)
        if part_number is not None:
            if progress is not None:
                progress.status("Checking assembly usage")
            impact_run = lookup_assembly_impact_by_part_number(
                EngineeringToolRegistry(db, principal, settings),
                part_number,
                impact_scope,
                settings.ai_tool_timeout_seconds,
            )
        elif tools_enabled and assembly_impact_available(settings, gateway):
            impact_run = run_tool_loop(
                gateway.chat_adapter,
                EngineeringToolRegistry(db, principal, settings),
                settings,
                payload.message,
                {},
                assembly_scope=impact_scope,
                **reporting,
            )
        if impact_run is not None:
            intent = "ASSEMBLY_IMPACT"
            tool_result = assembly_impact_result(impact_run, impact_scope)
            executions = impact_run.executions
            warnings = impact_run.warnings
            where_used_checks = impact_run.where_used_checks
    # What the fixed phrases made of a request that then goes to the model.
    understood = None
    use_tools = (
        impact_run is None
        and preset is None
        and tools_enabled
        and (
            require_where_used or intent in {"TOOL_ASSISTED", "ENGINEERING_SEARCH", "ITEM_SUMMARY"}
        )
    )
    if impact_run is None and not use_tools:
        if progress is not None:
            progress.status(LOOKING_UP)
        started = time.perf_counter()
        indexed = (
            document_search_result(db, principal, settings, payload.message, payload.context)
            if preset is None and intent == "GUIDANCE" and no_item
            else None
        )
        if preset is not None:
            _, tool_name, tool_result = preset
        elif indexed is not None:
            # No supported phrasing matched and nothing is open: answer from indexed
            # revision text (formerly the Ask Modelryx page's question mode).
            intent = "DOCUMENT_SEARCH"
            tool_name = "search_documents"
            tool_result, warnings = indexed
        elif intent == "GUIDANCE":
            tool_name = "suggest_questions"
            tool_result = guidance_result(payload.message, payload.context)
        elif require_where_used:
            intent = "GUIDANCE"
            tool_name = "suggest_questions"
            tool_result = guidance_result(
                payload.message,
                payload.context,
                "Name the exact part number, or open the part's revision, to ask where it is used",
            )
        else:
            try:
                deterministic = AssistantToolGateway(db, principal, settings)
                tool_name, tool_result, _ = deterministic.execute(
                    intent, payload.context, payload.message
                )
                if (
                    tools_enabled
                    and payload.context.view is not None
                    and tool_result.summary.get("unresolved")
                ):
                    # A request for the 3D view that the fixed phrases understand only in part,
                    # or that names parts under other names. The model can try.
                    use_tools = True
                    understood = (intent, tool_name, tool_result)
            except HTTPException as exc:
                # The question was understood but cannot be answered in this context
                # (no item open, not an assembly, nothing selected, unsupported filter).
                # Let the model resolve it with tools, or explain it as an answer instead
                # of failing the request.
                if exc.status_code not in GUIDANCE_STATUSES or not isinstance(exc.detail, str):
                    raise
                if tools_enabled:
                    use_tools = True
                else:
                    intent = "GUIDANCE"
                    tool_name = "suggest_questions"
                    tool_result = guidance_result(payload.message, payload.context, exc.detail)
        if not use_tools:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            executions = [
                ToolExecution(
                    tool_name, context_snapshot, "COMPLETED", duration_ms, tool_result.summary
                )
            ]
            if (
                settings.ai_tool_calling_enabled
                and not gateway.chat_enabled
                and gateway.chat_status == "blocked"
            ):
                warnings.append(
                    "AI tools are blocked by policy; using the deterministic assistant."
                )
    if use_tools:
        tool_result = run_tools()
        intent = "TOOL_ASSISTED"
        executions = tool_result.executions
        warnings = tool_result.warnings
        where_used_checks = tool_result.where_used_checks
        if understood is not None and not any(
            execution.status == "COMPLETED" and not execution.arguments.get("automatic")
            for execution in executions
        ):
            # The model is not available, or found nothing out.
            intent, tool_name, tool_result = understood
            executions = [
                *executions,
                ToolExecution(tool_name, context_snapshot, "COMPLETED", 0.0, tool_result.summary),
            ]
    response = AssistantMessageResponse(
        conversation_id=conversation.id,
        message_id=uuid.uuid4(),
        answer=tool_result.answer,
        intent=intent,
        references=tool_result.references,
        actions=tool_result.actions,
        warnings=warnings,
        suggestions=getattr(tool_result, "suggestions", []),
        assembly_impact=getattr(tool_result, "assembly_impact", None),
        sources=getattr(tool_result, "sources", []),
        proposals=getattr(tool_result, "proposals", []),
        follow_up=follow_up.note if follow_up is not None else None,
        trace_id=trace_id,
    )
    assistant_message = AiMessage(
        id=response.message_id,
        conversation_id=conversation.id,
        role="assistant",
        content=response.answer,
        context_snapshot_json=context_snapshot,
        response_json={
            **response.model_dump(mode="json"),
            **(
                {"where_used_checks": [check.stored() for check in where_used_checks]}
                if where_used_checks
                else {}
            ),
            # AI-11: cited claims checked against their evidence (model answers only).
            **(
                {"citation_check": tool_result.citation_check}
                if getattr(tool_result, "citation_check", None)
                else {}
            ),
            "source_versions": [
                {
                    "item_id": str(ref.item_id),
                    "revision_id": str(ref.revision_id),
                    "snapshot_id": str(snapshot_id) if snapshot_id else None,
                }
                for ref in response.references
                if ref.revision_id is not None
                for snapshot_id in [latest_content_snapshot_id(db, ref.revision_id)]
            ],
            # What a later follow-up can build on: validated requests and evidence IDs,
            # never the answer text. Guidance answers leave the previous turn in place.
            **(
                {
                    STATE_KEY: build_turn_state(
                        intent=intent,
                        question=payload.message,
                        context=payload.context,
                        executions=executions,
                        references=response.references,
                        new_part=new_part_state,
                    )
                }
                if intent != "GUIDANCE"
                else {}
            ),
        },
    )
    db.add(assistant_message)
    db.flush()
    for execution in executions:
        db.add(
            AiToolExecution(
                message_id=assistant_message.id,
                tool_name=execution.name,
                arguments_json=execution.arguments,
                status=execution.status,
                duration_ms=execution.duration_ms,
                result_summary_json=execution.summary,
            )
        )
    db.flush()
    seal_exchange(db, principal, assistant_message, user_message)
    record_audit(
        db,
        actor_id=user.id,
        action="ai.assistant.message",
        entity_type="ai_conversation",
        entity_id=conversation.id,
        request_id=trace_id,
        details={
            "intent": intent,
            "tool": executions[0].name if len(executions) == 1 else None,
            "tools": [execution.name for execution in executions],
        },
    )
    scope = REQUEST_SCOPE.get()
    if progress is not None and scope is not None and scope.cancelled.is_set():
        # Stopped from the browser: keep neither the question nor a partial answer.
        db.rollback()
        raise AnswerCancelled
    db.commit()
    return response


class EventStream:
    """Server-sent events for one streamed answer, fed from the worker thread."""

    # Comment lines keep proxies and browsers from timing out an idle stream.
    KEEP_ALIVE_SECONDS = 15

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.last_status = ""

    def send(self, event: str | None, data: dict | None = None) -> None:
        frame = (
            None
            if event is None
            else f"event: {event}\ndata: {json.dumps(data or {}, separators=(',', ':'))}\n\n"
        )
        self.loop.call_soon_threadsafe(self.queue.put_nowait, frame)

    def status(self, message: str) -> None:
        if message != self.last_status:
            self.last_status = message
            self.send("status", {"message": message})

    def text(self, delta: str) -> None:
        self.send("delta", {"text": delta})

    def reset(self) -> None:
        self.send("reset")

    async def frames(self) -> AsyncIterator[str]:
        while True:
            try:
                frame = await asyncio.wait_for(self.queue.get(), self.KEEP_ALIVE_SECONDS)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if frame is None:
                return
            yield frame


@router.post("/messages/stream")
def stream_assistant_message(
    payload: AssistantMessageRequest,
    request: Request,
    db: Db,
    principal: Actor,
    settings: Config,
) -> StreamingResponse:
    """S8: the same answer as POST /messages, sent as server-sent events while it is built.

    Events: ``status`` (what the assistant is doing), ``delta`` (draft answer text, model
    answers only, after tool evidence exists), ``reset`` (drop the draft), then exactly one of
    ``answer`` (the saved, validated AssistantMessageResponse, which replaces the draft) or
    ``error`` ({status, detail}). Closing the connection cancels the answer and saves nothing.
    """
    trace_id = request.state.request_id

    async def events() -> AsyncIterator[str]:
        stream = EventStream(asyncio.get_running_loop())

        def work() -> None:
            try:
                response = answer_assistant_message(
                    payload, trace_id, db, principal, settings, progress=stream
                )
                stream.send("answer", response.model_dump(mode="json"))
            except AnswerCancelled:
                pass
            except HTTPException as exc:
                db.rollback()
                detail = exc.detail if isinstance(exc.detail, str) else "Unable to answer"
                stream.send("error", {"status": exc.status_code, "detail": detail})
            except Exception:
                db.rollback()
                logger.exception("Streamed assistant answer failed (trace %s)", trace_id)
                stream.send(
                    "error",
                    {"status": 500, "detail": "Unable to answer. Retry the question."},
                )
            finally:
                stream.send(None)

        stream.status(READING_QUESTION)
        # The worker thread copies this request's context, so the disconnect flag and
        # deadline set by AIRequestContextMiddleware reach provider and tool calls.
        worker = asyncio.ensure_future(asyncio.to_thread(work))
        try:
            async for frame in stream.frames():
                yield frame
        finally:
            scope = REQUEST_SCOPE.get()
            if scope is not None and not worker.done():
                scope.cancelled.set()
            # The database session belongs to this request; let the worker finish with it.
            await asyncio.shield(worker)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post(
    "/messages/{message_id}/feedback", response_model=SearchFeedbackResponse, status_code=201
)
def assistant_feedback(
    message_id: uuid.UUID,
    payload: AssistantFeedbackRequest,
    db: Db,
    principal: Actor,
    settings: Config,
):
    expire_history(db, settings)
    expire_feedback(db, settings)
    user = user_for_principal(db, principal)
    conversation = db.scalar(
        select(AiConversation)
        .join(AiMessage, AiMessage.conversation_id == AiConversation.id)
        .where(
            AiMessage.id == message_id,
            AiMessage.role == "assistant",
            AiConversation.created_by == user.id,
        )
        .with_for_update(of=AiConversation)
    )
    if conversation is None:
        raise HTTPException(404, "Assistant message not found")
    message = db.get(AiMessage, message_id)
    feedback = create_assistant_candidate(
        db, principal, user, conversation, message, payload, settings
    )
    db.commit()
    return SearchFeedbackResponse(
        id=feedback.id,
        session_id=feedback.session_id,
        category=feedback.category,
        created_at=feedback.created_at,
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=AssistantConversationResponse,
)
def read_assistant_conversation(
    conversation_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> AssistantConversationResponse:
    expire_history(db, settings)
    db.commit()
    user = user_for_principal(db, principal)
    conversation = owned_conversation(db, conversation_id, user.id, settings=settings)
    messages = db.scalars(
        select(AiMessage)
        .where(AiMessage.conversation_id == conversation.id)
        .order_by(AiMessage.created_at, AiMessage.id)
        .offset(offset)
        .limit(limit)
    )
    return AssistantConversationResponse(
        id=conversation.id,
        title="Modelryx Assistant",
        messages=[
            AssistantStoredMessage(
                id=message.id,
                role=message.role,
                content=message.content if visible else WITHHELD,
                context=message.context_snapshot_json if visible else {},
                response=message.response_json if visible else {},
                created_at=message.created_at,
            )
            for message in messages
            for visible in [visible_message(db, principal, message)]
        ],
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )
