import uuid
from datetime import UTC, datetime, timedelta

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import create_access_token, principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Checkout, Item, Revision, User, UserNotification
from modelryx.services.checkout_notifications import (
    CheckoutNotificationResult,
    checkout_notification_health,
    create_checkout_expiry_notifications,
    record_checkout_notification_run,
)
from sqlalchemy import select

client = TestClient(app)


def test_administrator_can_run_notification_generation_with_audited_result() -> None:
    response = client.post(
        "/api/v1/admin/maintenance/checkout-notifications/run",
        headers=AUTH,
    )
    assert response.status_code == 200
    assert response.json()["examined"] >= response.json()["created"]
    assert response.json()["warning_seconds"] > 0

    with SessionLocal() as db:
        audit = db.scalar(
            select(AuditLog)
            .where(AuditLog.action == "checkout.expiry_notification_run_completed")
            .order_by(AuditLog.occurred_at.desc())
        )
        assert audit is not None
        assert audit.actor_id is not None
        assert audit.details_json["trigger"] == "administrator"
        assert audit.details_json["examined"] == response.json()["examined"]
        assert audit.details_json["created"] == response.json()["created"]


def test_notification_delivery_health_tracks_failures_and_success() -> None:
    with SessionLocal() as db:
        for index in range(3):
            record_checkout_notification_run(db, failure_detail=f"failure {index}")
            db.commit()
        degraded = checkout_notification_health(db)
        assert degraded.health == "DEGRADED"
        assert degraded.consecutive_failures == 3

        record_checkout_notification_run(
            db, result=CheckoutNotificationResult(examined=4, created=2)
        )
        db.commit()
        healthy = checkout_notification_health(db)
        assert healthy.health == "HEALTHY"
        assert healthy.consecutive_failures == 0
        assert healthy.last_examined == 4
        assert healthy.last_created == 2
        assert healthy.last_success_at is not None


def test_checkout_expiry_notification_is_deduplicated_without_extending_lease() -> None:
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=30)
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        item = Item(
            part_number=f"NOTIFY-{uuid.uuid4().hex}",
            name="Notification test",
            part_type="PART",
            created_by=owner.id,
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system="FreeCAD",
            native_format="FCStd",
            metadata_json={},
            state="READY",
            created_by=owner.id,
        )
        db.add(revision)
        db.flush()
        checkout = Checkout(
            part_id=item.id,
            revision_id=revision.id,
            owner_id=owner.id,
            root_revision_id=revision.id,
            expires_at=expires_at,
        )
        db.add(checkout)
        db.commit()
        checkout_id = checkout.id

        first = create_checkout_expiry_notifications(db, warning_seconds=3600, now=now)
        db.commit()
        second = create_checkout_expiry_notifications(db, warning_seconds=3600, now=now)
        db.commit()

        assert first.created == 1
        assert second.created == 0
        assert db.get(Checkout, checkout_id).expires_at == expires_at
        notification_rows = db.scalars(
            select(UserNotification).where(UserNotification.entity_id == revision.id)
        )
        assert len(list(notification_rows)) == 1

    response = client.get("/api/v1/me/notifications?unread_only=true", headers=AUTH)
    assert response.status_code == 200
    row = next(
        entry for entry in response.json() if entry["details"]["checkout_id"] == str(checkout_id)
    )
    assert row["read_at"] is None
    unread_before = client.get("/api/v1/me/notifications/unread-count", headers=AUTH)
    assert unread_before.status_code == 200
    assert unread_before.json()["unread"] >= 1
    marked = client.post(f"/api/v1/me/notifications/{row['id']}/read", headers=AUTH)
    assert marked.status_code == 200
    assert marked.json()["read_at"] is not None
    unread_after = client.get("/api/v1/me/notifications/unread-count", headers=AUTH)
    assert unread_after.json()["unread"] == unread_before.json()["unread"] - 1


def test_user_cannot_read_another_users_notification() -> None:
    with SessionLocal() as db:
        other = User(
            external_subject=f"notification-owner-{uuid.uuid4().hex}",
            display_name="Other Engineer",
            role="engineer",
            is_active=True,
        )
        db.add(other)
        db.flush()
        row = UserNotification(
            user_id=other.id,
            kind="CHECKOUT_EXPIRING",
            dedupe_key=f"test:{uuid.uuid4()}",
            title="Private warning",
            message="Private",
            entity_type="revision",
            details_json={},
        )
        db.add(row)
        db.commit()
        notification_id = row.id

    assert (
        client.post(f"/api/v1/me/notifications/{notification_id}/read", headers=AUTH).status_code
        == 404
    )


def test_notification_page_finds_old_unread_records_and_clamps_page():
    tag = uuid.uuid4().hex
    now = datetime.now(UTC)
    with SessionLocal() as db:
        actor = User(external_subject=f"inbox-{tag}", display_name="Inbox owner", is_active=True)
        db.add(actor)
        db.flush()
        headers = {"Authorization": "Bearer " + create_access_token(principal_for_user(actor))}
        db.add_all(
            UserNotification(
                user_id=actor.id,
                kind="CHECKOUT_EXPIRING",
                dedupe_key=f"{tag}:{n}",
                title=f"{tag} warning {n}",
                message="Reminder",
                entity_type="revision",
                created_at=now - timedelta(minutes=n),
                read_at=now if n < 101 else None,
            )
            for n in range(102)
        )
        db.commit()
    url = f"/api/v1/me/notifications/page?q={tag}"
    assert client.get(url, headers=AUTH).json()["total"] == 0
    page = client.get(url + "&state=unread", headers=headers).json()
    assert (page["total"], page["unread"]) == (102, 1)
    assert [row["title"] for row in page["rows"]] == [f"{tag} warning 101"]
    page = client.get(url + "&state=read&offset=150", headers=headers).json()
    assert page["offset"] == 100
    assert [row["title"] for row in page["rows"]] == [f"{tag} warning 100"]


def test_scheduled_runs_that_found_nothing_do_not_fill_the_audit_log() -> None:
    def record(**values):
        record_checkout_notification_run(db, **values)
        db.flush()

    def runs():
        return db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "checkout.expiry_notification_run_completed")
            .order_by(AuditLog.occurred_at)
        ).all()

    with SessionLocal() as db:
        nothing = CheckoutNotificationResult(examined=0, created=0)
        record(result=nothing, trigger="manual")
        record(result=CheckoutNotificationResult(examined=1, created=1))
        record(result=nothing)
        before = len(runs())
        for _ in range(3):
            record(result=nothing)
        assert len(runs()) == before
        assert checkout_notification_health(db).last_success_at == runs()[-1].occurred_at
        db.rollback()
