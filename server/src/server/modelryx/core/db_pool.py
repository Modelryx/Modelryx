"""Size database connection pools to the processes that share one PostgreSQL server.

Every Modelryx process opens its own SQLAlchemy pool. Fixed per-process sizes multiply with the
number of processes, so a few API processes and worker replicas could exceed PostgreSQL's
``max_connections`` (100 by default). Instead, the deployment declares a connection budget
(``MODELRYX_DATABASE_MAX_CONNECTIONS``) and how many processes share it, and each process derives
its pool from that:

* a general worker needs one connection per job, save and refresh slot, plus its heartbeat,
  maintenance and maintenance-leader lock;
* API processes split what is left of the budget evenly, capped at the request thread pool;
* tools (migrations, reconcile, restore checks) use a small fixed pool.

AI admission uses short-lived connections outside the pool (at most ``AI_ADMISSION_CONNECTIONS``
per process); they are counted in the budget too. Explicit ``MODELRYX_DATABASE_POOL_SIZE`` and
``MODELRYX_DATABASE_MAX_OVERFLOW`` still win, and the startup check warns when the resulting plan
does not fit the budget or the server.

Run ``python -m modelryx.core.db_pool`` to print the plan and compare it with the server.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import asdict, dataclass

logger = logging.getLogger("modelryx.db_pool")

# Per-process cap on concurrent AI admission connections (services/ai_capacity.py).
AI_ADMISSION_CONNECTIONS = 8
# Starlette/AnyIO's default thread pool runs 40 blocking calls at once per API process; more
# pooled connections than that cannot be used by sync request handlers.
API_THREAD_LIMIT = 40
API_MIN_CONNECTIONS = 4
# Heartbeat, maintenance and the maintenance leader's session advisory lock.
WORKER_FIXED_CONNECTIONS = 3
# Slots of a general worker that only save check-ins (services/general_worker.py).
SAVE_SLOTS = 1
WORKER_OVERFLOW = 2
TOOL_POOL_SIZE = 2
TOOL_OVERFLOW = 3
# A pool's persistent connections; the rest is overflow that closes when idle.
API_PERSISTENT_SHARE = 0.5


@dataclass(frozen=True)
class PoolSize:
    pool_size: int
    max_overflow: int
    ai_connections: int = 0

    @property
    def max_connections(self) -> int:
        """Most connections one process can hold: pool, overflow and AI admission."""
        return self.pool_size + self.max_overflow + self.ai_connections


@dataclass(frozen=True)
class PoolPlan:
    role: str
    budget: int
    api_processes: int
    general_worker_replicas: int
    api: PoolSize
    general_worker: PoolSize
    tool: PoolSize
    explicit: bool

    @property
    def this_process(self) -> PoolSize:
        return {"api": self.api, "general-worker": self.general_worker}.get(self.role, self.tool)

    @property
    def planned_total(self) -> int:
        """Connections the long-running services can hold at peak (tools not included)."""
        return (
            self.api_processes * self.api.max_connections
            + self.general_worker_replicas * self.general_worker.max_connections
        )

    @property
    def fits_budget(self) -> bool:
        return self.planned_total <= self.budget

    def describe(self) -> dict:
        data = asdict(self)
        data["planned_total"] = self.planned_total
        data["fits_budget"] = self.fits_budget
        data["this_process"] = asdict(self.this_process)
        return data


def api_process_count(settings) -> int:
    if settings.api_processes is not None:
        return settings.api_processes
    raw = os.environ.get("WEB_CONCURRENCY", "").strip()
    try:
        return max(1, int(raw)) if raw else 1
    except ValueError:
        return 1


def _ai_connections(settings, slots: int) -> int:
    if not settings.ai_provider_limits_enabled:
        return 0
    return min(AI_ADMISSION_CONNECTIONS, slots)


def general_worker_size(settings) -> PoolSize:
    slots = settings.general_worker_concurrency + settings.general_worker_refresh_concurrency
    return PoolSize(
        pool_size=slots + SAVE_SLOTS + WORKER_FIXED_CONNECTIONS,
        max_overflow=WORKER_OVERFLOW,
        ai_connections=_ai_connections(settings, slots),
    )


def api_size(settings, api_processes: int, worker: PoolSize) -> PoolSize:
    ai = _ai_connections(settings, AI_ADMISSION_CONNECTIONS)
    remaining = settings.database_max_connections - (
        settings.general_worker_replicas * worker.max_connections
    )
    share = remaining // api_processes - ai
    connections = max(API_MIN_CONNECTIONS, min(API_THREAD_LIMIT, share))
    pool_size = max(2, int(connections * API_PERSISTENT_SHARE))
    return PoolSize(pool_size=pool_size, max_overflow=connections - pool_size, ai_connections=ai)


def _override(settings, size: PoolSize) -> PoolSize:
    return PoolSize(
        pool_size=(
            settings.database_pool_size
            if settings.database_pool_size is not None
            else size.pool_size
        ),
        max_overflow=(
            settings.database_max_overflow
            if settings.database_max_overflow is not None
            else size.max_overflow
        ),
        ai_connections=size.ai_connections,
    )


def plan(settings, role: str | None = None) -> PoolPlan:
    role = role or settings.process_role
    processes = api_process_count(settings)
    worker = general_worker_size(settings)
    api = api_size(settings, processes, worker)
    explicit = settings.database_pool_size is not None or settings.database_max_overflow is not None
    if explicit:
        # Explicit values apply to every long-running service, as they did before.
        api = _override(settings, api)
        worker = _override(settings, worker)
    return PoolPlan(
        role=role,
        budget=settings.database_max_connections,
        api_processes=processes,
        general_worker_replicas=settings.general_worker_replicas,
        api=api,
        general_worker=worker,
        tool=PoolSize(TOOL_POOL_SIZE, TOOL_OVERFLOW),
        explicit=explicit,
    )


def server_limits(connection) -> dict:
    """Connection limits and current use reported by the PostgreSQL server."""
    from sqlalchemy import text

    max_connections = int(connection.scalar(text("SHOW max_connections")))
    reserved = int(connection.scalar(text("SHOW superuser_reserved_connections")))
    try:
        reserved += int(connection.scalar(text("SHOW reserved_connections")))
    except Exception:  # noqa: BLE001 - PostgreSQL < 16 has no reserved_connections
        connection.rollback()
    in_use = int(
        connection.scalar(
            text("SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'")
        )
    )
    return {
        "max_connections": max_connections,
        "reserved_connections": reserved,
        "available": max_connections - reserved,
        "in_use": in_use,
    }


def check(engine, pool_plan: PoolPlan) -> tuple[list[str], dict | None]:
    """Log the plan; return warnings when it cannot fit, and the server limits. Never raises."""
    warnings: list[str] = []
    if not pool_plan.fits_budget:
        warnings.append(
            f"planned peak of {pool_plan.planned_total} connections "
            f"({pool_plan.api_processes} API x {pool_plan.api.max_connections} + "
            f"{pool_plan.general_worker_replicas} general worker x "
            f"{pool_plan.general_worker.max_connections}) exceeds "
            f"MODELRYX_DATABASE_MAX_CONNECTIONS={pool_plan.budget}"
        )
    limits = None
    if engine.dialect.name == "postgresql":
        try:
            with engine.connect() as connection:
                limits = server_limits(connection)
        except Exception as error:  # noqa: BLE001 - a startup check must not stop startup
            logger.warning("database_pool_check_skipped error=%s", type(error).__name__)
    if limits and pool_plan.budget > limits["available"]:
        warnings.append(
            f"MODELRYX_DATABASE_MAX_CONNECTIONS={pool_plan.budget} exceeds the "
            f"{limits['available']} connections PostgreSQL allows "
            f"(max_connections={limits['max_connections']} minus "
            f"{limits['reserved_connections']} reserved)"
        )
    size = pool_plan.this_process
    logger.info(
        "database_pool role=%s pool_size=%s max_overflow=%s ai_connections=%s "
        "budget=%s planned_total=%s api_processes=%s general_worker_replicas=%s "
        "server_available=%s",
        pool_plan.role,
        size.pool_size,
        size.max_overflow,
        size.ai_connections,
        pool_plan.budget,
        pool_plan.planned_total,
        pool_plan.api_processes,
        pool_plan.general_worker_replicas,
        limits["available"] if limits else "unknown",
    )
    for warning in warnings:
        logger.warning("database_pool_over_budget %s", warning)
    return warnings, limits


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    from modelryx.core.config import get_settings

    parser = argparse.ArgumentParser(
        description="Print the database connection pool plan and compare it with the server"
    )
    parser.add_argument("--offline", action="store_true", help="do not connect to the database")
    args = parser.parse_args(argv)
    settings = get_settings()
    pool_plan = plan(settings)
    report = pool_plan.describe()
    warnings: list[str] = []
    if not args.offline:
        from modelryx.core import db

        warnings, limits = check(db.engine, pool_plan)
        report["server"] = limits or {"error": "unavailable"}
    elif not pool_plan.fits_budget:
        warnings = [f"planned peak {pool_plan.planned_total} exceeds budget {pool_plan.budget}"]
    report["warnings"] = warnings
    print(json.dumps(report, indent=2))
    return 1 if warnings else 0


if __name__ == "__main__":
    sys.exit(main())
