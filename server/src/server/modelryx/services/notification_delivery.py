"""Send the queued emails and webhook calls.

The general worker calls ``deliver_once`` in a lane of its own. A delivery is claimed and
committed first and sent without an open transaction. If the worker stops in between, it is sent
again after the lease, so a receiver can get it twice, with the same ``Message-ID`` or
``X-Modelryx-Delivery``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import smtplib
import ssl
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, parseaddr

import httpx
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from modelryx.core.access import item_reader_condition
from modelryx.core.config import Settings
from modelryx.models import (
    ChangeRequestItem,
    ChangeRequestStage,
    Item,
    NotificationDelivery,
    NotificationWebhook,
    User,
    UserNotification,
)
from modelryx.models.common import utcnow
from modelryx.services.notifications import (
    change_request_path,
    item_path,
    wants_email,
    web_link,
    webhook_payload,
)

logger = logging.getLogger("modelryx.notifications")

# Waits after the first, second, ... failed attempt. After the last one it is given up.
RETRY_SECONDS = (60, 5 * 60, 30 * 60, 2 * 3600, 6 * 3600)
MAX_ATTEMPTS = len(RETRY_SECONDS) + 1
# Longer than sending can take with the longest timeouts.
LEASE_SECONDS = 15 * 60
# After a failure, what waits for the same receiver is held, so that it cannot block the lane.
HOLD_SECONDS = 60
MAX_IN_ONE_EMAIL = 50
WEBHOOK_TIMEOUT_SECONDS = 10.0
KEEP_DAYS = 30


class DeliveryError(Exception):
    """``permanent`` failures are not tried again. ``receiver_down`` holds the others back."""

    def __init__(self, detail: str, *, permanent: bool = False, receiver_down: bool = False):
        super().__init__(detail)
        self.permanent = permanent
        self.receiver_down = receiver_down


@dataclass
class Claim:
    """What is sent in one go, copied so that no transaction stays open."""

    ids: list[uuid.UUID]
    message: EmailMessage | None = None
    webhook_id: uuid.UUID | None = None
    url: str = ""
    secret: str = ""
    payload: dict = field(default_factory=dict)


# --- email -------------------------------------------------------------------------------


def _one_line(text: str) -> str:
    return " ".join(text.split())


def compose_email(settings: Settings, to: str, subject: str, body: str, key: str) -> EmailMessage:
    name, address = parseaddr(settings.smtp_from)
    message = EmailMessage()
    message["From"] = formataddr((name or "Modelryx", address))
    message["To"] = to
    message["Subject"] = _one_line(subject)
    message["Date"] = format_datetime(utcnow())
    message["Message-ID"] = f"<{key}@{address.rpartition('@')[2]}>"
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(body)
    return message


def notification_link(row: UserNotification) -> str | None:
    if row.entity_type == "backup":
        return web_link("/admin")
    if row.entity_type == "staging_session":
        return web_link(f"/stages?stageId={row.entity_id}")
    if row.entity_type == "change_request":
        return web_link(change_request_path(row.entity_id))
    details = row.details_json or {}
    if not details.get("item_id"):
        return web_link("/notifications")
    path = item_path(details["item_id"], details.get("revision_id"))
    if details.get("note_id") and details.get("revision_id"):
        path += f"?section=preview&note={details['note_id']}"
    return web_link(path)


def notifications_email(
    settings: Settings, user: User, rows: list[UserNotification], key: str
) -> EmailMessage:
    subject = rows[0].title if len(rows) == 1 else f"{len(rows)} notifications"
    parts = [f"Hello {_one_line(user.display_name)},"]
    for row in rows:
        lines = [row.title, row.message, notification_link(row)]
        parts.append("\n".join(line for line in lines if line))
    parts.append(
        "Modelryx sent this email. Choose which emails you get in Modelryx under My account."
    )
    return compose_email(settings, user.email, f"Modelryx: {subject}", "\n\n".join(parts), key)


def send_email(settings: Settings, message: EmailMessage) -> None:
    timeout = settings.smtp_timeout_seconds
    context = ssl.create_default_context()
    try:
        if settings.smtp_security == "tls":
            server = smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=timeout, context=context
            )
        else:
            server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=timeout)
        with server:
            if settings.smtp_security == "starttls":
                server.starttls(context=context)
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(message)
    except smtplib.SMTPRecipientsRefused as error:
        code, detail = next(iter(error.recipients.values()))
        raise DeliveryError(
            f"The mail server refused the address: {code} {_reply(detail)}", permanent=code >= 500
        ) from error
    except smtplib.SMTPAuthenticationError as error:
        raise DeliveryError(
            f"The mail server refused the user name or password ({error.smtp_code})",
            receiver_down=True,
        ) from error
    except smtplib.SMTPResponseException as error:
        raise DeliveryError(
            f"The mail server answered {error.smtp_code} {_reply(error.smtp_error)}",
            receiver_down=True,
        ) from error
    except (OSError, smtplib.SMTPException) as error:
        raise DeliveryError(
            f"The mail server could not be used: {str(error) or type(error).__name__}",
            receiver_down=True,
        ) from error


def _reply(value: bytes | str) -> str:
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    return _one_line(text)[:300]


# --- webhooks ----------------------------------------------------------------------------


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + digest.hexdigest()


def call_webhook(url: str, secret: str, delivery_id: uuid.UUID, payload: dict) -> None:
    body = json.dumps({"id": str(delivery_id), **payload}, ensure_ascii=False).encode()
    timestamp = str(int(utcnow().timestamp()))
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Modelryx-Webhook/1",
        "X-Modelryx-Event": payload["event"],
        "X-Modelryx-Delivery": str(delivery_id),
        "X-Modelryx-Timestamp": timestamp,
        "X-Modelryx-Signature": sign(secret, timestamp, body),
    }
    try:
        # A redirect could lead anywhere, so it counts as a failure. The answer is not read.
        with (
            httpx.Client(timeout=WEBHOOK_TIMEOUT_SECONDS, follow_redirects=False) as client,
            client.stream("POST", url, content=body, headers=headers) as response,
        ):
            status = response.status_code
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise DeliveryError(
            f"The address did not answer: {type(error).__name__}", receiver_down=True
        ) from error
    if not 200 <= status < 300:
        raise DeliveryError(f"The address answered HTTP {status}", receiver_down=True)


def ping_payload(name: str) -> dict:
    return webhook_payload(
        "ping", "Modelryx test", f"The webhook {name} works.", {"webhook": {"name": name}}
    )


# --- queue -------------------------------------------------------------------------------


def _finish(row: NotificationDelivery, status: str, detail: str | None = None) -> None:
    row.status = status
    row.last_error = detail
    row.finished_at = utcnow()


def _claim_rows(rows: list[NotificationDelivery], now: datetime) -> list[NotificationDelivery]:
    claimed = []
    for row in rows:
        if row.attempts >= MAX_ATTEMPTS:
            _finish(row, "FAILED", row.last_error or "The worker stopped while it was sent")
            continue
        row.attempts += 1
        row.available_at = now + timedelta(seconds=LEASE_SECONDS)
        claimed.append(row)
    return claimed


def _may_still_get(db: Session, user: User, notification: UserNotification) -> bool:
    """The person can have read it, changed their choice or lost access since it was queued."""
    if notification.read_at is not None or not wants_email(user, notification.kind):
        return False
    details = notification.details_json or {}
    if details.get("change_request_id"):
        return _may_get_change_request(db, user, details)
    item_id = details.get("item_id")
    if not item_id:
        return True
    item = db.get(Item, uuid.UUID(item_id))
    return item is not None and bool(
        db.scalar(select(User.id).where(User.id == user.id, item_reader_condition(db, item)))
    )


def _may_get_change_request(db: Session, user: User, details: dict) -> bool:
    if details.get("stage_id"):
        stage = db.get(ChangeRequestStage, uuid.UUID(details["stage_id"]))
        if stage is None or stage.status != "PENDING":
            return False
    items = db.scalars(
        select(Item)
        .join(ChangeRequestItem, ChangeRequestItem.item_id == Item.id)
        .where(ChangeRequestItem.request_id == uuid.UUID(details["change_request_id"]))
    )
    readable = [item_reader_condition(db, item) for item in items]
    return bool(db.scalar(select(User.id).where(User.id == user.id, *readable)))


def _claim_email(
    db: Session, settings: Settings, first: NotificationDelivery, now: datetime
) -> Claim | None:
    notification = db.get_one(UserNotification, first.notification_id)
    user = db.get_one(User, notification.user_id)
    pairs = db.execute(
        select(NotificationDelivery, UserNotification)
        .join(UserNotification, UserNotification.id == NotificationDelivery.notification_id)
        .where(
            UserNotification.user_id == user.id,
            NotificationDelivery.status == "PENDING",
            # New ones still gather; the ones that another worker sends have an attempt.
            or_(NotificationDelivery.available_at <= now, NotificationDelivery.attempts == 0),
        )
        .order_by(NotificationDelivery.created_at)
        .limit(MAX_IN_ONE_EMAIL)
        .with_for_update(of=NotificationDelivery, skip_locked=True)
    ).all()
    notifications = {delivery.id: row for delivery, row in pairs}
    rows = []
    for delivery, row in pairs:
        if settings.email_configured and _may_still_get(db, user, row):
            rows.append(delivery)
        else:
            _finish(delivery, "SKIPPED", "No longer needed")
    rows = _claim_rows(rows, now)
    if not rows:
        return None
    return Claim(
        ids=[row.id for row in rows],
        message=notifications_email(
            settings, user, [notifications[row.id] for row in rows], str(rows[0].id)
        ),
    )


def _claim_webhook(db: Session, row: NotificationDelivery, now: datetime) -> Claim | None:
    webhook = db.get_one(NotificationWebhook, row.webhook_id)
    if not webhook.is_active:
        _finish(row, "SKIPPED", "The webhook is off")
        return None
    if not _claim_rows([row], now):
        return None
    return Claim(
        ids=[row.id],
        webhook_id=webhook.id,
        url=webhook.url,
        secret=webhook.secret,
        payload=row.payload_json or {},
    )


def deliver_once(db: Session, settings: Settings) -> bool:
    """Send the next email or webhook call. Returns if there was one to look at."""
    now = utcnow()
    first = db.scalar(
        select(NotificationDelivery)
        .where(NotificationDelivery.status == "PENDING", NotificationDelivery.available_at <= now)
        .order_by(NotificationDelivery.available_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if first is None:
        db.rollback()
        return False
    claim = (
        _claim_webhook(db, first, now)
        if first.webhook_id
        else _claim_email(db, settings, first, now)
    )
    db.commit()
    if claim is None:
        return True
    error: DeliveryError | None = None
    try:
        if claim.message is not None:
            send_email(settings, claim.message)
        else:
            call_webhook(claim.url, claim.secret, claim.ids[0], claim.payload)
    except DeliveryError as exc:
        error = exc
    except Exception as exc:
        # Something in the message itself; the others must still go out.
        logger.exception("notification_delivery_error")
        error = DeliveryError(f"It could not be sent: {type(exc).__name__}")
    _record(db, claim, error)
    return True


def _record(db: Session, claim: Claim, error: DeliveryError | None) -> None:
    now = utcnow()
    for row in db.scalars(
        select(NotificationDelivery)
        .where(NotificationDelivery.id.in_(claim.ids), NotificationDelivery.status == "PENDING")
        .with_for_update()
    ):
        if error is None:
            _finish(row, "SENT")
        elif error.permanent or row.attempts >= MAX_ATTEMPTS:
            _finish(row, "FAILED", str(error))
        else:
            row.last_error = str(error)
            row.available_at = now + timedelta(seconds=RETRY_SECONDS[row.attempts - 1])
    if error is not None:
        logger.warning(
            "notification_not_delivered channel=%s count=%s error=%s",
            "webhook" if claim.webhook_id else "email",
            len(claim.ids),
            error,
        )
    if error is not None and error.receiver_down:
        hold = now + timedelta(seconds=HOLD_SECONDS)
        db.execute(
            update(NotificationDelivery)
            .where(
                NotificationDelivery.status == "PENDING",
                NotificationDelivery.available_at < hold,
                NotificationDelivery.webhook_id == claim.webhook_id
                if claim.webhook_id
                else NotificationDelivery.webhook_id.is_(None),
            )
            .values(available_at=hold)
        )
    db.commit()


def remove_old_deliveries(db: Session) -> None:
    db.execute(
        delete(NotificationDelivery).where(
            NotificationDelivery.status != "PENDING",
            NotificationDelivery.created_at < utcnow() - timedelta(days=KEEP_DAYS),
        )
    )
