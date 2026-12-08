"""Install or update engineering change management on supported Modelryx schemas.

Pre-migration upgrade for databases created before engineering change management. It brings them
to the baseline schema, which ``python -m modelryx.migrate`` can then adopt. It only works with
the release whose models still match the baseline; later schema changes are Alembic migrations.
"""

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Engine

from modelryx.core.db import Base, engine
from modelryx.initialize_database import INITIALIZATION_LOCK, schema_fingerprint
from modelryx.models import DatabaseSchema

CHANGE_MANAGEMENT_TABLES = frozenset(
    {
        "engineering_changes",
        "engineering_change_revisions",
        "engineering_change_submissions",
        "revision_releases",
    }
)
SUBMISSIONS_TABLE = "engineering_change_submissions"
INITIAL_CHANGE_SCHEMA = "7b80878769e3cc4b5aedea23554d1216893c331fec3c7544a2795c013fca21a8"


def upgrade_change_management(database_engine: Engine = engine) -> bool:
    if database_engine.dialect.name != "postgresql":
        raise RuntimeError("Modelryx schema upgrades require PostgreSQL")
    with database_engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": INITIALIZATION_LOCK})
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        # Ignore the Alembic version table: databases migrated to the baseline carry it.
        actual = set(inspect(connection).get_table_names(schema=schema)) - {"alembic_version"}
        if "database_schema" not in actual:
            raise RuntimeError("The database has no recognized Modelryx schema")
        installed = connection.scalar(
            select(DatabaseSchema.fingerprint).where(DatabaseSchema.id == 1)
        )
        full = set(Base.metadata.tables)
        current = schema_fingerprint()
        if actual == full and installed == current:
            return False
        previous = schema_fingerprint(exclude_tables=CHANGE_MANAGEMENT_TABLES)
        if actual == full - CHANGE_MANAGEMENT_TABLES and installed == previous:
            Base.metadata.create_all(
                connection,
                tables=[Base.metadata.tables[name] for name in CHANGE_MANAGEMENT_TABLES],
                checkfirst=False,
            )
        elif actual == full - {SUBMISSIONS_TABLE} and installed == INITIAL_CHANGE_SCHEMA:
            connection.execute(text(
                "ALTER TABLE engineering_change_revisions ADD COLUMN baseline_override_reason text"
            ))
            Base.metadata.tables[SUBMISSIONS_TABLE].create(connection)
        else:
            raise RuntimeError("This upgrade requires a recognized Modelryx schema")
        connection.execute(
            DatabaseSchema.__table__.update()
            .where(DatabaseSchema.id == 1)
            .values(fingerprint=current)
        )
        return True


if __name__ == "__main__":
    updated = upgrade_change_management()
    print("Engineering change schema installed." if updated else "Database schema is current.")
