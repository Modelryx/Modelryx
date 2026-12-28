"""Typed controlled actions (L4, assistant phase 3.7).

Each action is a handler with four steps. ``load`` reads and authorizes the target with the
same rules as the regular API, ``fingerprint`` hashes the target state the proposal was made
against, ``preview`` describes the exact change for the person who must confirm it, and
``execute`` makes the change. Proposing never writes to the target; only a confirmed,
unexpired proposal whose fingerprint still matches runs ``execute`` (actions/service.py).

Every audit row an action writes carries ``ai_action_proposal_id`` so the
"zero unconfirmed writes" check (actions/audit_check.py) can tie it to a confirmation.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol

from fastapi import HTTPException
from sqlalchemy.orm import Session

from modelryx.actions.models import (
    CreateChangeRequestArguments,
    CreatePartArguments,
    EditCADArguments,
    MakeDrawingArguments,
    RequestReviewArguments,
    RequestValidationArguments,
    UpdateItemPropertiesArguments,
)
from modelryx.core.audit import record_audit
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.models import EngineeringChange, Item, StagingSession, User, UserGroup


@dataclass
class ActionContext:
    db: Session
    principal: Principal
    user: User
    settings: Settings
    request_id: str | None
    # Known before the proposal row exists, so an action that creates a record can give
    # that record a stable id (a retried confirmation can never create two).
    proposal_id: uuid.UUID
    # The day where the user is, known when they confirm.
    local_date: date | None = None


@dataclass(frozen=True)
class Target:
    type: str
    id: uuid.UUID
    value: Any


class ActionHandler(Protocol):
    def load(self, ctx: ActionContext, args: Any) -> Target: ...

    def fingerprint(self, ctx: ActionContext, target: Target, args: Any) -> str: ...

    def preview(self, ctx: ActionContext, target: Target, args: Any) -> dict[str, Any]: ...

    def execute(self, ctx: ActionContext, target: Target, args: Any) -> dict[str, Any]: ...


def fingerprint(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def staging_fingerprint(staging: StagingSession) -> str:
    return fingerprint(
        {
            "id": staging.id,
            "status": staging.status,
            "package_sha256": staging.package_sha256,
            "metadata": staging.metadata_json,
            "updated_at": staging.updated_at,
        }
    )


def _audit(ctx: ActionContext, action: str, entity_type: str, entity_id, details: dict) -> None:
    record_audit(
        ctx.db,
        actor_id=ctx.user.id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=ctx.request_id,
        details={**details, "ai_action_proposal_id": str(ctx.proposal_id)},
    )


class RequestValidation:
    def load(self, ctx: ActionContext, args: RequestValidationArguments) -> Target:
        from modelryx.api.staging import _owned_staging

        staging = _owned_staging(ctx.db, args.staging_id, ctx.principal)
        if staging.status in {"CANCELLED", "PROMOTED"}:
            raise HTTPException(422, "Staging session is no longer validatable")
        return Target("staging_session", staging.id, staging)

    def fingerprint(self, ctx, target, args) -> str:
        return staging_fingerprint(target.value)

    def preview(self, ctx, target, args) -> dict[str, Any]:
        return {
            "title": "Run staging validation",
            "summary": "Create a new immutable deterministic validation run.",
            "target": str(target.id),
            "persistent_change": "A validation run and normalized findings will be added.",
            "confirmation_reason": "This operation creates persistent audit records.",
        }

    def execute(self, ctx, target, args) -> dict[str, Any]:
        from modelryx.validation.service import ValidationService

        run = ValidationService(ctx.db, ctx.settings).run(target.value, ctx.user.id)
        return {"validation_id": str(run.id), "status": run.status, "summary": run.summary_json}


ITEM_FIELDS = ("name", "description", "category")


def _item_state(item: Item) -> dict[str, Any]:
    return {field: getattr(item, field) for field in (*ITEM_FIELDS, "status")}


class UpdateItemProperties:
    def load(self, ctx: ActionContext, args: UpdateItemPropertiesArguments) -> Target:
        from modelryx.api.items import get_item_or_404

        item = get_item_or_404(ctx.db, args.item_id, ctx.principal)
        if item.status != "ACTIVE":
            raise HTTPException(409, "Archived items cannot be changed")
        if not self._changes(item, args):
            raise HTTPException(422, "The proposed values match the item already")
        return Target("item", item.id, item)

    @staticmethod
    def _changes(item: Item, args: UpdateItemPropertiesArguments) -> dict[str, dict]:
        proposed = args.model_dump(include=set(ITEM_FIELDS), exclude_unset=True)
        return {
            field: {"before": getattr(item, field), "after": value}
            for field, value in proposed.items()
            if getattr(item, field) != value
        }

    def fingerprint(self, ctx, target, args) -> str:
        item = target.value
        return fingerprint({"id": item.id, **_item_state(item), "updated_at": item.updated_at})

    def preview(self, ctx, target, args) -> dict[str, Any]:
        item = target.value
        changes = self._changes(item, args)
        return {
            "title": f"Update {item.part_number} properties",
            "summary": "Change " + ", ".join(sorted(changes)) + f" of {item.part_number}.",
            "target": item.part_number,
            "changes": changes,
            "persistent_change": "The item record changes; the edit is audited.",
            "confirmation_reason": "Item properties are shared engineering records.",
        }

    def execute(self, ctx, target, args) -> dict[str, Any]:
        item = target.value
        changes = self._changes(item, args)
        for field, change in changes.items():
            setattr(item, field, change["after"])
        _audit(
            ctx,
            "item.updated",
            "item",
            item.id,
            {"fields": sorted(changes), "changes": changes},
        )
        ctx.db.flush()
        return {"item_id": str(item.id), "item_number": item.part_number, "fields": sorted(changes)}


class CreateChangeRequest:
    """Open a draft engineering change (ECO); submitting it stays a separate, manual step."""

    def load(self, ctx: ActionContext, args: CreateChangeRequestArguments) -> Target:
        from modelryx.api.engineering_changes import require_change_participant
        from modelryx.api.items import readable_item_revision

        require_change_participant(ctx.principal)
        if len({entry.item_id for entry in args.revisions}) != len(args.revisions):
            raise HTTPException(422, "Choose one resulting revision per item")
        revisions = []
        for entry in args.revisions:
            revision = readable_item_revision(
                ctx.db, entry.item_id, entry.revision_id, ctx.principal
            )
            if revision.lifecycle_state != "WORKING":
                raise HTTPException(409, "Choose a working resulting revision")
            revisions.append(revision)
        # The draft does not exist yet: the proposal id becomes its id.
        return Target("engineering_change", ctx.proposal_id, revisions)

    def fingerprint(self, ctx, target, args) -> str:
        return fingerprint(
            [
                {"id": revision.id, "lifecycle": revision.lifecycle_state, "state": revision.state}
                for revision in target.value
            ]
        )

    def preview(self, ctx, target, args) -> dict[str, Any]:
        affected = []
        for entry, revision in zip(args.revisions, target.value, strict=True):
            item = ctx.db.get(Item, entry.item_id)
            affected.append(
                {
                    "item_number": item.part_number if item else str(entry.item_id),
                    "revision": revision.revision_code,
                    "impact": entry.impact,
                }
            )
        return {
            "title": "Open a draft engineering change",
            "summary": f"{args.priority.title()} priority change: {args.title}",
            "target": args.title,
            "reason": args.reason,
            "affected": affected,
            "persistent_change": "A draft change is created; it is not submitted for review.",
            "confirmation_reason": "Engineering changes are shared, audited records.",
        }

    def execute(self, ctx, target, args) -> dict[str, Any]:
        from modelryx.api.engineering_changes import ChangeDraft, RevisionTarget, _write_draft

        change = EngineeringChange(
            id=target.id,
            number=f"ECO-{target.id.hex[:16].upper()}",
            title=args.title,
            reason=args.reason,
            priority=args.priority,
            owner_id=ctx.user.id,
            created_by=ctx.user.id,
            tasks_json=[],
        )
        ctx.db.add(change)
        ctx.db.flush()
        draft = ChangeDraft(
            title=args.title,
            reason=args.reason,
            priority=args.priority,
            revisions=[
                RevisionTarget(
                    item_id=entry.item_id,
                    after_revision_id=entry.revision_id,
                    impact=entry.impact,
                )
                for entry in args.revisions
            ],
        )
        _write_draft(ctx.db, change, draft, ctx.principal, ctx.user)
        change.updated_at = datetime.now(UTC)
        _audit(
            ctx,
            "engineering_change.created",
            "engineering_change",
            change.id,
            {"number": change.number, "status": change.status},
        )
        ctx.db.flush()
        return {"change_id": str(change.id), "number": change.number, "status": change.status}


class RequestReview:
    """Submit the current working revision for review, as the revision page does.

    The rules (revision creator, working and processed revision, current revision, committed
    content snapshot, no identical pending review) live in api/revision_approvals.py and are
    checked again at confirmation; a newer snapshot or another pending review makes the
    proposal stale.
    """

    @staticmethod
    def _payload(args: RequestReviewArguments):
        from modelryx.api.revision_approvals import ApprovalRequestCreate

        return ApprovalRequestCreate(comment=args.comment, reviewer_group_id=args.reviewer_group_id)

    def load(self, ctx: ActionContext, args: RequestReviewArguments) -> Target:
        from modelryx.api.items import readable_item_revision
        from modelryx.api.revision_approvals import check_review_submission

        readable_item_revision(ctx.db, args.item_id, args.revision_id, ctx.principal)
        checked = check_review_submission(
            ctx.db, ctx.principal, args.item_id, args.revision_id, self._payload(args)
        )
        if args.reviewer_group_id is not None:
            group = ctx.db.get(UserGroup, args.reviewer_group_id)
            if group is None or not group.is_active:
                raise HTTPException(422, "Reviewer group is not active or does not exist")
        return Target("revision", checked.revision.id, checked)

    def fingerprint(self, ctx, target, args) -> str:
        checked = target.value
        revision = checked.revision
        return fingerprint(
            {
                "revision": revision.id,
                "state": revision.state,
                "lifecycle": revision.lifecycle_state,
                "current_revision": checked.item.current_revision_id,
                "snapshot": checked.snapshot.id,
                "pending": checked.pending.id if checked.pending is not None else None,
            }
        )

    def preview(self, ctx, target, args) -> dict[str, Any]:
        checked = target.value
        item, revision = checked.item, checked.revision
        required = (
            ctx.settings.approval_assembly_required_count
            if item.part_type == "ASSEMBLY"
            else ctx.settings.approval_required_count
        )
        group = (
            ctx.db.get(UserGroup, args.reviewer_group_id)
            if args.reviewer_group_id is not None
            else None
        )
        label = f"{item.part_number} rev {revision.revision_code}"
        review = {
            "required_approvals": required,
            "reviewers": group.name if group is not None else "Any eligible reviewer",
            "due_in_hours": ctx.settings.approval_due_hours,
            "content_version": checked.snapshot.sequence,
        }
        if args.comment:
            review["comment"] = args.comment
        preview: dict[str, Any] = {
            "title": f"Request review of {label}",
            "summary": f"Submit {label} ({item.name}) for review.",
            "target": label,
            "review": review,
            "persistent_change": "A review request is created and reviewers are notified.",
            "confirmation_reason": "Review requests notify people and start the approval clock.",
        }
        if checked.pending is not None:
            preview["replaces"] = "The pending review of an older content version becomes stale."
        return preview

    def execute(self, ctx, target, args) -> dict[str, Any]:
        from sqlalchemy.exc import IntegrityError

        from modelryx.api.revision_approvals import create_approval_request

        revision = target.value.revision
        try:
            approval = create_approval_request(
                ctx.db,
                ctx.principal,
                ctx.settings,
                args.item_id,
                revision.id,
                self._payload(args),
                ctx.request_id,
                audit_details={"ai_action_proposal_id": str(ctx.proposal_id)},
            )
        except IntegrityError as exc:
            raise HTTPException(409, "Revision already has a pending review") from exc
        return {
            "approval_id": str(approval.id),
            "status": approval.status,
            "required_approvals": approval.required_approvals,
            "due_at": approval.due_at.isoformat(),
        }


class EditCADParameter:
    """Apply one dimension, material or title block change to a CAD working copy.

    This is the first confirmation.

    Confirming opens a CAD session, records the same plan the edit panel would, and queues the
    CAD worker. Nothing reaches the revision until the user reviews the verified result and
    saves it (second confirmation on the CAD review page).
    """

    section = "cad-edit"

    @staticmethod
    def _change(args: EditCADArguments):
        from modelryx.cad.models import (
            CADAttributeChangeRequest,
            CADMaterialChangeRequest,
            CADParameterChangeRequest,
        )

        if args.material is not None:
            return CADMaterialChangeRequest(material=args.material)
        if args.text is not None:
            return CADAttributeChangeRequest(attribute=args.parameter, text=args.text)
        return CADParameterChangeRequest(
            target_id=args.target_id, parameter=args.parameter, value=args.value, unit=args.unit
        )

    @staticmethod
    def _editable(ctx: ActionContext, args: EditCADArguments | MakeDrawingArguments):
        """The working revision, its CAD worker and its native file, or why there is none."""
        from modelryx.api.cad import _current_native_file
        from modelryx.api.items import readable_item_revision
        from modelryx.cad.registry import editing_workers

        if not ctx.settings.cad_editing_enabled:
            raise HTTPException(422, "CAD editing is turned off on this server")
        revision = readable_item_revision(ctx.db, args.item_id, args.revision_id, ctx.principal)
        if revision.lifecycle_state != "WORKING":
            raise HTTPException(422, "Only a working revision can be edited")
        worker = next(
            (
                w
                for w in editing_workers(ctx.db, ctx.settings)
                if w["capabilities"]["cadSystem"].casefold() == str(revision.cad_system).casefold()
            ),
            None,
        )
        if worker is None:
            raise HTTPException(422, f"No {revision.cad_system} editing worker is available")
        native = _current_native_file(ctx.db, revision)
        if native is None:
            raise HTTPException(409, "The revision has no verified native CAD file")
        return revision, worker, native

    @staticmethod
    def _check_free(ctx: ActionContext, revision) -> None:
        from sqlalchemy import select

        from modelryx.cad.sessions import ACTIVE_SESSION_STATES
        from modelryx.models import CADSession, Checkout

        active = ctx.db.scalar(
            select(CADSession).where(
                CADSession.revision_id == revision.id,
                CADSession.status.in_(ACTIVE_SESSION_STATES),
            )
        )
        if active is not None:
            raise HTTPException(409, "The revision already has an open CAD edit")
        if ctx.db.scalar(select(Checkout).where(Checkout.revision_id == revision.id)):
            raise HTTPException(409, "The revision is checked out")

    def load(self, ctx: ActionContext, args: EditCADArguments) -> Target:
        from modelryx.api.cad import _revision_inspection
        from modelryx.cad.models import CADAttributeChangeRequest, CADMaterialChangeRequest
        from modelryx.cad.plans import (
            describe_change,
            parameter_label,
            resolve_attribute_change,
            resolve_parameter_change,
        )

        revision, worker, native = self._editable(ctx, args)
        inspection = _revision_inspection(ctx.db, revision)
        change = self._change(args)
        if isinstance(change, CADMaterialChangeRequest):
            current = inspection.material
            if current is not None and current.casefold() == change.material.casefold():
                raise HTTPException(422, "Requested material is already current")
            target_id, parameter, expected, new_value, unit = (
                "document",
                "material",
                current,
                change.material,
                None,
            )
        elif isinstance(change, CADAttributeChangeRequest):
            try:
                parameter, expected = resolve_attribute_change(change, inspection)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            target_id, new_value, unit = change.target_id, change.text, None
        else:
            try:
                _, expected, unit, _ = resolve_parameter_change(change, inspection)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            target_id, parameter, new_value = change.target_id, change.parameter, change.value
        self._check_free(ctx, revision)
        return Target(
            "revision",
            revision.id,
            {
                "revision": revision,
                "worker_id": worker["id"],
                "native_sha256": native.sha256,
                "change": change,
                "expected": expected,
                "summary": describe_change(
                    inspection, target_id, parameter, expected, new_value, unit
                ),
                "label": parameter_label(inspection, target_id, parameter),
                "new_value": new_value,
                "unit": unit,
            },
        )

    def fingerprint(self, ctx, target, args) -> str:
        value = target.value
        return fingerprint(
            {
                "revision": target.id,
                "lifecycle": value["revision"].lifecycle_state,
                "native": value["native_sha256"],
                "expected": value["expected"],
            }
        )

    def preview(self, ctx, target, args) -> dict[str, Any]:
        value = target.value
        revision = value["revision"]
        item = ctx.db.get(Item, revision.part_id)
        label = f"{item.part_number} rev {revision.revision_code}"
        unit = value["unit"]

        def shown(number):
            if number is None:
                return None
            if isinstance(number, float) and number.is_integer():
                number = int(number)
            return f"{number} {unit}" if unit else number

        return {
            "title": f"Edit CAD model of {label}",
            "summary": f"{value['summary']} on {label} ({item.name}).",
            "target": label,
            "changes": {
                value["label"]: {
                    "before": shown(value["expected"]),
                    "after": shown(value["new_value"]),
                }
            },
            "persistent_change": (
                f"{revision.cad_system} applies the change to a working copy and checks that the "
                "part rebuilds. Nothing is saved to the revision until you review the result and "
                "save it as a new version or revision."
            ),
            "confirmation_reason": "The CAD worker changes the model geometry.",
        }

    def execute(self, ctx, target, args) -> dict[str, Any]:
        from modelryx.api.cad import build_cad_plan, open_cad_session, start_cad_execution
        from modelryx.cad.sessions import remove_workspace
        from modelryx.services.storage import get_storage

        value = target.value
        revision = value["revision"]
        audit = {"ai_action_proposal_id": str(ctx.proposal_id)}
        session = open_cad_session(
            ctx.db,
            ctx.settings,
            ctx.principal,
            revision.id,
            value["worker_id"],
            ctx.request_id,
            audit_details=audit,
        )
        try:
            if session.status != "READY":
                raise HTTPException(409, "The CAD working copy could not be prepared")
            plan = build_cad_plan(
                ctx.db,
                ctx.settings,
                ctx.principal,
                session,
                value["change"],
                ctx.request_id,
                audit_details=audit,
            )
            execution = start_cad_execution(
                ctx.db,
                ctx.principal,
                plan,
                session,
                revision,
                f"ai-action-{ctx.proposal_id}",
                ctx.request_id,
                audit_details=audit,
            )
        except Exception:
            remove_workspace(get_storage(ctx.settings), session.workspace_key)
            raise
        return {
            "status": "APPLYING",
            "session_id": str(session.id),
            "execution_id": str(execution.id),
            "summary": value["summary"],
            "follow_path": (
                f"/items/{revision.part_id}/revisions/{revision.id}?section={self.section}"
            ),
        }


class MakeDrawing(EditCADParameter):
    """Add a drawing page to a CAD working copy. This is the first confirmation.

    The user sees the PDF on the review page and saves it there (second confirmation).
    """

    section = "cad-drawing"

    def load(self, ctx: ActionContext, args: MakeDrawingArguments) -> Target:
        from modelryx.api.cad import _has_own_drawing, _revision_inspection
        from modelryx.cad.models import CADDrawingCreateRequest

        revision, worker, native = self._editable(ctx, args)
        item = ctx.db.get(Item, revision.part_id)
        if item.part_type != "PART":
            raise HTTPException(422, "A drawing can only be made of a part, not of an assembly")
        operations = (worker["capabilities"].get("editing") or {}).get("operations", ())
        if "drawing.create" not in operations:
            raise HTTPException(422, f"The {revision.cad_system} worker cannot make drawings")
        if _has_own_drawing(ctx.db, revision):
            raise HTTPException(422, "The file of this part already has a drawing page")
        _revision_inspection(ctx.db, revision)  # Refuses a part whose CAD data was never read.
        self._check_free(ctx, revision)
        return Target(
            "revision",
            revision.id,
            {
                "revision": revision,
                "worker_id": worker["id"],
                "native_sha256": native.sha256,
                "change": CADDrawingCreateRequest(operation="drawing.create", date=ctx.local_date),
                "expected": {},
                "summary": f"Make a drawing of {item.part_number}",
            },
        )

    def preview(self, ctx, target, args) -> dict[str, Any]:
        revision = target.value["revision"]
        item = ctx.db.get(Item, revision.part_id)
        label = f"{item.part_number} rev {revision.revision_code}"
        return {
            "title": f"Make a drawing of {label}",
            "summary": (
                f"An A3 sheet of {label} ({item.name}) with three views, a 3D view, the overall "
                "size, holes, slots, pockets and radii. It is a draft to check and complete."
            ),
            "target": label,
            "persistent_change": (
                f"{revision.cad_system} makes the drawing in a working copy. A drawing that "
                "Modelryx made before is replaced, unless somebody changed it. Nothing is saved "
                "to the revision until you review the drawing and save it as a new version or "
                "revision."
            ),
            "confirmation_reason": "The CAD worker adds a page to the CAD file.",
        }


class CreatePart:
    """Build a new part from a form. It is no Item until the user checks it in."""

    def load(self, ctx: ActionContext, args: CreatePartArguments) -> Target:
        from modelryx_worker_sdk.part_form import FormError, read_form

        from modelryx.cad.part_drafts import offering_worker

        if not ctx.settings.cad_editing_enabled:
            raise HTTPException(422, "CAD editing is turned off on this server")
        try:
            form = read_form(args.form)
        except FormError as exc:
            raise HTTPException(422, "; ".join(exc.problems)[:1000]) from exc
        try:
            worker = offering_worker(ctx.db, ctx.settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # The part does not exist yet: the proposal id becomes its id.
        return Target("part_draft", ctx.proposal_id, {"form": form, "worker": worker})

    def fingerprint(self, ctx, target, args) -> str:
        from modelryx_worker_sdk.part_form import form_values

        return fingerprint(
            {"form": form_values(target.value["form"]), "worker": target.value["worker"]["id"]}
        )

    def preview(self, ctx, target, args) -> dict[str, Any]:
        from modelryx.assistant.part_forms import SHAPE_NAMES, describe

        form = target.value["form"]
        return {
            "title": f"Make a new part: {args.name}",
            "summary": f"A new {SHAPE_NAMES[form.shape]}. All sizes are in mm.",
            "target": args.name,
            "sizes": describe(form, args.assumed),
            "left_out": args.left_out,
            "persistent_change": (
                "The CAD system builds the part in the background. It is no Item yet: only you see "
                "it, and it is deleted after 7 days if you do not check it in."
            ),
            "confirmation_reason": "The CAD worker makes a new CAD file.",
        }

    def execute(self, ctx, target, args) -> dict[str, Any]:
        from modelryx.cad.part_drafts import (
            MAX_OPEN_DRAFTS,
            create_part_draft,
            open_draft_count,
        )

        if open_draft_count(ctx.db, ctx.user.id) >= MAX_OPEN_DRAFTS:
            raise HTTPException(
                409, f"You already have {MAX_OPEN_DRAFTS} new parts that are being built"
            )
        draft = create_part_draft(
            ctx.db,
            ctx.settings,
            draft_id=target.id,
            owner_id=ctx.user.id,
            name=args.name,
            form=args.form,
            worker=target.value["worker"],
            request_id=ctx.request_id,
            audit_details={"ai_action_proposal_id": str(ctx.proposal_id)},
        )
        return {"part_draft_id": str(draft.id), "status": draft.status}


HANDLERS: dict[str, ActionHandler] = {
    "request_validation": RequestValidation(),
    "update_item_properties": UpdateItemProperties(),
    "create_change_request": CreateChangeRequest(),
    "request_review": RequestReview(),
    "edit_cad_parameter": EditCADParameter(),
    "make_drawing": MakeDrawing(),
    "create_part": CreatePart(),
}
