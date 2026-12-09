from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import QueuePool

from modelryx.core import db_pool
from modelryx.core.config import get_settings


class Base(DeclarativeBase):
    pass


def _get_engine(role: str | None = None) -> Engine:
    settings = get_settings()
    database_url = make_url(settings.database_url)
    if database_url.drivername in {"postgres", "postgresql"}:
        database_url = database_url.set(drivername="postgresql+psycopg")

    # Pool size comes from the deployment's connection budget; see core/db_pool.py.
    size = db_pool.plan(settings, role).this_process
    return create_engine(
        database_url,
        poolclass=QueuePool,
        pool_size=size.pool_size,
        max_overflow=size.max_overflow,
        pool_timeout=settings.database_pool_timeout,
        pool_recycle=settings.database_pool_recycle,
        pool_pre_ping=True,
    )


process_role = get_settings().process_role
engine = _get_engine(process_role)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

from modelryx.knowledge.events import install_refresh_events  # noqa: E402

install_refresh_events(SessionLocal)


def configure_process_role(role: str) -> Engine:
    """Resize this process's pool for ``role`` (an entry point calls this before using the DB).

    ``SessionLocal`` is rebound, so sessions opened afterwards use the new pool. Modules that
    imported ``engine`` by name keep the old object; use ``modelryx.core.db.engine`` instead.
    """
    global engine, process_role
    settings = get_settings()
    unchanged = (
        db_pool.plan(settings, role).this_process
        == db_pool.plan(settings, process_role).this_process
    )
    process_role = role
    if unchanged:
        return engine
    previous = engine
    engine = _get_engine(role)
    SessionLocal.configure(bind=engine)
    previous.dispose()
    return engine


def check_pool() -> list[str]:
    """Log this process's pool plan and warn if it does not fit; never raises."""
    warnings, _ = db_pool.check(engine, db_pool.plan(get_settings(), process_role))
    return warnings


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session
