"""Exercise initialization (now Alembic-backed) on isolated schemas in the test database."""

import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from modelryx import migrate
from modelryx.core.db import Base, engine
from modelryx.initialize_database import initialize_database, schema_fingerprint
from modelryx.migrate import head_revision
from modelryx.migrations.baseline import BASELINE_FINGERPRINT, BASELINE_REVISION
from modelryx.models import DatabaseSchema, EngineeringChange, Item, ItemNumberTemplate, User
from modelryx.upgrade_change_management import (
    CHANGE_MANAGEMENT_TABLES,
    INITIAL_CHANGE_SCHEMA,
    upgrade_change_management,
)
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

# The pre-migration change-management upgrade builds tables from the current models, so it only
# applies while the models still match the baseline. Later releases upgrade through Alembic.
baseline_release_only = pytest.mark.skipif(
    head_revision() != BASELINE_REVISION,
    reason="pre-migration upgrade only applies to the baseline release",
)


@pytest.fixture
def empty_database():
    schema = f"init_test_{uuid.uuid4().hex}"
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = create_engine(engine.url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        yield isolated
    finally:
        isolated.dispose()
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def all_tables(database_engine):
    """Every table in the engine's own schema, including Alembic's version table."""
    with database_engine.connect() as connection:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        return inspect(connection).get_table_names(schema=schema)


def table_names(database_engine):
    """Application tables, excluding Alembic's version table."""
    with database_engine.connect() as connection:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        return [
            name
            for name in inspect(connection).get_table_names(schema=schema)
            if name != "alembic_version"
        ]


def test_initialization_creates_current_schema_and_numbering(empty_database):
    assert initialize_database(empty_database) is True
    assert set(table_names(empty_database)) == set(Base.metadata.tables)
    with empty_database.connect() as connection:
        assert connection.execute(
            text("SELECT extversion FROM pg_extension WHERE extname='vector'")
        ).scalar_one()
        template = connection.execute(select(ItemNumberTemplate.__table__)).mappings().one()
        assert template["is_selected"] and template["is_enabled"]
        assert template["part_pattern"] == "PART-{sequence:06d}"
        assert template["assembly_pattern"] == "ASM-{sequence:06d}"
        assert template["part_next_value"] == template["assembly_next_value"] == 1
        assert connection.execute(select(DatabaseSchema.fingerprint)).scalar_one() == (
            BASELINE_FINGERPRINT
        )


@baseline_release_only
def test_change_management_upgrade_preserves_the_preceding_schema_data(empty_database):
    older_tables = set(Base.metadata.tables) - CHANGE_MANAGEMENT_TABLES
    prior = schema_fingerprint(exclude_tables=CHANGE_MANAGEMENT_TABLES)
    with empty_database.begin() as connection:
        Base.metadata.create_all(
            connection,
            tables=[Base.metadata.tables[name] for name in older_tables],
            checkfirst=False,
        )
        connection.execute(DatabaseSchema.__table__.insert().values(id=1, fingerprint=prior))
        connection.execute(ItemNumberTemplate.__table__.insert().values(
            name="Existing", part_pattern="P-{sequence}", assembly_pattern="A-{sequence}",
            part_next_value=42, is_enabled=True, is_selected=True,
        ))
    assert upgrade_change_management(empty_database) is True
    assert upgrade_change_management(empty_database) is False
    assert initialize_database(empty_database) is False
    assert set(table_names(empty_database)) == set(Base.metadata.tables)
    with empty_database.connect() as connection:
        assert connection.scalar(select(ItemNumberTemplate.part_next_value)) == 42


def test_reinitialization_preserves_configuration_and_counters(empty_database):
    initialize_database(empty_database)
    with empty_database.begin() as connection:
        connection.execute(
            ItemNumberTemplate.__table__.update().values(part_next_value=42, is_enabled=False)
        )
    assert initialize_database(empty_database) is False
    with empty_database.connect() as connection:
        row = connection.execute(select(ItemNumberTemplate.__table__)).mappings().one()
        assert row["part_next_value"] == 42
        assert row["is_enabled"] is False


@baseline_release_only
def test_existing_change_orders_survive_the_package_review_upgrade(empty_database):
    initialize_database(empty_database)
    with empty_database.begin() as connection:
        user_id = connection.scalar(User.__table__.insert().values(
            external_subject="change-upgrade", display_name="Reviewer", role="reviewer",
        ).returning(User.id))
        change_id = connection.scalar(EngineeringChange.__table__.insert().values(
            number="ECO-UPGRADE", title="Existing change", reason="Test the additive upgrade",
            owner_id=user_id, created_by=user_id, status="IN_REVIEW", priority="NORMAL",
        ).returning(EngineeringChange.id))
        connection.execute(text("DROP TABLE engineering_change_submissions"))
        connection.execute(text("ALTER TABLE engineering_change_revisions "
                                "DROP COLUMN baseline_override_reason"))
        connection.execute(DatabaseSchema.__table__.update().values(
            fingerprint=INITIAL_CHANGE_SCHEMA,
        ))
    assert upgrade_change_management(empty_database) is True
    assert upgrade_change_management(empty_database) is False
    assert initialize_database(empty_database) is False
    with empty_database.connect() as connection:
        assert connection.scalar(select(EngineeringChange.title).where(
            EngineeringChange.id == change_id
        )) == "Existing change"
        assert connection.scalar(text("SELECT count(*) FROM engineering_change_submissions")) == 0
        assert "baseline_override_reason" in {
            column["name"] for column in inspect(connection).get_columns(
                "engineering_change_revisions"
            )
        }


def test_nonempty_unrecognized_database_is_not_modified(empty_database):
    with empty_database.begin() as connection:
        connection.execute(text("CREATE TABLE existing_data (value text)"))
        connection.execute(text("INSERT INTO existing_data VALUES ('preserve me')"))
    with pytest.raises(RuntimeError, match="not empty"):
        initialize_database(empty_database)
    with empty_database.connect() as connection:
        assert connection.execute(text("SELECT value FROM existing_data")).scalar_one() == (
            "preserve me"
        )
    assert table_names(empty_database) == ["existing_data"]


def test_incompatible_pre_migration_schema_is_not_adopted(empty_database):
    initialize_database(empty_database)
    with empty_database.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))
        connection.execute(DatabaseSchema.__table__.update().values(fingerprint="0" * 64))
    with pytest.raises(RuntimeError, match="does not match"):
        initialize_database(empty_database)
    with empty_database.connect() as connection:
        assert connection.execute(select(DatabaseSchema.fingerprint)).scalar_one() == "0" * 64
    assert "alembic_version" not in all_tables(empty_database)


def test_incomplete_schema_is_rejected(empty_database):
    initialize_database(empty_database)
    with empty_database.begin() as connection:
        connection.execute(text("DROP TABLE ui_saved_views"))
    with pytest.raises(RuntimeError, match="does not match"):
        initialize_database(empty_database)
    assert "ui_saved_views" not in table_names(empty_database)


def test_initialization_failure_rolls_back_tables(empty_database, monkeypatch):
    def fail_after_ddl(connection):
        raise RuntimeError("simulated initialization failure")

    # Verification runs after every migration's DDL, inside the same transaction.
    monkeypatch.setattr(migrate, "schema_differences", fail_after_ddl)
    with pytest.raises(RuntimeError, match="simulated"):
        initialize_database(empty_database)
    assert all_tables(empty_database) == []


def test_concurrent_initializers_create_only_one_installation(empty_database):
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: initialize_database(empty_database), range(2)))
    assert sorted(results) == [False, True]
    with empty_database.connect() as connection:
        assert len(connection.execute(select(ItemNumberTemplate.__table__)).all()) == 1


def test_fingerprint_is_stable_across_processes():
    actual = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "from modelryx.initialize_database import schema_fingerprint; "
            "print(schema_fingerprint())",
        ],
        text=True,
    ).strip()
    assert actual == schema_fingerprint()


def test_partial_and_casefold_unique_indexes_are_enforced(empty_database):
    initialize_database(empty_database)
    with empty_database.begin() as connection:
        user_id = connection.execute(
            User.__table__.insert()
            .values(external_subject="initializer", display_name="Test", role="administrator")
            .returning(User.id)
        ).scalar_one()
        connection.execute(
            Item.__table__.insert().values(part_number="PART-123", name="Test", created_by=user_id)
        )
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(
                Item.__table__.insert().values(
                    part_number="part-123", name="Duplicate", created_by=user_id
                )
            )
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(
                ItemNumberTemplate.__table__.insert().values(
                    name="Second selected template",
                    part_pattern="P-{sequence}",
                    assembly_pattern="A-{sequence}",
                    is_selected=True,
                )
            )


def test_search_and_workflow_indexes_exist(empty_database):
    initialize_database(empty_database)
    expected = {
        "ai_documents": {"ix_ai_documents_content_fts", "ix_ai_documents_embedding_hnsw"},
        "knowledge_chunks": {
            "ix_knowledge_chunks_content_fts",
            "ix_knowledge_chunks_embedding_hnsw",
        },
        "parts": {"ix_parts_engineering_search_en", "uq_parts_part_number_casefold"},
        "checkouts": {"uq_checkouts_unversioned_item"},
        "attachment_checkouts": {"uq_attachment_checkouts_item_create"},
        "cad_sessions": {"uq_cad_sessions_active_revision"},
        "revision_approval_requests": {"uq_revision_approval_requests_pending"},
    }
    inspector = inspect(empty_database)
    for table, names in expected.items():
        assert names <= {index["name"] for index in inspector.get_indexes(table)}
