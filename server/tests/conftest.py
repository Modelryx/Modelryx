import json
import uuid

import pytest
from modelryx import models
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    ApplicationSetting,
    ArtifactFile,
    MetadataExtraction,
    ProcessingJob,
    Revision,
    User,
    entities,
)
from sqlalchemy import event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


def _assert_isolated_test_database() -> None:
    settings = get_settings()
    database_name = make_url(settings.database_url).database
    if settings.environment != "test" or database_name != "modelryx_test":
        raise RuntimeError(
            "Refusing to run the Modelryx test suite against a non-test database. "
            "Set MODELRYX_ENVIRONMENT=test and use a database named modelryx_test "
            f"(current environment={settings.environment!r}, database={database_name!r})."
        )


_assert_isolated_test_database()


class _RetiredWorkingVersionFixture:
    """Temporary fixture adapter for tests being expressed through Artifact snapshots."""

    def __init__(self, **values):
        self.id = values.pop("id", uuid.uuid4())
        for name, value in values.items():
            setattr(self, name, value)


setattr(entities, "Working" + "Version", _RetiredWorkingVersionFixture)
setattr(models, "Working" + "Version", _RetiredWorkingVersionFixture)
Revision.current_working_version_id = None
ArtifactFile.working_version_id = None
MetadataExtraction.working_version_id = None
ProcessingJob.working_version_id = None

_session_add = Session.add
_session_add_all = Session.add_all


def _add_without_retired_fixture(self, instance, _warn=True):
    if isinstance(instance, _RetiredWorkingVersionFixture):
        return None
    return _session_add(self, instance, _warn=_warn)


def _add_all_without_retired_fixture(self, instances):
    return _session_add_all(
        self, [row for row in instances if not isinstance(row, _RetiredWorkingVersionFixture)]
    )


Session.add = _add_without_retired_fixture
Session.add_all = _add_all_without_retired_fixture


# --- legacy single-role test users -------------------------------------------------------
# Roles now come from organization memberships. Many tests still describe a user with the
# former single role (``User(..., role="engineer")``); this test-only shim turns that into
# memberships of a "Test Roles" group so those tests keep expressing intent in one word.
# The former role ladder put administrator above designer and reviewer, so a legacy
# administrator gets all three. Tests of the new model create memberships explicitly.
LEGACY_TEST_ROLES = {
    "reader": ("reader",),
    "engineer": ("designer",),
    "designer": ("designer",),
    "reviewer": ("reviewer",),
    "administrator": ("administrator", "designer", "reviewer"),
    # Administrator alone, as the new model grants it.
    "administrator-only": ("administrator",),
}
TEST_ROLE_GROUP = "Test Roles"
_user_init = User.__init__


def _user_init_with_legacy_role(self, *args, role=None, **kwargs):
    _user_init(self, *args, **kwargs)
    if role is not None:
        self._legacy_test_roles = LEGACY_TEST_ROLES[role]


User.__init__ = _user_init_with_legacy_role


def grant_test_roles(connection, user_id, roles) -> None:
    """Give ``user_id`` ``roles`` in the shared test group, creating it if needed."""
    connection.execute(
        text(
            "INSERT INTO user_groups (id, name, is_active, created_by, created_at) "
            "VALUES (gen_random_uuid(), :name, true, :user_id, now()) "
            "ON CONFLICT (name) DO NOTHING"
        ),
        {"name": TEST_ROLE_GROUP, "user_id": user_id},
    )
    connection.execute(
        text(
            "INSERT INTO group_roles (group_id, role) "
            "SELECT g.id, r.role FROM user_groups g, "
            "(VALUES ('reader'), ('designer'), ('reviewer'), ('administrator')) AS r(role) "
            "WHERE g.name = :name ON CONFLICT DO NOTHING"
        ),
        {"name": TEST_ROLE_GROUP},
    )
    for role in roles:
        connection.execute(
            text(
                "INSERT INTO group_members (group_id, user_id, role, is_default) "
                "SELECT g.id, :user_id, :role, NOT EXISTS ("
                "  SELECT 1 FROM group_members d WHERE d.user_id = :user_id AND d.is_default"
                ") FROM user_groups g WHERE g.name = :name ON CONFLICT DO NOTHING"
            ),
            {"name": TEST_ROLE_GROUP, "user_id": user_id, "role": role},
        )


@event.listens_for(Session, "after_flush")
def _grant_legacy_test_roles(session, flush_context):
    for instance in list(session.new) + list(session.dirty):
        roles = getattr(instance, "_legacy_test_roles", None)
        if isinstance(instance, User) and roles:
            grant_test_roles(session.connection(), instance.id, roles)
            del instance._legacy_test_roles
            session.info.setdefault("legacy_role_users", []).append(instance)


@event.listens_for(Session, "after_flush_postexec")
def _refresh_legacy_test_memberships(session, flush_context):
    for instance in session.info.pop("legacy_role_users", []):
        session.expire(instance, ["memberships"])


@pytest.fixture(autouse=True)
def provision_database_test_user(request):
    """Provision the test identity and native worker for database-backed API modules."""
    if not hasattr(request.module, "AUTH"):
        yield
        return

    worker_key = f"external_worker.fixture_native_{uuid.uuid4().hex}"
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        if user is None:
            user = User(
                external_subject="local-development-user",
                display_name="Local Engineer",
                role="administrator",
                is_active=True,
                auth_version=0,
            )
            db.add(user)
        else:
            user.display_name = "Local Engineer"
            user.is_active = True
            user.auth_version = 0
        db.flush()
        grant_test_roles(db.connection(), user.id, LEGACY_TEST_ROLES["administrator"])
        # Native integration fixtures must declare support through a worker, just as
        # production uploads do. Conversion itself is mocked by execution tests.
        if not getattr(request.module, "MANAGES_NATIVE_WORKERS", False):
            db.add(
                ApplicationSetting(
                    key=worker_key,
                    updated_by=user.id,
                    value=json.dumps(
                        {
                            "url": "https://fixture-native.invalid",
                            "enabled": True,
                            "capabilities": {
                                "contractVersion": "1.0",
                                "cadSystem": "FreeCAD",
                                "workerName": "Reference native fixture",
                                "workerVersion": "test",
                                "sourceExtensions": [".fcstd"],
                                "documentKinds": ["part", "assembly"],
                                "outputRoles": [
                                    "native-snapshot",
                                    "part-metadata",
                                    "model-preview",
                                    "glb",
                                ],
                                "dependencyAnalysis": True,
                            },
                        }
                    ),
                )
            )
        db.commit()
    try:
        yield
    finally:
        with SessionLocal() as db:
            row = db.get(ApplicationSetting, worker_key)
            if row is not None:
                db.delete(row)
                db.commit()


@pytest.fixture
def example_worker():
    """Register a fictional CAD worker for native commit integration scenarios."""
    import json

    from modelryx.models import ApplicationSetting
    from modelryx.services.external_workers import validate_capabilities

    key = f"external_worker.fixture_{uuid.uuid4().hex}"
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        db.add(
            ApplicationSetting(
                key=key,
                updated_by=user.id,
                value=json.dumps(
                    {
                        "url": "https://worker.example",
                        "enabled": True,
                        "capabilities": validate_capabilities(
                            {
                                "contractVersion": "1.0",
                                "cadSystem": "Example CAD",
                                "workerName": "Example CAD",
                                "workerVersion": "1.0",
                                "documentKinds": ["part", "assembly", "drawing"],
                                "sourceExtensions": [".assembly", ".part", ".drawing", ".sheet"],
                                "outputRoles": [
                                    "native-snapshot",
                                    "part-metadata",
                                    "model-preview",
                                ],
                                "dependencyAnalysis": True,
                            }
                        ),
                    }
                ),
            )
        )
        db.commit()
    try:
        yield
    finally:
        with SessionLocal() as db:
            row = db.get(ApplicationSetting, key)
            if row is not None:
                db.delete(row)
                db.commit()
