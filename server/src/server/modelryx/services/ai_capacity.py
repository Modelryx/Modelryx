"""Shared provider admission; prompt content and credentials never enter the ledger."""

import hashlib
import json
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import BigInteger, cast, create_engine, func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

POLICY_ACTION = "ai.capacity.policy"
POLICY_KEY = "ai.capacity.policy"
RESERVED_ACTION = "ai.provider.reserved"
COMPLETED_ACTION = "ai.provider.completed"
MUTEX = 6384591027621
MAX_SLOTS = 8
LOCAL_CONNECTIONS = threading.BoundedSemaphore(MAX_SLOTS)
REQUEST_SCOPE = ContextVar("ai_request_scope", default=None)


class CapacityPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    concurrency: int = Field(default=4, ge=1, le=MAX_SLOTS)
    actor_concurrency: int = Field(default=2, ge=1, le=MAX_SLOTS)
    daily_calls: int = Field(default=10000, ge=1, le=1000000)
    actor_daily_calls: int = Field(default=2000, ge=1, le=1000000)
    daily_input_bytes: int = Field(default=1024**3, ge=1, le=100 * 1024**3)
    actor_daily_input_bytes: int = Field(default=256 * 1024**2, ge=1, le=100 * 1024**3)
    daily_output_tokens: int = Field(default=10000000, ge=1, le=1000000000)
    actor_daily_output_tokens: int = Field(default=5000000, ge=1, le=1000000000)
    max_request_bytes: int = Field(default=256 * 1024, ge=1024, le=4 * 1024**2)
    max_response_bytes: int = Field(default=4 * 1024**2, ge=1024, le=16 * 1024**2)

    @model_validator(mode="after")
    def actor_limits_fit(self):
        for field_name in (
            "concurrency",
            "daily_calls",
            "daily_input_bytes",
            "daily_output_tokens",
        ):
            if getattr(self, "actor_" + field_name) > getattr(self, field_name):
                raise ValueError("Actor limits cannot exceed deployment limits")
        return self


@dataclass
class RequestScope:
    subject: str
    deadline: float
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    cancelled: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    calls: int = 0

    def check(self):
        if self.cancelled.is_set():
            raise HTTPException(499, "AI request cancelled")
        if time.monotonic() >= self.deadline:
            raise HTTPException(504, "AI request deadline exceeded")


def check_request():
    scope = REQUEST_SCOPE.get()
    if scope:
        scope.check()


def actor_hash(subject):
    return hashlib.sha256(("ai-actor:" + subject).encode()).hexdigest()


def slot_key(scope, slot):
    return int.from_bytes(
        hashlib.sha256(f"ai-slot:{scope}:{slot}".encode()).digest()[:8], "big", signed=True
    )


@lru_cache(maxsize=4)
def capacity_engine(database_url):
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    # Admission must not wait for a connection held by its source transaction.
    return create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 3})


def ledger_values(action, entity_id, details, request_id="system", actor_id=None):
    return dict(
        id=uuid.uuid4(),
        actor_id=actor_id,
        action=action,
        entity_type="ai_capacity",
        entity_id=entity_id,
        details_json=details,
        request_id=request_id,
        occurred_at=func.now(),
    )


def admission_mutex(connection):
    connection.execute(text("SET LOCAL statement_timeout = '3000ms'"))
    if not connection.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": MUTEX}):
        raise HTTPException(
            429, "AI admission is busy; retry shortly", headers={"Retry-After": "1"}
        )


def read_policy(connection):
    from modelryx.models import ApplicationSetting

    value = connection.scalar(
        select(ApplicationSetting.value).where(ApplicationSetting.key == POLICY_KEY)
    )
    try:
        return json.loads(value) if value is not None else None
    except (ValueError, TypeError):
        raise HTTPException(503, "The shared AI capacity policy is invalid") from None


def ensure_policy(connection):
    value = read_policy(connection)
    if value is None:
        # The fixed v1 default is shared by all replicas, not copied from
        # per-process environment variables. Administrator changes persist below.
        value = {"version": 1, "policy": CapacityPolicy().model_dump()}
    try:
        return CapacityPolicy.model_validate(value["policy"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(503, "The shared AI capacity policy is invalid") from None


def usage_today(connection, actor=None):
    from modelryx.models import AuditLog

    filters = [
        AuditLog.action == RESERVED_ACTION,
        AuditLog.occurred_at
        >= text("(date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')"),
    ]
    if actor:
        filters.append(AuditLog.details_json["actor"].astext == actor)
    row = connection.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(cast(AuditLog.details_json["input_bytes"].astext, BigInteger)), 0
            ),
            func.coalesce(
                func.sum(cast(AuditLog.details_json["output_tokens"].astext, BigInteger)), 0
            ),
        ).where(*filters)
    ).one()
    return {"calls": row[0], "input_bytes": int(row[1]), "output_tokens": int(row[2])}


def take_slot(connection, scope, count, locks):
    for slot in range(count):
        key = slot_key(scope, slot)
        if connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
            locks.append(key)
            return
    raise HTTPException(429, "AI capacity is occupied; retry shortly", headers={"Retry-After": "5"})


def release_slots(connection, locks):
    try:
        if connection.in_transaction():
            connection.rollback()
        for key in reversed(locks):
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
        connection.commit()
    except SQLAlchemyError:
        connection.invalidate()  # Never return a session carrying locks to a pool.


def check_budget(policy, usage, input_bytes, output_tokens, prefix=""):
    values = {"calls": 1, "input_bytes": input_bytes, "output_tokens": output_tokens}
    for name, value in values.items():
        if usage[name] + value > getattr(policy, prefix + "daily_" + name):
            raise HTTPException(
                429, "AI daily request budget is exhausted", headers={"Retry-After": "3600"}
            )


USAGE_FIELDS = {
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "promptTokenCount",
    "candidatesTokenCount",
    "totalTokenCount",
    "thoughtsTokenCount",
    "cachedContentTokenCount",
    "toolUsePromptTokenCount",
}


@dataclass
class Reservation:
    max_response_bytes: int
    usage: dict = field(default_factory=dict)
    outcome: str = "failed"

    def report(self, response):
        self.outcome = "completed"
        for group in (response.get("usage"), response.get("usageMetadata")):
            if isinstance(group, dict):
                self.usage.update(
                    {
                        key: value
                        for key, value in group.items()
                        if key in USAGE_FIELDS and type(value) is int and 0 <= value < 2**63
                    }
                )


@contextmanager
def provider_admission(settings, input_bytes, output_tokens, kind):
    check_request()
    scope = REQUEST_SCOPE.get()
    if scope:
        with scope.lock:
            scope.calls += 1
            if scope.calls > settings.ai_provider_max_calls_per_request:
                raise HTTPException(429, "AI call limit reached for this request")
    if not settings.ai_provider_limits_enabled:
        yield Reservation(CapacityPolicy().max_response_bytes)
        return
    if not LOCAL_CONNECTIONS.acquire(blocking=False):
        raise HTTPException(429, "AI admission is busy", headers={"Retry-After": "1"})
    locks = []
    connection = None
    try:
        from modelryx.models import AuditLog

        connection = capacity_engine(settings.database_url).connect()
        reservation_id = uuid.uuid4()
        started = time.monotonic()
        actor = actor_hash(scope.subject if scope else "system")
        with connection.begin():
            admission_mutex(connection)
            policy = ensure_policy(connection)
            if input_bytes > policy.max_request_bytes:
                raise HTTPException(413, "AI provider payload exceeds the configured byte limit")
            check_budget(policy, usage_today(connection), input_bytes, output_tokens)
            check_budget(
                policy, usage_today(connection, actor), input_bytes, output_tokens, "actor_"
            )
            take_slot(connection, "global", policy.concurrency, locks)
            take_slot(connection, actor, policy.actor_concurrency, locks)
            connection.execute(
                insert(AuditLog).values(
                    **ledger_values(
                        RESERVED_ACTION,
                        reservation_id,
                        {
                            "actor": actor,
                            "input_bytes": input_bytes,
                            "output_tokens": output_tokens,
                            "kind": kind,
                        },
                        scope.id if scope else "system",
                    )
                )
            )
        reservation = Reservation(policy.max_response_bytes)
        try:
            check_request()
            yield reservation
        finally:
            # Retain reservations on failure: a timed-out request may still be billed.
            # Reported usage is separate from the conservative admission quota.
            if not connection.invalidated:
                try:
                    if connection.in_transaction():
                        connection.rollback()
                    with connection.begin():
                        connection.execute(text("SET LOCAL statement_timeout = '3000ms'"))
                        connection.execute(
                            insert(AuditLog).values(
                                **ledger_values(
                                    COMPLETED_ACTION,
                                    reservation_id,
                                    {
                                        "outcome": reservation.outcome,
                                        "duration_ms": int((time.monotonic() - started) * 1000),
                                        "usage": reservation.usage,
                                    },
                                    scope.id if scope else "system",
                                )
                            )
                        )
                except SQLAlchemyError:
                    connection.invalidate()
    except SQLAlchemyError:
        raise HTTPException(
            503,
            "AI admission storage is unavailable; provider call denied",
            headers={"Retry-After": "5"},
        ) from None
    finally:
        if connection is not None:
            release_slots(connection, locks)
            connection.close()
        LOCAL_CONNECTIONS.release()


def capacity_status(settings):
    with capacity_engine(settings.database_url).connect() as connection:
        with connection.begin():
            admission_mutex(connection)
            policy = ensure_policy(connection)
            usage = usage_today(connection)
    return {
        "enabled": settings.ai_provider_limits_enabled,
        "policy": policy.model_dump(),
        "reserved_today": usage,
        "window": "UTC calendar day",
    }


def update_policy(settings, policy, actor_id):
    from modelryx.models import ApplicationSetting, AuditLog

    locks = []
    with capacity_engine(settings.database_url).connect() as connection:
        try:
            with connection.begin():
                admission_mutex(connection)
                # Capacity changes wait for a clean boundary; decreasing a limit
                # cannot strand running calls outside the new slot range.
                for slot in range(MAX_SLOTS):
                    key = slot_key("global", slot)
                    if not connection.scalar(
                        text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
                    ):
                        raise HTTPException(
                            409, "Wait for active provider calls before changing capacity"
                        )
                    locks.append(key)
                try:
                    previous = read_policy(connection)
                except HTTPException:
                    previous = None
                version = previous.get("version", 0) if isinstance(previous, dict) else 0
                if type(version) is not int or not 0 <= version < 2**63 - 1:
                    version = 0
                value = {
                    "version": version + 1,
                    "policy": policy.model_dump(),
                }
                statement = pg_insert(ApplicationSetting).values(
                    key=POLICY_KEY,
                    value=json.dumps(value),
                    updated_by=actor_id,
                    updated_at=func.now(),
                )
                connection.execute(
                    statement.on_conflict_do_update(
                        index_elements=[ApplicationSetting.key],
                        set_={
                            "value": statement.excluded.value,
                            "updated_by": actor_id,
                            "updated_at": func.now(),
                        },
                    )
                )
                connection.execute(
                    insert(AuditLog).values(
                        **ledger_values(
                            POLICY_ACTION,
                            uuid.uuid4(),
                            value,
                            actor_id=actor_id,
                        )
                    )
                )
        finally:
            release_slots(connection, locks)
