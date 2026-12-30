"""Database pools are sized from the deployment's connection budget (review finding M6)."""

import logging

import pytest
from modelryx.core import db, db_pool
from modelryx.core.config import Settings, get_settings
from sqlalchemy import create_engine, text


def settings(**changes):
    base = {
        "database_pool_size": None,
        "database_max_overflow": None,
        "database_max_connections": 80,
        "api_processes": None,
        "general_worker_replicas": 1,
        "general_worker_concurrency": 2,
        "general_worker_refresh_concurrency": 1,
        "ai_provider_limits_enabled": True,
        "process_role": "api",
    }
    base.update(changes)
    return get_settings().model_copy(update=base)


@pytest.fixture(autouse=True)
def no_web_concurrency(monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)


def test_default_plan_fits_postgres_default_with_headroom():
    plan = db_pool.plan(settings())
    assert (plan.api.pool_size, plan.api.max_overflow, plan.api.ai_connections) == (20, 20, 8)
    # Two job slots, a save slot, a refresh slot, heartbeat, maintenance and the leader lock.
    assert (plan.general_worker.pool_size, plan.general_worker.max_overflow) == (7, 2)
    assert plan.planned_total == 60
    assert plan.fits_budget
    assert plan.this_process == plan.api


def test_api_processes_split_the_budget():
    for processes in (2, 3, 4):
        plan = db_pool.plan(settings(api_processes=processes))
        assert plan.fits_budget, plan.describe()
        assert plan.api.max_connections <= 80 // processes
    four = db_pool.plan(settings(api_processes=4))
    assert four.api.pool_size + four.api.max_overflow == 9


def test_api_process_count_defaults_to_web_concurrency(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    assert db_pool.plan(settings()).api_processes == 3
    assert db_pool.plan(settings(api_processes=2)).api_processes == 2
    monkeypatch.setenv("WEB_CONCURRENCY", "not-a-number")
    assert db_pool.plan(settings()).api_processes == 1


def test_api_pool_is_capped_at_the_request_thread_pool():
    plan = db_pool.plan(settings(database_max_connections=1000))
    assert plan.api.pool_size + plan.api.max_overflow == db_pool.API_THREAD_LIMIT


def test_worker_pool_follows_its_slots_and_replicas():
    plan = db_pool.plan(
        settings(
            general_worker_concurrency=6,
            general_worker_refresh_concurrency=2,
            general_worker_replicas=3,
        )
    )
    assert plan.general_worker.pool_size == (
        6 + 2 + db_pool.SAVE_SLOTS + db_pool.WORKER_FIXED_CONNECTIONS
    )
    assert plan.general_worker.ai_connections == 8
    assert plan.planned_total == plan.api.max_connections + 3 * plan.general_worker.max_connections
    assert plan.fits_budget
    worker_plan = db_pool.plan(settings(process_role="general-worker"))
    assert worker_plan.this_process == worker_plan.general_worker


def test_ai_admission_connections_are_not_counted_when_limits_are_off():
    plan = db_pool.plan(settings(ai_provider_limits_enabled=False))
    assert plan.api.ai_connections == 0
    assert plan.general_worker.ai_connections == 0


def test_overcommitted_deployment_is_flagged():
    plan = db_pool.plan(settings(api_processes=8))
    assert plan.api.pool_size + plan.api.max_overflow == db_pool.API_MIN_CONNECTIONS
    assert not plan.fits_budget


def test_explicit_pool_settings_still_win():
    plan = db_pool.plan(settings(database_pool_size=5, database_max_overflow=0))
    assert plan.explicit
    assert (plan.api.pool_size, plan.api.max_overflow) == (5, 0)
    assert (plan.general_worker.pool_size, plan.general_worker.max_overflow) == (5, 0)
    only_size = db_pool.plan(settings(database_pool_size=7))
    assert (only_size.api.pool_size, only_size.api.max_overflow) == (7, 20)


def test_blank_environment_values_mean_derive(monkeypatch):
    monkeypatch.setenv("MODELRYX_DATABASE_POOL_SIZE", "")
    monkeypatch.setenv("MODELRYX_DATABASE_MAX_OVERFLOW", " ")
    monkeypatch.setenv("MODELRYX_API_PROCESSES", "")
    loaded = Settings()
    assert loaded.database_pool_size is None
    assert loaded.database_max_overflow is None
    assert loaded.api_processes is None


def test_check_reads_server_limits_and_warns(caplog):
    caplog.set_level(logging.INFO, logger="modelryx.db_pool")
    warnings, limits = db_pool.check(db.engine, db_pool.plan(settings()))
    assert warnings == []
    assert limits["available"] == limits["max_connections"] - limits["reserved_connections"]
    assert limits["in_use"] >= 1
    assert "database_pool role=api pool_size=20" in caplog.text

    warnings, _ = db_pool.check(
        db.engine, db_pool.plan(settings(database_max_connections=10_000, api_processes=1))
    )
    assert any("exceeds the" in warning for warning in warnings)
    warnings, _ = db_pool.check(db.engine, db_pool.plan(settings(api_processes=8)))
    assert any("exceeds MODELRYX_DATABASE_MAX_CONNECTIONS=80" in w for w in warnings)


def test_check_never_raises_when_the_database_is_unreachable(caplog):
    unreachable = create_engine(
        "postgresql+psycopg://nobody:nothing@127.0.0.1:1/none",
        connect_args={"connect_timeout": 1},
    )
    warnings, limits = db_pool.check(unreachable, db_pool.plan(settings()))
    assert limits is None
    assert warnings == []
    assert "database_pool_check_skipped" in caplog.text


def test_entry_point_resizes_the_pool_and_rebinds_sessions():
    original = db.engine
    try:
        worker_engine = db.configure_process_role("general-worker")
        assert db.engine is worker_engine is not original
        expected = db_pool.plan(get_settings(), "general-worker").general_worker
        assert worker_engine.pool.size() == expected.pool_size
        with db.SessionLocal() as session:
            assert session.get_bind() is worker_engine
            assert session.scalar(text("SELECT 1")) == 1
        # Same size again is a no-op.
        assert db.configure_process_role("general-worker") is worker_engine
    finally:
        db.configure_process_role("api")
    assert db.engine.pool.size() == db_pool.plan(get_settings(), "api").api.pool_size
    with db.SessionLocal() as session:
        assert session.get_bind() is db.engine


def test_ai_admission_cap_matches_the_budgeted_connections():
    from modelryx.services import ai_capacity

    assert ai_capacity.LOCAL_CONNECTIONS._initial_value == db_pool.AI_ADMISSION_CONNECTIONS
