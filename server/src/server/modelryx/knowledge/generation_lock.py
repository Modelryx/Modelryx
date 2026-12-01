"""Coordinate index activation with application writes across API replicas."""

from sqlalchemy import text

LOCK_ID = 6857549215311


def shared_generation_lock(db):
    connection = db.connection()
    transaction = db.get_transaction()
    if db.info.get("generation_guard") is transaction:
        return
    connection.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": LOCK_ID})
    db.info["generation_guard"] = transaction


def exclusive_generation_lock(db):
    db.connection().execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_ID})
    db.info["generation_guard"] = db.get_transaction()
