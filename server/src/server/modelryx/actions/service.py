from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.actions.handlers import (
    HANDLERS,
    ActionContext,
    Target,
    fingerprint,
    staging_fingerprint,
)
from modelryx.actions.models import ProposalCreate
from modelryx.actions.registry import ToolDefinition, tool_for
from modelryx.models import AIActionExecution, AIActionProposal, StagingSession

PROPOSAL_TTL_MINUTES = 15

__all__ = ["PROPOSAL_TTL_MINUTES", "ActionProposalService", "fingerprint", "staging_fingerprint"]


class ActionProposalService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def authorize(tool: ToolDefinition, permissions: Iterable[str]) -> None:
        if tool.required_permission not in set(permissions):
            raise PermissionError(f"Your roles cannot use {tool.name}")

    @staticmethod
    def _arguments(tool: ToolDefinition, arguments: dict[str, Any]):
        return tool.input_model.model_validate(arguments)

    def propose(self, payload: ProposalCreate, ctx: ActionContext) -> AIActionProposal:
        """Validate, authorize and describe an action. Never changes the target."""
        tool = tool_for(payload.tool_name)
        self.authorize(tool, ctx.principal.permissions)
        args = self._arguments(tool, payload.arguments)
        handler = HANDLERS[tool.name]
        target = handler.load(ctx, args)
        proposal = AIActionProposal(
            id=ctx.proposal_id,
            tool_name=tool.name,
            tool_version=tool.version,
            risk=tool.risk,
            status="PENDING",
            # Only the fields the caller set, so a later re-validation sees the same request.
            arguments_json=args.model_dump(mode="json", exclude_unset=True),
            preview_json=handler.preview(ctx, target, args),
            target_type=target.type,
            target_id=target.id,
            state_fingerprint=handler.fingerprint(ctx, target, args),
            requested_by=ctx.user.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=PROPOSAL_TTL_MINUTES),
        )
        self.db.add(proposal)
        self.db.flush()
        return proposal

    @staticmethod
    def check_open(proposal: AIActionProposal) -> None:
        """Only a pending, unexpired proposal can be confirmed."""
        if proposal.status != "PENDING":
            raise ValueError(f"Proposal is {proposal.status.lower()}")
        expires_at = proposal.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= datetime.now(UTC):
            proposal.status = "EXPIRED"
            proposal.decided_at = datetime.now(UTC)
            raise ValueError("Proposal has expired")

    @classmethod
    def check_pending(cls, proposal: AIActionProposal, current_fingerprint: str) -> None:
        cls.check_open(proposal)
        if proposal.state_fingerprint != current_fingerprint:
            proposal.status = "STALE"
            proposal.decided_at = datetime.now(UTC)
            raise ValueError("Target state changed; create a new proposal")

    @classmethod
    def refresh_state(cls, proposal: AIActionProposal, staging: StagingSession) -> None:
        cls.check_pending(proposal, staging_fingerprint(staging))

    def prepare_confirmation(self, proposal: AIActionProposal, ctx: ActionContext):
        """Re-run every proposal check against the current state before executing.

        Raises PermissionError (403), HTTPException from the target's own rules, or
        ValueError (409: expired, stale, already decided).
        """
        tool = tool_for(proposal.tool_name)
        self.authorize(tool, ctx.principal.permissions)
        if tool.version != proposal.tool_version:
            raise ValueError("The action changed since it was proposed; create a new proposal")
        self.check_open(proposal)
        args = self._arguments(tool, proposal.arguments_json)
        handler = HANDLERS[tool.name]
        try:
            target = handler.load(ctx, args)
        except HTTPException as error:
            if error.status_code in {409, 422}:
                # The target moved on (for example the item was archived): the proposal is stale.
                proposal.status = "STALE"
                proposal.decided_at = datetime.now(UTC)
                raise ValueError(f"Target state changed: {error.detail}") from None
            raise
        if target.id != proposal.target_id:
            raise ValueError("Tool target does not match the proposal")
        self.check_pending(proposal, handler.fingerprint(ctx, target, args))
        return handler, target, args

    def execute(self, handler, target: Target, args, ctx: ActionContext) -> tuple[str, dict, dict]:
        """Run a confirmed action in a savepoint: a failure leaves no partial change."""
        try:
            with self.db.begin_nested():
                result = handler.execute(ctx, target, args)
            return "SUCCEEDED", result, {}
        except HTTPException as error:
            return "FAILED", {}, {"code": "TOOL_EXECUTION_FAILED", "message": str(error.detail)}
        except Exception as error:  # noqa: BLE001 - recorded on the execution row
            return (
                "FAILED",
                {},
                {
                    "code": "TOOL_EXECUTION_FAILED",
                    "message": str(error)[:1000] or "The action failed without an error message",
                },
            )

    def execution_for_key(self, key: str) -> AIActionExecution | None:
        return self.db.scalar(
            select(AIActionExecution).where(AIActionExecution.idempotency_key == key)
        )
