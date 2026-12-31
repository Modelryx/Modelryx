"""Alembic migrations: baseline equivalence, adoption of pre-migration installs, and drift."""

import copy
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from modelryx import migrate
from modelryx.core.db import Base, engine
from modelryx.initialize_database import schema_fingerprint
from modelryx.metadata import accept_part_metadata
from modelryx.migrate import alembic_config, head_revision, migrate_database
from modelryx.migrations.baseline import (
    BASELINE_FINGERPRINT,
    BASELINE_REVISION,
    BASELINE_TABLES,
)
from modelryx.models import (
    DatabaseSchema,
    ItemNumberTemplate,
    MetadataExtraction,
    Revision,
    StagingSession,
)
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

CATALOG_QUERIES = {
    "columns": """
        SELECT table_name, column_name, data_type, udt_name, character_maximum_length,
               numeric_precision, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name <> 'alembic_version'
    """,
    "constraints": """
        SELECT c.conrelid::regclass::text, c.conname, c.contype, pg_get_constraintdef(c.oid)
        FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace
        WHERE n.nspname = current_schema() AND c.conrelid::regclass::text <> 'alembic_version'
    """,
    "indexes": """
        SELECT tablename, indexname, indexdef FROM pg_indexes
        WHERE schemaname = current_schema() AND tablename <> 'alembic_version'
    """,
}


def _isolated_schema():
    schema = f"migration_test_{uuid.uuid4().hex}"
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = create_engine(engine.url, connect_args={"options": f"-csearch_path={schema},public"})
    return schema, isolated


@pytest.fixture
def isolated_schemas():
    created = []

    def make():
        schema, isolated = _isolated_schema()
        created.append((schema, isolated))
        return isolated

    yield make
    for schema, isolated in created:
        isolated.dispose()
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def catalog(database_engine):
    """Every column, constraint and index definition, independent of the schema name."""
    with database_engine.connect() as connection:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        return {
            kind: sorted(
                tuple(str(value).replace(f" {schema}.", " ") for value in row)
                for row in connection.execute(text(query))
            )
            for kind, query in CATALOG_QUERIES.items()
        }


def create_pre_migration_install(database_engine, fingerprint=BASELINE_FINGERPRINT):
    """Reproduce what modelryx.initialize_database created before migrations existed.

    The baseline revision creates exactly that schema (see the catalog test), so build it with the
    baseline and remove Alembic's bookkeeping. This stays valid after the models move on.
    """
    migrate_database(database_engine, revision=BASELINE_REVISION)
    with database_engine.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))
        connection.execute(
            text("UPDATE database_schema SET fingerprint = :fingerprint"),
            {"fingerprint": fingerprint},
        )
        connection.execute(text("UPDATE item_number_templates SET part_next_value = 7"))


def all_tables(database_engine):
    """Every table in the engine's own schema, including Alembic's version table."""
    with database_engine.connect() as connection:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        return inspect(connection).get_table_names(schema=schema)


def revision_of(database_engine):
    with database_engine.connect() as connection:
        return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def test_migration_history_is_linear():
    scripts = ScriptDirectory.from_config(alembic_config())
    assert len(scripts.get_heads()) == 1, "Merge or rebase migration branches to a single head"
    assert len(scripts.get_bases()) == 1
    assert scripts.get_base() == BASELINE_REVISION


def test_migrated_schema_is_identical_to_the_models(isolated_schemas):
    """CI drift guard: model changes without a matching migration fail here."""
    migrated, from_models = isolated_schemas(), isolated_schemas()
    result = migrate_database(migrated)
    assert result.created and result.current_revision == head_revision()
    with from_models.begin() as connection:
        Base.metadata.create_all(connection, checkfirst=False)
    assert catalog(migrated) == catalog(from_models)


def test_baseline_matches_the_frozen_identity():
    """The baseline describes the schema at revision 0001; it is never updated afterwards."""
    if head_revision() == BASELINE_REVISION:
        assert schema_fingerprint() == BASELINE_FINGERPRINT
        assert set(Base.metadata.tables) == BASELINE_TABLES


def test_fresh_install_seeds_numbering_and_is_idempotent(isolated_schemas):
    database = isolated_schemas()
    assert migrate_database(database).created is True
    with database.begin() as connection:
        connection.execute(ItemNumberTemplate.__table__.update().values(part_next_value=42))
    second = migrate_database(database)
    assert not second.changed
    with database.connect() as connection:
        template = connection.execute(select(ItemNumberTemplate.__table__)).mappings().one()
        assert template["name"] == "Default numbering"
        assert template["is_selected"] and template["is_enabled"]
        assert template["part_next_value"] == 42
        assert template["assembly_next_value"] == 1
        assert connection.scalar(select(DatabaseSchema.fingerprint)) == BASELINE_FINGERPRINT


def test_pre_migration_install_is_adopted_with_data_intact(isolated_schemas):
    existing, fresh = isolated_schemas(), isolated_schemas()
    create_pre_migration_install(existing)
    result = migrate_database(existing)
    assert result.adopted and not result.created
    assert result.previous_revision is None
    assert revision_of(existing) == head_revision()
    with existing.connect() as connection:
        assert connection.scalar(select(ItemNumberTemplate.part_next_value)) == 7
    migrate_database(fresh)
    assert catalog(existing) == catalog(fresh)
    assert not migrate_database(existing).changed


def test_unrecognized_pre_migration_install_is_left_untouched(isolated_schemas):
    database = isolated_schemas()
    create_pre_migration_install(database, fingerprint="0" * 64)
    with pytest.raises(RuntimeError, match="does not match the baseline"):
        migrate_database(database)
    assert "alembic_version" not in all_tables(database)


def test_failed_verification_rolls_back_adoption(isolated_schemas, monkeypatch):
    database = isolated_schemas()
    create_pre_migration_install(database)
    monkeypatch.setattr(migrate, "schema_differences", lambda connection: ["simulated drift"])
    with pytest.raises(RuntimeError, match="does not match the application models"):
        migrate_database(database)
    assert "alembic_version" not in all_tables(database)


def test_check_reports_pending_migrations(isolated_schemas, monkeypatch):
    database = isolated_schemas()
    monkeypatch.setattr(migrate, "engine", database)
    with pytest.raises(SystemExit) as pending:
        migrate.main(["--check"])
    assert pending.value.code == 1
    migrate_database(database)
    migrate.main(["--check"])


def test_readiness_requires_the_current_schema_revision(monkeypatch):
    from fastapi.testclient import TestClient
    from modelryx.api.main import app

    client = TestClient(app)
    assert client.get("/health/ready").json() == {"status": "ok"}
    monkeypatch.setattr(migrate, "head_revision", lambda: "newer-release")
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "schema_outdated"}


def test_projects_migration_leaves_existing_items_general(isolated_schemas):
    database = isolated_schemas()
    migrate_database(database, revision="0003")
    user_id, item_id = uuid.uuid4(), uuid.uuid4()
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, external_subject, display_name, role, is_active, "
                "auth_version, created_at) "
                "VALUES (:id, 'legacy-owner', 'Legacy owner', 'engineer', true, 0, now())"
            ),
            {"id": user_id},
        )
        connection.execute(
            text(
                "INSERT INTO parts (id, part_number, name, status, part_type, created_by, "
                "created_at, updated_at) "
                "VALUES (:id, 'LEGACY-1', 'Legacy item', 'ACTIVE', 'PART', :user, now(), now())"
            ),
            {"id": item_id, "user": user_id},
        )
    result = migrate_database(database)
    assert result.previous_revision == "0003"
    with database.connect() as connection:
        restrictions = connection.execute(
            text("SELECT count(*) FROM item_projects WHERE item_id = :id"), {"id": item_id}
        ).scalar_one()
        assert connection.execute(text("SELECT count(*) FROM projects")).scalar_one() == 0
    # No restricting projects: the item stays General, readable by everyone.
    assert restrictions == 0

def test_ai_capacity_ledger_moves_out_of_the_audit_log_and_back(isolated_schemas):
    database = isolated_schemas()
    migrate_database(database, revision=BASELINE_REVISION)
    reserved, unfinished = uuid.uuid4(), uuid.uuid4()
    audit = text(
        "INSERT INTO audit_log (id, action, entity_type, entity_id, details_json, request_id, "
        "occurred_at) VALUES (gen_random_uuid(), :action, :type, :entity, CAST(:details AS jsonb), "
        ":request, now() - CAST(:age AS interval))"
    )
    rows = [
        ("ai.provider.reserved", reserved,
         {"actor": "a" * 64, "input_bytes": 120, "output_tokens": 900, "kind": "chat"}, "2 hours"),
        ("ai.provider.completed", reserved,
         {"outcome": "completed", "duration_ms": 1500, "usage": {"total_tokens": 7}}, "1 hour"),
        ("ai.provider.reserved", unfinished,
         {"actor": "b" * 64, "input_bytes": 5, "output_tokens": 0, "kind": "embedding"}, "0"),
        ("ai.capacity.policy", uuid.uuid4(), {"version": 1}, "0"),
    ]
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO audit_log (id, action, entity_type, entity_id, details_json, "
                "request_id, occurred_at) VALUES (gen_random_uuid(), 'item.created', 'part', "
                "gen_random_uuid(), '{}', 'r', now())"
            )
        )
        for action, entity, details, age in rows:
            connection.execute(
                audit,
                {"action": action, "type": "ai_capacity", "entity": entity,
                 "details": json.dumps(details), "request": "req-1", "age": age},
            )

    migrate_database(database)
    with database.connect() as connection:
        ledger = {
            row.id: row
            for row in connection.execute(text("SELECT * FROM ai_capacity_reservations"))
        }
        remaining = sorted(connection.scalars(text("SELECT action FROM audit_log")))
    assert remaining == ["ai.capacity.policy", "item.created"]
    assert set(ledger) == {reserved, unfinished}
    done = ledger[reserved]
    assert (done.actor_hash, done.kind, done.input_bytes, done.output_tokens) == (
        "a" * 64, "chat", 120, 900
    )
    assert (done.outcome, done.duration_ms, done.usage_json) == (
        "completed", 1500, {"total_tokens": 7}
    )
    assert done.request_id == "req-1" and done.completed_at > done.reserved_at
    open_call = ledger[unfinished]
    assert open_call.completed_at is None and open_call.outcome is None
    assert open_call.kind == "embedding" and open_call.input_bytes == 5

    with database.begin() as connection:
        command.downgrade(alembic_config(connection), BASELINE_REVISION)
    with database.connect() as connection:
        restored = sorted(
            (row.action, row.entity_id)
            for row in connection.execute(text("SELECT action, entity_id FROM audit_log"))
            if row.action.startswith("ai.provider")
        )
        details = connection.scalar(
            text("SELECT details_json FROM audit_log WHERE action = 'ai.provider.reserved' "
                 "AND entity_id = :id"),
            {"id": reserved},
        )
    assert "ai_capacity_reservations" not in all_tables(database)
    assert sorted(restored) == sorted([
        ("ai.provider.completed", reserved),
        ("ai.provider.reserved", reserved),
        ("ai.provider.reserved", unfinished),
    ])
    assert details == {"actor": "a" * 64, "input_bytes": 120, "output_tokens": 900, "kind": "chat"}


def test_organization_migration_carries_roles_into_group_memberships(isolated_schemas):
    database = isolated_schemas()
    migrate_database(database, revision="0006")
    ids = {name: uuid.uuid4() for name in ("admin", "engineer", "reviewer", "dual", "group")}
    with database.begin() as connection:
        for name, role in (
            ("admin", "administrator"),
            ("engineer", "engineer"),
            ("reviewer", "reviewer"),
            ("dual", "reviewer"),
        ):
            connection.execute(
                text(
                    "INSERT INTO users (id, external_subject, display_name, role, is_active, "
                    "auth_version, created_at) VALUES (:id, :name, :name, :role, true, 0, now())"
                ),
                {"id": ids[name], "name": f"legacy-{name}", "role": role},
            )
        # A user with independent roles is carried over from user_roles, not users.role.
        connection.execute(
            text(
                "INSERT INTO user_roles (user_id, role) "
                "VALUES (:id, 'designer'), (:id, 'reviewer')"
            ),
            {"id": ids["dual"]},
        )
        connection.execute(
            text(
                "INSERT INTO approval_reviewer_groups "
                "(id, name, is_active, created_by, created_at) "
                "VALUES (:group, 'Design', true, :admin, now())"
            ),
            ids,
        )
        connection.execute(
            text(
                "INSERT INTO approval_reviewer_group_members (group_id, user_id, added_at) "
                "VALUES (:group, :reviewer, now()), (:group, :engineer, now())"
            ),
            ids,
        )
    migrate_database(database)
    with database.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT u.external_subject, g.name, m.role, m.is_default FROM group_members m "
                "JOIN users u ON u.id = m.user_id JOIN user_groups g ON g.id = m.group_id"
            )
        ).all()
        design_id = connection.execute(
            text("SELECT id FROM user_groups WHERE name = 'Design'")
        ).scalar_one()
    memberships = {(user, group, role) for user, group, role, _ in rows}
    assert memberships == {
        ("legacy-admin", "System Administration", "administrator"),
        # The old role ladder put administrator above designer and reviewer.
        ("legacy-admin", "Default Group", "designer"),
        ("legacy-admin", "Default Group", "reviewer"),
        ("legacy-engineer", "Default Group", "designer"),
        ("legacy-reviewer", "Default Group", "reviewer"),
        ("legacy-dual", "Default Group", "designer"),
        ("legacy-dual", "Default Group", "reviewer"),
        # Reviewer groups keep their members who could review.
        ("legacy-reviewer", "Design", "reviewer"),
    }
    defaults = [(user, group) for user, group, _, default in rows if default]
    assert sorted(defaults) == sorted(
        (f"legacy-{name}", "Default Group") for name in ("admin", "engineer", "reviewer", "dual")
    )
    # Approval history keeps resolving its group.
    assert design_id == ids["group"]

    with database.begin() as connection:
        command.downgrade(alembic_config(connection), "0006")
    with database.connect() as connection:
        roles = dict(
            connection.execute(text("SELECT external_subject, role FROM users")).all()
        )
    assert roles == {
        "legacy-admin": "administrator",
        "legacy-engineer": "engineer",
        "legacy-reviewer": "reviewer",
        "legacy-dual": "reviewer",
    }


def test_stored_part_metadata_becomes_version_2(isolated_schemas):
    """Extractions, revisions and open uploads are converted; what does not fit stays."""
    folder = Path(__file__).parent / "fixtures/part_metadata_v1_stored"
    documents = {path.stem: json.loads(path.read_text()) for path in sorted(folder.glob("*.json"))}
    broken = {"schema": "modelryx.part-metadata", "schema_version": "1.0", "geometry": "lost"}
    counted = copy.deepcopy(documents["solidworks-assembly"])
    counted["assembly"] = {"is_assembly": True, "instance_count": 12}
    counted.pop("native")
    documents |= {"broken": broken, "counted": counted}
    mismatch = "Drawing title-block revision 'B' does not match Modelryx revision 'A'."
    documents["autocad-drawing"]["quality"]["warnings"] = [mismatch, "Something else."]

    database = isolated_schemas()
    migrate_database(database, revision="0020")
    rows, now = {}, datetime.now(UTC)
    with Session(database) as db:
        # The table has the columns of 0020 here, not those of the model.
        user_id = db.scalar(
            text(
                "INSERT INTO users (id, external_subject, display_name, is_active, auth_version, "
                "created_at) VALUES (gen_random_uuid(), 'keeper', 'Keeper', true, 0, now()) "
                "RETURNING id"
            )
        )
        for name, metadata in documents.items():
            # In SQL, since the model has columns that later revisions add.
            item_id = db.scalar(
                text(
                    "INSERT INTO parts (id, part_number, name, category, status, part_type, "
                    "created_by, created_at, updated_at) VALUES (gen_random_uuid(), :name, :name, "
                    "'Part', 'ACTIVE', 'PART', :user, now(), now()) RETURNING id"
                ),
                {"name": name, "user": user_id},
            )
            revision = Revision(
                part_id=item_id,
                revision_code="A",
                cad_system="Test",
                native_format="TEST",
                metadata_json=metadata if name == "inventor-part" else {"finish": "Black"},
                derived_metadata_json={"schemaVersion": 1, "partMetadata": metadata},
                state="READY",
                metadata_status="READY",
                created_by=user_id,
            )
            db.add(revision)
            db.flush()
            extraction = MetadataExtraction(
                revision_id=revision.id,
                schema_version="1.0",
                worker_type="test",
                worker_version="1",
                source_system="test",
                status="READY",
                extracted_at=now,
                metadata_json=metadata,
                derived_json={"old": True},
                kind="part",
                pocket_count=0,
                instance_count=12,
            )
            db.add(extraction)
            db.flush()
            rows[name] = (revision.id, extraction.id)
        uploads = {
            client_id: StagingSession(
                client_staging_id=client_id,
                package_sha256="a" * 64,
                metadata_json=metadata,
                created_by=user_id,
            )
            for client_id, metadata in ((uuid.uuid4(), documents["nx-part"]), (uuid.uuid4(), None))
        }
        db.add_all(uploads.values())
        db.commit()
        uploads = {row.id: row.metadata_json for row in uploads.values()}

    migrate_database(database)

    with Session(database) as db:
        for upload_id, metadata in uploads.items():
            expected = accept_part_metadata(metadata) if metadata else None
            assert db.get(StagingSession, upload_id).metadata_json == expected
        for name, (revision_id, extraction_id) in rows.items():
            revision = db.get(Revision, revision_id)
            extraction = db.get(MetadataExtraction, extraction_id)
            kept = revision.derived_metadata_json["partMetadata"]
            assert revision.derived_metadata_json["schemaVersion"] == 1
            if name == "broken":
                assert (kept, extraction.metadata_json) == (broken, broken)
                assert (extraction.schema_version, extraction.derived_json) == (
                    "1.0", {"old": True}
                )  # fmt: skip
                continue
            assert kept == extraction.metadata_json == accept_part_metadata(documents[name])
            assert extraction.schema_version == kept["schema_version"] == "2.0"
            assert "old" not in extraction.derived_json
            assert extraction.volume_mm3 == kept.get("geometry", {}).get("volume_mm3", 0)
            supplied = kept if name == "inventor-part" else {"finish": "Black"}
            assert revision.metadata_json == supplied
        # The number of parts stays when the old document did not list them.
        assert db.get(MetadataExtraction, rows["counted"][1]).instance_count == 12
        assert db.get(MetadataExtraction, rows["solidworks-assembly"][1]).instance_count == 3
        drawing = db.get(MetadataExtraction, rows["autocad-drawing"][1])
        assert [row["code"] for row in drawing.metadata_json["quality"]["warnings"]] == [
            "TITLE_BLOCK_MISMATCH", "WORKER_WARNING",
        ]  # fmt: skip
        assert drawing.warnings_json == [mismatch, "Something else."]

    with database.begin() as connection, pytest.raises(RuntimeError, match="Restore a backup"):
        command.downgrade(alembic_config(connection), "0020")
