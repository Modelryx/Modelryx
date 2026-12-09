"""Create or upgrade the Modelryx PostgreSQL schema with Alembic migrations.

Run ``python -m modelryx.migrate`` before starting the API and workers (Docker Compose does this
in the one-shot ``initialize-db`` service). The command:

* creates the full schema in an empty database by running every migration;
* upgrades a migrated database to the newest revision shipped with this release;
* adopts an installation created by the pre-migration initializer when it matches the baseline
  schema exactly, by stamping it with the baseline revision before upgrading;
* verifies that the resulting schema matches the application models.

All of this happens in one transaction under a PostgreSQL advisory lock, so concurrent runs are
serialized and a failed migration or verification leaves the database unchanged.
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass
from functools import lru_cache

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, inspect, text
from sqlalchemy.engine import Engine

import modelryx.models  # noqa: F401  (registers every table and index on Base.metadata)
from modelryx.core.db import Base, engine
from modelryx.migrations import VERSION_TABLE, include_name
from modelryx.migrations.baseline import (
    BASELINE_FINGERPRINT,
    BASELINE_REVISION,
    BASELINE_TABLES,
)

LOGGER = logging.getLogger(__name__)
# Shared with the pre-migration initializer so old and new commands never run concurrently.
MIGRATION_LOCK = 72895643680769
SCRIPT_LOCATION = "modelryx:migrations"


@dataclass(frozen=True)
class MigrationResult:
    previous_revision: str | None
    current_revision: str | None
    created: bool
    adopted: bool

    @property
    def changed(self) -> bool:
        return self.created or self.adopted or self.previous_revision != self.current_revision


def alembic_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", SCRIPT_LOCATION)
    if connection is not None:
        config.attributes["connection"] = connection
    return config


@lru_cache(maxsize=1)
def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise RuntimeError("No Modelryx migrations are installed.")
    return head


def _migration_context(connection: Connection, **opts) -> MigrationContext:
    schema = connection.execute(text("SELECT current_schema()")).scalar_one()
    return MigrationContext.configure(connection, opts={"version_table_schema": schema, **opts})


def current_revision(connection: Connection) -> str | None:
    return _migration_context(connection).get_current_revision()


def schema_differences(connection: Connection) -> list:
    """Return Alembic's differences between the live schema and the application models."""
    return compare_metadata(
        _migration_context(connection, compare_type=True, include_name=include_name), Base.metadata
    )


def _table_names(connection: Connection) -> set[str]:
    schema = connection.execute(text("SELECT current_schema()")).scalar_one()
    return set(inspect(connection).get_table_names(schema=schema))


def _adopt_pre_migration_install(connection: Connection, tables: set[str]) -> None:
    if "database_schema" not in tables:
        raise RuntimeError(
            "Database is not empty and is not a recognized Modelryx installation. "
            "Use an empty database; existing data is never modified or reset automatically."
        )
    fingerprint = connection.execute(
        text("SELECT fingerprint FROM database_schema WHERE id = 1")
    ).scalar_one_or_none()
    if fingerprint != BASELINE_FINGERPRINT or tables != BASELINE_TABLES:
        raise RuntimeError(
            "This Modelryx database predates schema migrations and does not match the baseline "
            "schema, so it cannot be adopted automatically. Databases from before engineering "
            "change management must first be brought to the baseline with an earlier release "
            "that still ships `python -m modelryx.upgrade_change_management`. See "
            "docs/operations/database-migrations.md."
        )
    LOGGER.info("Adopting existing installation at baseline revision %s.", BASELINE_REVISION)
    command.stamp(alembic_config(connection), BASELINE_REVISION)


def migrate_database(database_engine: Engine = engine, revision: str = "head") -> MigrationResult:
    """Bring the database to ``revision`` and verify it against the models when at head."""
    if database_engine.dialect.name != "postgresql":
        raise RuntimeError("Modelryx migrations require PostgreSQL with pgvector.")

    with database_engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
        tables = _table_names(connection)
        previous = current_revision(connection) if VERSION_TABLE in tables else None
        application_tables = tables - {VERSION_TABLE}
        created = previous is None and not application_tables
        adopted = False
        if previous is None and application_tables:
            _adopt_pre_migration_install(connection, application_tables)
            adopted = True

        command.upgrade(alembic_config(connection), revision)
        current = current_revision(connection)

        if current == head_revision():
            differences = schema_differences(connection)
            if differences:
                # Raising rolls back every change made in this transaction.
                raise RuntimeError(
                    "Database schema does not match the application models after migration. "
                    "Add a migration for model changes (see docs/development/database-migrations"
                    f".md). Differences: {differences!r}"
                )
    return MigrationResult(
        previous_revision=previous, current_revision=current, created=created, adopted=adopted
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="Report the installed and newest revisions without changing the database.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # Keep revision progress; hide comparison chatter from the post-migration verification.
    for noisy in ("alembic.autogenerate", "alembic.ddl.postgresql"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.check:
        with engine.connect() as connection:
            installed = (
                current_revision(connection) if VERSION_TABLE in _table_names(connection) else None
            )
        LOGGER.info("Installed revision: %s; newest revision: %s", installed, head_revision())
        if installed != head_revision():
            raise SystemExit(1)
        return

    result = migrate_database()
    if result.created:
        LOGGER.info("Database created at revision %s.", result.current_revision)
    elif result.adopted:
        LOGGER.info("Existing installation adopted; now at revision %s.", result.current_revision)
    elif result.changed:
        LOGGER.info(
            "Database upgraded from %s to %s.", result.previous_revision, result.current_revision
        )
    else:
        LOGGER.info("Database schema is current (revision %s).", result.current_revision)


if __name__ == "__main__":
    main()
