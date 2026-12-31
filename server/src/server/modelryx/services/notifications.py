"""Create in-app notifications, and queue the emails and webhook calls that go with them.

Everything here joins the caller's transaction and only writes rows. The general worker sends
them later (services/notification_delivery.py), so a slow mail server never holds up a request.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.access import item_reader_condition
from modelryx.core.config import get_settings
from modelryx.models import (
    DownloadBundle,
    Favorite,
    Item,
    NotificationDelivery,
    NotificationWebhook,
    ProcessingJob,
    Revision,
    RevisionApprovalRequest,
    RevisionContentSnapshot,
    StagingSession,
    User,
    UserNotification,
)
from modelryx.models.common import utcnow

logger = logging.getLogger("modelryx.notifications")

# What people choose under My account, and the notifications that belong to it.
EMAIL_TOPICS = {
    "reviews": ("APPROVAL_", "CHANGE_REQUEST_"),
    "releases": ("REVISION_RELEASED",),
    "processing": ("PROCESSING_FAILED", "CHECKIN_FAILED"),
    "checkouts": ("CHECKOUT_",),
    "notes": ("MODEL_NOTE",),
    "system": ("BACKUP_",),
}
DEFAULT_EMAIL_TOPICS = ("reviews", "releases", "processing")

REVIEW_REQUESTED = "review.requested"
REVISION_RELEASED = "revision.released"
PROCESSING_FAILED = "processing.failed"
CHANGE_REQUEST_SUBMITTED = "change_request.submitted"
CHANGE_REQUEST_DECIDED = "change_request.decided"
WEBHOOK_EVENTS = (
    REVIEW_REQUESTED,
    REVISION_RELEASED,
    PROCESSING_FAILED,
    CHANGE_REQUEST_SUBMITTED,
    CHANGE_REQUEST_DECIDED,
)

# Emails wait this long, so that several notifications at once make one message.
EMAIL_GATHER_SECONDS = 30

_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")


def clean_email(value: str | None) -> str | None:
    """The address without spaces around it, or None when it is empty."""
    address = (value or "").strip()
    if not address:
        return None
    if len(address) > 254 or not _EMAIL.fullmatch(address) or ".." in address:
        raise ValueError("Enter an email address such as name@example.com")
    return address


def email_topics(user: User) -> list[str]:
    chosen = DEFAULT_EMAIL_TOPICS if user.email_topics is None else user.email_topics
    return [topic for topic in EMAIL_TOPICS if topic in chosen]


def wants_email(user: User, kind: str) -> bool:
    return bool(user.email and user.is_active) and any(
        kind.startswith(EMAIL_TOPICS[topic]) for topic in email_topics(user)
    )


def item_path(item_id: object, revision_id: object = None) -> str:
    return f"/items/{item_id}" + (f"/revisions/{revision_id}" if revision_id else "")


def change_request_path(request_id: object) -> str:
    return f"/change-requests/{request_id}"


def web_link(path: str) -> str | None:
    base = get_settings().web_url
    return f"{base}{path}" if base else None


def add_notification(db: Session, row: UserNotification) -> None:
    """Save an in-app notification, and queue its email if the person wants one."""
    db.add(row)
    queue_email(db, row)


def queue_email(db: Session, row: UserNotification) -> None:
    if not get_settings().email_configured:
        return
    user = db.get(User, row.user_id)
    if user is None or not wants_email(user, row.kind):
        return
    row.id = row.id or uuid.uuid4()
    waiting = db.scalar(
        select(NotificationDelivery.id).where(
            NotificationDelivery.notification_id == row.id,
            NotificationDelivery.status == "PENDING",
            # One that is being sent already has its text.
            NotificationDelivery.attempts == 0,
        )
    )
    if waiting is None:
        db.add(
            NotificationDelivery(
                notification_id=row.id,
                event=row.kind,
                title=row.title[:255],
                available_at=utcnow() + timedelta(seconds=EMAIL_GATHER_SECONDS),
            )
        )


def queue_webhooks(db: Session, event: str, title: str, message: str, data: dict) -> None:
    webhooks = db.scalars(
        select(NotificationWebhook).where(
            NotificationWebhook.is_active.is_(True),
            NotificationWebhook.events_json.contains([event]),
        )
    ).all()
    for webhook in webhooks:
        db.add(
            NotificationDelivery(
                webhook_id=webhook.id,
                event=event,
                title=title[:255],
                payload_json=webhook_payload(event, title, message, data),
            )
        )


def webhook_payload(event: str, title: str, message: str, data: dict) -> dict:
    item, revision = data.get("item") or {}, data.get("revision") or {}
    if data.get("change_request"):
        path = change_request_path(data["change_request"]["id"])
    else:
        path = item_path(item["id"], revision.get("id")) if item.get("id") else None
    return {
        "event": event,
        "occurred_at": utcnow().isoformat(),
        "title": title,
        "text": f"{title}. {message}",
        "url": web_link(path) if path else None,
        "data": data,
    }


def item_data(item: Item, revision: Revision) -> dict:
    return {
        "item": {
            "id": str(item.id),
            "number": item.part_number,
            "name": item.name,
            "type": item.part_type,
        },
        "revision": {"id": str(revision.id), "code": revision.revision_code},
    }


def _in_savepoint(db: Session, what: str, action: Callable[[], None]) -> None:
    """A notification that cannot be made must not undo the work that it reports."""
    try:
        with db.begin_nested():
            action()
    except Exception:
        logger.exception("notification_failed kind=%s", what)


def _notify(
    db: Session,
    people: Iterable[uuid.UUID],
    *,
    kind: str,
    key: str,
    title: str,
    message: str,
    entity_type: str,
    entity_id: uuid.UUID,
    details: dict,
) -> None:
    keys = {f"{key}:{user_id}": user_id for user_id in people}
    known = set(
        db.scalars(
            select(UserNotification.dedupe_key).where(UserNotification.dedupe_key.in_(list(keys)))
        )
    )
    for dedupe_key, user_id in keys.items():
        if dedupe_key not in known:
            add_notification(
                db,
                UserNotification(
                    user_id=user_id,
                    kind=kind,
                    dedupe_key=dedupe_key,
                    title=title[:255],
                    message=message,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    details_json=details,
                ),
            )


def _active_readers(db: Session, user_ids: set[uuid.UUID], item: Item) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(User.id).where(
                User.id.in_(user_ids), User.is_active.is_(True), item_reader_condition(db, item)
            )
        )
    )


def notify_revision_released(
    db: Session,
    *,
    item: Item,
    revision: Revision,
    actor_id: uuid.UUID,
    approval_id: uuid.UUID | None,
    change_id: uuid.UUID | None,
) -> None:
    """Tell its author, who asked for the review, and people with the item in their favorites."""

    def notify() -> None:
        people = {revision.created_by}
        if approval_id is not None:
            people.add(db.get_one(RevisionApprovalRequest, approval_id).requested_by)
        people.update(db.scalars(select(Favorite.user_id).where(Favorite.item_id == item.id)))
        actor = db.get_one(User, actor_id)
        title = f"Released: {item.part_number} Rev {revision.revision_code}"
        message = f"{actor.display_name} released this revision."
        _notify(
            db,
            _active_readers(db, people - {actor_id}, item),
            kind="REVISION_RELEASED",
            key=f"revision-released:{revision.id}",
            title=title,
            message=message,
            entity_type="revision",
            entity_id=revision.id,
            details={
                "item_id": str(item.id),
                "item_number": item.part_number,
                "revision_id": str(revision.id),
                "revision_code": revision.revision_code,
            },
        )
        queue_webhooks(
            db,
            REVISION_RELEASED,
            title,
            message,
            {
                **item_data(item, revision),
                "released_by": actor.display_name,
                "change_order_id": str(change_id) if change_id else None,
            },
        )

    _in_savepoint(db, "REVISION_RELEASED", notify)


def _short(text: str | None, limit: int = 500) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def notify_processing_failed(db: Session, job: ProcessingJob) -> None:
    """Tell the person who saved the files, or asked for the download, that a job gave up."""

    def notify() -> None:
        revision = db.get_one(Revision, job.revision_id)
        item = db.get_one(Item, revision.part_id)
        bundle = db.scalar(select(DownloadBundle).where(DownloadBundle.processing_job_id == job.id))
        snapshot = db.get(RevisionContentSnapshot, job.snapshot_id) if job.snapshot_id else None
        owner = (bundle or snapshot or revision).created_by
        what = "Download package" if bundle else "Processing"
        title = f"{what} failed: {item.part_number} Rev {revision.revision_code}"
        errors = (job.diagnostics_json or {}).get("errors") or [{}]
        suggestion = _short(errors[0].get("fix_suggestion"))
        message = " ".join(filter(None, [_short(job.error_detail), suggestion]))
        _notify(
            db,
            _active_readers(db, {owner}, item),
            kind="PROCESSING_FAILED",
            # A job that is started again and fails again is reported again.
            key=f"processing-failed:{job.id}:{(job.finished_at or utcnow()).isoformat()}",
            title=title,
            message=message,
            entity_type="revision",
            entity_id=revision.id,
            details={
                "job_id": str(job.id),
                "item_id": str(item.id),
                "item_number": item.part_number,
                "revision_id": str(revision.id),
                "revision_code": revision.revision_code,
            },
        )
        queue_webhooks(
            db,
            PROCESSING_FAILED,
            title,
            message,
            {
                **item_data(item, revision),
                "step": "download_package" if bundle else "processing",
                "job": {"id": str(job.id), "type": job.type},
                "error": {"code": errors[0].get("code"), "message": _short(job.error_detail)},
            },
        )

    _in_savepoint(db, "PROCESSING_FAILED", notify)


def notify_checkin_failed(db: Session, staging: StagingSession) -> None:
    """Tell the person that their check-in was not saved."""

    def notify() -> None:
        proposal = staging.proposal_json or {}
        number = (proposal.get("item") or {}).get("item_number")
        workflow = (staging.result_json or {}).get("workflow") or {}
        title = f"Check-in failed: {number}" if number else "Check-in failed"
        message = _short(workflow.get("error_detail")) or "The check-in was not saved."
        _notify(
            db,
            [staging.created_by],
            kind="CHECKIN_FAILED",
            key=f"checkin-failed:{staging.id}:{workflow.get('updated_at')}",
            title=title,
            message=message,
            entity_type="staging_session",
            entity_id=staging.id,
            details={"staging_id": str(staging.id), "item_number": number},
        )
        queue_webhooks(
            db,
            PROCESSING_FAILED,
            title,
            message,
            {
                "item": {"id": None, "number": number},
                "revision": None,
                "step": "check_in",
                "error": {"code": None, "message": message},
            },
        )

    _in_savepoint(db, "CHECKIN_FAILED", notify)
