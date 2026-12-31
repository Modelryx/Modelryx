"""What scripts/modelryx_backup.py reports about its scheduled runs, kept in the audit log.

The script runs on the host. After each scheduled run it calls, in the API container::

    python -m modelryx.services.backup_status '{"outcome": "completed", ...}'

Administrators see the result under Operations, and get a notification when a run failed or when
no run was reported for too long. See docs/operations/backup-and-restore.md.
"""

import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.roles import holds_permission_condition
from modelryx.models import AuditLog, User, UserNotification
from modelryx.services.notifications import add_notification

ENTITY_TYPE = "backup"
COMPLETED = "backup.completed"
FAILED = "backup.failed"
STOPPED = "backup.schedule_stopped"
ACTIONS = {"completed": COMPLETED, "failed": FAILED, "stopped": STOPPED}
# A computer that was off for a night catches up when it starts, so half an interval is not late.
OVERDUE_FACTOR = 1.5


class BackupReport(BaseModel):
    """One scheduled run. ``stopped`` says that no further runs are planned."""

    outcome: Literal["completed", "failed", "stopped"]
    detail: str = Field(default="", max_length=1000)
    backup: str | None = Field(default=None, max_length=100)
    size_bytes: int | None = Field(default=None, ge=0)
    copied: Literal["encrypted", "plain"] | None = None
    last_drill_at: datetime | None = None
    interval_hours: float = Field(default=24, gt=0, le=24 * 31)


class BackupStatus(BaseModel):
    health: Literal["NOT_SET_UP", "HEALTHY", "FAILED", "OVERDUE"]
    detail: str = ""
    last_run_at: datetime | None = None
    last_success_at: datetime | None = None
    size_bytes: int | None = None
    copied: Literal["encrypted", "plain"] | None = None
    last_drill_at: datetime | None = None


def record_backup_report(db: Session, report: BackupReport) -> None:
    db.add(
        AuditLog(
            actor_id=None,
            action=ACTIONS[report.outcome],
            entity_type=ENTITY_TYPE,
            entity_id=None,
            request_id=f"backup:{uuid.uuid4()}",
            details_json=report.model_dump(mode="json", exclude={"outcome"}),
        )
    )


def _latest(db: Session, *actions: str) -> AuditLog | None:
    return db.scalar(
        select(AuditLog)
        .where(AuditLog.action.in_(actions))
        .order_by(AuditLog.occurred_at.desc())
        .limit(1)
    )


def backup_status(db: Session, now: datetime | None = None) -> BackupStatus:
    latest = _latest(db, COMPLETED, FAILED, STOPPED)
    if latest is None or latest.action == STOPPED:
        return BackupStatus(health="NOT_SET_UP")
    success = latest if latest.action == COMPLETED else _latest(db, COMPLETED)
    details = success.details_json if success else {}
    interval = timedelta(hours=float(latest.details_json.get("interval_hours", 24)))
    if (now or datetime.now(UTC)) - latest.occurred_at > interval * OVERDUE_FACTOR:
        health = "OVERDUE"
    else:
        health = "HEALTHY" if latest.action == COMPLETED else "FAILED"
    return BackupStatus(
        health=health,
        detail=latest.details_json.get("detail", "") if latest.action == FAILED else "",
        last_run_at=latest.occurred_at,
        last_success_at=success.occurred_at if success else None,
        size_bytes=details.get("size_bytes"),
        copied=details.get("copied"),
        last_drill_at=latest.details_json.get("last_drill_at"),
    )


def notify_backup_problem(db: Session, now: datetime | None = None) -> int:
    """Tell administrators about a failed run once, and about a missing run once a day."""
    current = now or datetime.now(UTC)
    status = backup_status(db, current)
    if status.health == "FAILED":
        key = f"backup-failed:{status.last_run_at.isoformat()}"
        title = "The backup failed"
        message = status.detail or "See backup.log in the backup folder on the server."
    elif status.health == "OVERDUE":
        key = f"backup-overdue:{current.date().isoformat()}"
        title = "No backup has run lately"
        message = (
            f"The last scheduled backup ran on {status.last_run_at:%Y-%m-%d}. "
            "Check that the server is on at the planned time, and that its scheduled task exists."
        )
    else:
        return 0
    administrators = db.scalars(
        select(User.id).where(
            User.is_active.is_(True), holds_permission_condition("system.administer")
        )
    ).all()
    keys = {f"{key}:{user_id}": user_id for user_id in administrators}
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
                    kind=f"BACKUP_{status.health}",
                    dedupe_key=dedupe_key,
                    title=title,
                    message=message,
                    entity_type=ENTITY_TYPE,
                    entity_id=None,
                    details_json={},
                ),
            )
    return len(keys.keys() - known)


def main() -> None:
    from modelryx.core.db import SessionLocal

    report = BackupReport.model_validate_json(sys.argv[1])
    with SessionLocal() as db:
        record_backup_report(db, report)
        notify_backup_problem(db)
        db.commit()


if __name__ == "__main__":
    main()
