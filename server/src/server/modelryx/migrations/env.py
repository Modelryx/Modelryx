"""Alembic environment for Modelryx.

Use ``python -m modelryx.migrate`` for normal operation. It serializes concurrent runs, adopts
installations created before migrations existed, and verifies the result against the models.
The plain ``alembic`` CLI (``server/alembic.ini``) is for authoring and inspecting revisions.
"""

from alembic import context
from sqlalchemy import Connection

import modelryx.models  # noqa: F401  (registers every table and index on Base.metadata)
from modelryx.core.db import Base
from modelryx.migrations import include_name

config = context.config
target_metadata = Base.metadata


def _configure(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Keep the version table beside the application tables. Without this, Alembic would find
        # another schema's version table through the search_path (e.g. test schemas).
        version_table_schema=connection.exec_driver_sql("SELECT current_schema()").scalar_one(),
        compare_type=True,
        compare_server_default=True,
        include_name=include_name,
    )


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        # modelryx.migrate supplies a connection that already holds the advisory lock and an open
        # transaction; Alembic joins it and the caller commits or rolls back.
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()
        return

    from modelryx.core.db import engine

    with engine.connect() as connection:
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) migrations are not supported; run against a database.")
run_migrations_online()
