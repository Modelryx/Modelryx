import sys
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, UserNotification
from modelryx.services import backup_status as backups
from sqlalchemy import delete, func, select

client = TestClient(app)
NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


@pytest.fixture
def db():
    def clear(session):
        session.execute(delete(AuditLog).where(AuditLog.entity_type == backups.ENTITY_TYPE))
        session.execute(delete(UserNotification).where(UserNotification.kind.like("BACKUP_%")))
        session.commit()

    with SessionLocal() as session:
        clear(session)
        yield session
        session.rollback()
        clear(session)


def report(db, outcome, *, hours_ago, **values):
    backups.record_backup_report(db, backups.BackupReport(outcome=outcome, **values))
    db.flush()
    newest = db.scalar(
        select(AuditLog)
        .where(AuditLog.entity_type == backups.ENTITY_TYPE)
        .order_by(AuditLog.occurred_at.desc())
        .limit(1)
    )
    newest.occurred_at = NOW - timedelta(hours=hours_ago)
    db.flush()


def test_nothing_is_wrong_until_backups_are_scheduled(db) -> None:
    assert backups.backup_status(db, NOW).health == "NOT_SET_UP"
    assert backups.notify_backup_problem(db, NOW) == 0


def test_a_completed_run_is_healthy_until_the_next_one_is_late(db) -> None:
    report(db, "completed", hours_ago=30, size_bytes=1000, copied="encrypted")
    status = backups.backup_status(db, NOW)
    assert (status.health, status.size_bytes, status.copied) == ("HEALTHY", 1000, "encrypted")

    later = NOW + timedelta(hours=7)
    assert backups.backup_status(db, later).health == "OVERDUE"
    assert backups.notify_backup_problem(db, later) > 0
    db.flush()
    assert backups.notify_backup_problem(db, later + timedelta(hours=1)) == 0
    assert backups.notify_backup_problem(db, later + timedelta(days=1)) > 0


def test_a_failed_run_is_reported_once_with_its_reason(db) -> None:
    report(db, "completed", hours_ago=25, size_bytes=1000)
    report(db, "failed", hours_ago=1, detail="The copy folder is missing")
    status = backups.backup_status(db, NOW)
    assert (status.health, status.detail) == ("FAILED", "The copy folder is missing")
    assert status.last_success_at == NOW - timedelta(hours=25)
    assert backups.notify_backup_problem(db, NOW) > 0
    db.flush()
    assert backups.notify_backup_problem(db, NOW) == 0
    messages = set(
        db.scalars(select(UserNotification.message).where(UserNotification.kind == "BACKUP_FAILED"))
    )
    assert messages == {"The copy folder is missing"}


def test_removing_the_schedule_ends_the_warnings(db) -> None:
    report(db, "failed", hours_ago=100)
    report(db, "stopped", hours_ago=99)
    assert backups.backup_status(db, NOW).health == "NOT_SET_UP"
    assert backups.notify_backup_problem(db, NOW) == 0


def test_the_command_records_a_failure_that_operations_shows(db, monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["backup_status", '{"outcome": "failed", "detail": "Full"}'])
    backups.main()
    body = client.get("/api/v1/operations/status", headers=AUTH).json()
    assert body["status"] == "attention"
    assert body["backup"]["health"] == "FAILED"
    assert body["backup"]["detail"] == "Full"
    assert db.scalar(
        select(func.count())
        .select_from(UserNotification)
        .where(UserNotification.kind == "BACKUP_FAILED")
    )
