"""Schema fingerprinting and the legacy ``initialize_database`` entry point.

Schema creation and upgrades are handled by Alembic migrations (``python -m modelryx.migrate``).
``python -m modelryx.initialize_database`` remains as an alias for that command. The fingerprint
recorded in ``database_schema`` identifies installations created before migrations existed.
"""

import hashlib
import json
import logging

from sqlalchemy import CheckConstraint, ForeignKeyConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateIndex

import modelryx.models  # noqa: F401  (registers every table and index on Base.metadata)
from modelryx.core.db import Base, engine

LOGGER = logging.getLogger(__name__)
INITIALIZATION_LOCK = 72895643680769  # same key as modelryx.migrate.MIGRATION_LOCK


def schema_fingerprint(*, exclude_tables: frozenset[str] = frozenset()) -> str:
    """Hash declarative database rules in a process-independent order."""
    dialect = postgresql.dialect()
    tables = {}
    for name, table in sorted(Base.metadata.tables.items()):
        if name in exclude_tables:
            continue
        constraints = []
        for constraint in table.constraints:
            rule = {
                "kind": type(constraint).__name__,
                "name": constraint.name,
                "columns": [column.name for column in constraint.columns],
            }
            if isinstance(constraint, CheckConstraint):
                rule["expression"] = str(constraint.sqltext)
            if isinstance(constraint, ForeignKeyConstraint):
                rule["targets"] = [element.target_fullname for element in constraint.elements]
                rule["ondelete"] = constraint.ondelete
                rule["onupdate"] = constraint.onupdate
                rule["deferrable"] = constraint.deferrable
                rule["initially"] = constraint.initially
            constraints.append(json.dumps(rule, sort_keys=True))
        tables[name] = {
            "columns": [
                {
                    "name": column.name,
                    "type": column.type.compile(dialect=dialect),
                    "nullable": column.nullable,
                    "default": (
                        str(getattr(column.server_default, "arg", "identity"))
                        if column.server_default is not None
                        else None
                    ),
                }
                for column in table.columns
            ],
            "constraints": sorted(constraints),
            "indexes": sorted(
                str(CreateIndex(index).compile(dialect=dialect)) for index in table.indexes
            ),
        }
    return hashlib.sha256(json.dumps(tables, sort_keys=True).encode()).hexdigest()


def initialize_database(database_engine: Engine = engine) -> bool:
    """Return True for a new installation, False when the database already existed.

    Kept for existing scripts; equivalent to ``modelryx.migrate.migrate_database``.
    """
    from modelryx.migrate import migrate_database

    return migrate_database(database_engine).created


def main() -> None:
    from modelryx.migrate import main as migrate_main

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    LOGGER.info("modelryx.initialize_database now runs modelryx.migrate.")
    migrate_main([])


if __name__ == "__main__":
    main()
