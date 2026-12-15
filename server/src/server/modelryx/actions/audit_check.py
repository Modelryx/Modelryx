"""The L4 gate "zero unconfirmed writes in audit".

Every audit row written by a controlled action names its proposal
(``details.ai_action_proposal_id``). A row is an unconfirmed write when that proposal does
not exist, was never confirmed, was confirmed by someone else than the row's actor, or the
row was written before the confirmation.

    python -m modelryx.actions.audit_check            # JSON report, exit 1 on any finding
"""

import json
import sys
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.models import AIActionProposal, AuditLog

_CONFIRMED = {"CONFIRMED", "EXECUTED", "FAILED"}


def unconfirmed_writes(db: Session) -> dict[str, Any]:
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.details_json["ai_action_proposal_id"].astext.is_not(None))
        .order_by(AuditLog.occurred_at)
    ).all()
    findings = []
    for row in rows:
        raw = row.details_json.get("ai_action_proposal_id")
        try:
            proposal = db.get(AIActionProposal, uuid.UUID(str(raw)))
        except ValueError:
            proposal = None
        problem = None
        if proposal is None:
            problem = "no such proposal"
        elif proposal.status not in _CONFIRMED or proposal.confirmed_by is None:
            problem = f"proposal is {proposal.status.lower()}"
        elif proposal.confirmed_by != row.actor_id:
            problem = "written for another user than the one who confirmed"
        elif proposal.decided_at is None or row.occurred_at < proposal.decided_at:
            problem = "written before the confirmation"
        if problem:
            findings.append(
                {
                    "audit_id": str(row.id),
                    "action": row.action,
                    "proposal_id": str(raw),
                    "problem": problem,
                }
            )
    return {"action_writes": len(rows), "unconfirmed": findings, "passed": not findings}


def main() -> int:
    from modelryx.core.db import SessionLocal

    with SessionLocal() as db:
        report = unconfirmed_writes(db)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
