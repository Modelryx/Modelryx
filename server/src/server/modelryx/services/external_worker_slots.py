"""Limit how many jobs Modelryx sends to one external CAD worker at a time (IV-07).

A worker advertises ``maxConcurrentJobs`` (the Inventor worker runs one native job at a time).
Every general-worker slot and replica takes a slot for a worker URL before it uploads a job,
using a PostgreSQL session advisory lock per (URL, slot). The lock lives on its own connection,
outside the process's connection pool, so it never uses a job slot's pooled connection. If the
process dies, PostgreSQL closes the connection and the slot is free again.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from modelryx.core.config import get_settings

EXTERNAL_WORKER_SLOT_NAMESPACE = 0x4D52_5753  # "MRWS"
MAX_ADVERTISED_SLOTS = 64


class ExternalWorkerBusy(RuntimeError):
    """Every slot of the external worker is taken; the job should wait, not fail."""


def advertised_slot_limit(capabilities: object) -> int | None:
    """The worker's ``maxConcurrentJobs``, or None (no limit) when it is absent or invalid."""
    if not isinstance(capabilities, dict):
        return None
    value = capabilities.get("maxConcurrentJobs")
    if type(value) is not int or not 1 <= value <= MAX_ADVERTISED_SLOTS:
        return None
    return value


@lru_cache(maxsize=1)
def _slot_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    return create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")


def _slot_key(worker_url: str, slot: int) -> str:
    return f"{worker_url.rstrip('/').casefold()}#{slot}"


def occupied_slots(db: Session, urls: set[str]) -> dict[str, int]:
    """Observe reservations across replicas without acquiring or probing any slot."""
    if not urls:
        return {}
    # pg_locks represents the signed hashtext result as an unsigned oid.
    # Only two-key advisory locks in this database and our namespace are slots.
    statement = text("""
        WITH held AS (
            SELECT objid::bigint AS key
            FROM pg_catalog.pg_locks
            WHERE locktype = 'advisory' AND granted AND objsubid = 2
              AND classid = :namespace
              AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
        )
        SELECT url, count(*)
        FROM unnest(CAST(:urls AS text[])) AS endpoints(url)
        CROSS JOIN generate_series(0, :max_slot) AS slots(slot)
        JOIN held ON held.key = (hashtext(url || '#' || slot::text)::bigint & 4294967295)
        GROUP BY url
    """)
    keys = {url.rstrip("/").casefold() for url in urls}
    counts = dict(
        db.execute(
            statement,
            {
                "urls": sorted(keys),
                "namespace": EXTERNAL_WORKER_SLOT_NAMESPACE,
                "max_slot": MAX_ADVERTISED_SLOTS - 1,
            },
        ).all()
    )
    return {url: counts.get(url.rstrip("/").casefold(), 0) for url in urls}


@contextmanager
def external_worker_slot(worker_url: str, limit: int | None) -> Iterator[int | None]:
    """Hold one of ``limit`` slots for ``worker_url`` while the block runs.

    Yields the slot number, or None when the worker sets no limit. Raises
    ``ExternalWorkerBusy`` at once when every slot is taken.
    """
    if limit is None:
        yield None
        return
    engine = _slot_engine(get_settings().database_url)
    connection = engine.connect()
    held: int | None = None
    try:
        for slot in range(limit):
            key = func.hashtext(_slot_key(worker_url, slot))
            if connection.scalar(
                select(func.pg_try_advisory_lock(EXTERNAL_WORKER_SLOT_NAMESPACE, key))
            ):
                held = slot
                break
        if held is None:
            raise ExternalWorkerBusy(
                f"All {limit} job slot(s) of the external CAD worker are in use"
            )
        yield held
    finally:
        try:
            if held is not None:
                connection.scalar(
                    select(
                        func.pg_advisory_unlock(
                            EXTERNAL_WORKER_SLOT_NAMESPACE,
                            func.hashtext(_slot_key(worker_url, held)),
                        )
                    )
                )
        finally:
            connection.close()
