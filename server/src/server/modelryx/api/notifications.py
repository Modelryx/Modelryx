"""Administration of notification emails and webhooks."""

import secrets
import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.models import NotificationDelivery, NotificationWebhook, User, UserNotification
from modelryx.models.common import utcnow
from modelryx.services.notification_delivery import (
    DeliveryError,
    call_webhook,
    compose_email,
    ping_payload,
    send_email,
)

router = APIRouter(prefix="/api/v1/admin/notifications", tags=["administration"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]
WebhookEvent = Literal[
    "review.requested",
    "revision.released",
    "processing.failed",
    "change_request.submitted",
    "change_request.decided",
]


class EmailStatus(BaseModel):
    configured: bool
    server: str | None
    sender: str | None
    web_url: str | None
    active_users: int
    active_users_with_email: int


class WebhookResponse(BaseModel):
    id: uuid.UUID
    name: str
    url: str
    events: list[str]
    is_active: bool
    created_at: datetime


class WebhookWithSecret(WebhookResponse):
    """Only the answer that makes a secret contains it."""

    secret: str


class DeliveryResponse(BaseModel):
    id: uuid.UUID
    channel: Literal["email", "webhook"]
    receiver: str
    event: str
    title: str
    status: Literal["PENDING", "SENT", "FAILED", "SKIPPED"]
    attempts: int
    last_error: str | None
    created_at: datetime
    finished_at: datetime | None


class NotificationSettings(BaseModel):
    email: EmailStatus
    webhooks: list[WebhookResponse]
    failed_deliveries: int
    deliveries: list[DeliveryResponse]


class TestResult(BaseModel):
    sent_to: str


class WebhookFields(BaseModel, extra="forbid"):
    @field_validator("url", check_fields=False)
    @classmethod
    def usable_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        try:
            parts = urlsplit(value)
            usable = parts.scheme in {"http", "https"} and parts.hostname and parts.port != 0
        except ValueError:
            usable = False
        if not usable or any(char.isspace() or ord(char) < 32 for char in value):
            raise ValueError("Enter an address that starts with https:// or http://")
        if parts.username is not None or parts.password is not None:
            raise ValueError("The address must not contain a user name or password")
        return value

    @field_validator("name", check_fields=False)
    @classmethod
    def usable_name(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Enter a name")
        return value.strip() if value else value

    @field_validator("events", check_fields=False)
    @classmethod
    def distinct_events(cls, value: list[str] | None) -> list[str] | None:
        return sorted(set(value)) if value else value


class WebhookCreate(WebhookFields):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2000)
    events: list[WebhookEvent] = Field(min_length=1)


class WebhookUpdate(WebhookFields):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=1, max_length=2000)
    events: list[WebhookEvent] | None = Field(default=None, min_length=1)
    is_active: bool | None = None


def _webhook_response(row: NotificationWebhook) -> WebhookResponse:
    return WebhookResponse(
        id=row.id,
        name=row.name,
        url=row.url,
        events=row.events_json,
        is_active=row.is_active,
        created_at=row.created_at,
    )


def _with_secret(row: NotificationWebhook) -> WebhookWithSecret:
    return WebhookWithSecret(**_webhook_response(row).model_dump(), secret=row.secret)


def _new_secret() -> str:
    return "mxwh_" + secrets.token_urlsafe(32)


def _webhook(db: Session, webhook_id: uuid.UUID) -> NotificationWebhook:
    row = db.get(NotificationWebhook, webhook_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Webhook not found")
    return row


def _audit(
    db: Session, principal: Principal, request: Request, row: NotificationWebhook, action: str,
    **details,
) -> None:
    # The path of an address often holds a token, so the audit log names only the host.
    record_audit(
        db,
        actor_id=user_for_principal(db, principal).id,
        action=f"notification.webhook_{action}",
        entity_type="notification_webhook",
        entity_id=row.id,
        request_id=request.state.request_id,
        details={"name": row.name, "host": urlsplit(row.url).hostname, **details},
    )


@router.get("", response_model=NotificationSettings)
def notification_settings(db: Db, principal: Actor, settings: Config) -> NotificationSettings:
    require_admin(principal)
    users, with_email = db.execute(
        select(func.count(), func.count(User.email)).where(User.is_active.is_(True))
    ).one()
    deliveries = db.execute(
        select(NotificationDelivery, NotificationWebhook.name, User.email, User.external_subject)
        .outerjoin(NotificationWebhook, NotificationWebhook.id == NotificationDelivery.webhook_id)
        .outerjoin(UserNotification, UserNotification.id == NotificationDelivery.notification_id)
        .outerjoin(User, User.id == UserNotification.user_id)
        .order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id)
        .limit(50)
    )
    configured = settings.email_configured
    return NotificationSettings(
        email=EmailStatus(
            configured=configured,
            server=f"{settings.smtp_host}:{settings.smtp_port}" if configured else None,
            sender=settings.smtp_from if configured else None,
            web_url=settings.web_url or None,
            active_users=users,
            active_users_with_email=with_email,
        ),
        webhooks=[
            _webhook_response(row)
            for row in db.scalars(select(NotificationWebhook).order_by(NotificationWebhook.name))
        ],
        failed_deliveries=db.scalar(
            select(func.count())
            .select_from(NotificationDelivery)
            .where(NotificationDelivery.status == "FAILED")
        )
        or 0,
        deliveries=[
            DeliveryResponse(
                id=row.id,
                channel="webhook" if row.webhook_id else "email",
                receiver=webhook_name or email or username or "",
                event=row.event,
                title=row.title,
                status=row.status,
                attempts=row.attempts,
                last_error=row.last_error,
                created_at=row.created_at,
                finished_at=row.finished_at,
            )
            for row, webhook_name, email, username in deliveries
        ],
    )


@router.post("/test-email", response_model=TestResult)
def send_test_email(db: Db, principal: Actor, settings: Config) -> TestResult:
    """Send an email to the administrator who asks, to check the mail server settings."""
    require_admin(principal)
    user = user_for_principal(db, principal)
    if not settings.email_configured:
        raise HTTPException(status_code=409, detail="No mail server is set up")
    if not user.email:
        raise HTTPException(
            status_code=409, detail="Add your own email address under My account first"
        )
    address = user.email
    message = compose_email(
        settings,
        address,
        "Modelryx: test email",
        "\n\n".join(filter(None, ["The mail server settings of Modelryx work.", settings.web_url])),
        str(uuid.uuid4()),
    )
    db.rollback()  # Give the connection back while the mail server answers.
    try:
        send_email(settings, message)
    except DeliveryError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return TestResult(sent_to=address)


@router.post("/webhooks", response_model=WebhookWithSecret, status_code=status.HTTP_201_CREATED)
def create_webhook(
    payload: WebhookCreate, request: Request, db: Db, principal: Actor
) -> WebhookWithSecret:
    require_admin(principal)
    row = NotificationWebhook(
        id=uuid.uuid4(),
        name=payload.name,
        url=payload.url,
        secret=_new_secret(),
        events_json=payload.events,
        is_active=True,
        created_by=user_for_principal(db, principal).id,
    )
    db.add(row)
    _audit(db, principal, request, row, "created", events=payload.events)
    db.commit()
    return _with_secret(row)


@router.patch("/webhooks/{webhook_id}", response_model=WebhookResponse)
def update_webhook(
    webhook_id: uuid.UUID, payload: WebhookUpdate, request: Request, db: Db, principal: Actor
) -> WebhookResponse:
    require_admin(principal)
    row = _webhook(db, webhook_id)
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    for name, value in changes.items():
        setattr(row, "events_json" if name == "events" else name, value)
    _audit(db, principal, request, row, "updated", fields=sorted(changes))
    db.commit()
    return _webhook_response(row)


@router.post("/webhooks/{webhook_id}/secret", response_model=WebhookWithSecret)
def replace_webhook_secret(
    webhook_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> WebhookWithSecret:
    require_admin(principal)
    row = _webhook(db, webhook_id)
    row.secret = _new_secret()
    _audit(db, principal, request, row, "secret_replaced")
    db.commit()
    return _with_secret(row)


@router.delete("/webhooks/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_webhook(webhook_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> None:
    require_admin(principal)
    row = _webhook(db, webhook_id)
    _audit(db, principal, request, row, "deleted")
    db.delete(row)
    db.commit()


@router.post("/webhooks/{webhook_id}/test", response_model=TestResult)
def test_webhook(webhook_id: uuid.UUID, db: Db, principal: Actor) -> TestResult:
    """Call the address now with a ``ping`` event."""
    require_admin(principal)
    row = _webhook(db, webhook_id)
    name, url, secret = row.name, row.url, row.secret
    db.rollback()  # Give the connection back while the address answers.
    try:
        call_webhook(url, secret, uuid.uuid4(), ping_payload(name))
    except DeliveryError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return TestResult(sent_to=name)


@router.post("/deliveries/{delivery_id}/retry", status_code=status.HTTP_204_NO_CONTENT)
def retry_delivery(delivery_id: uuid.UUID, db: Db, principal: Actor) -> None:
    """Send a failed delivery again, with all its attempts."""
    require_admin(principal)
    row = db.get(NotificationDelivery, delivery_id, with_for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="Delivery not found")
    if row.status != "FAILED":
        raise HTTPException(status_code=409, detail="Only a failed delivery can be sent again")
    row.status = "PENDING"
    row.attempts = 0
    row.available_at = utcnow()
    row.finished_at = None
    db.commit()
