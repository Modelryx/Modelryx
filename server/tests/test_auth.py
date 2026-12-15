import pytest
from conftest import LEGACY_TEST_ROLES
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.config import Settings
from modelryx.core.db import get_db
from modelryx.models import GroupMember, User, UserGroup
from pydantic import ValidationError

client = TestClient(app)


def use_fake_user(subject: str, display_name: str, role: str) -> None:
    user = User(
        external_subject=subject,
        display_name=display_name,
        password_hash=None,
        is_active=True,
    )
    group = UserGroup(name="Fake", is_active=True)
    user.memberships = [
        GroupMember(role=value, group=group) for value in LEGACY_TEST_ROLES[role]
    ]

    class FakeSession:
        def scalar(self, _statement):
            return user

        def add(self, _record):
            pass

        def commit(self):
            pass

    app.dependency_overrides[get_db] = lambda: FakeSession()


def test_protected_endpoint_rejects_missing_token() -> None:
    response = client.get("/api/v1/session")
    assert response.status_code == 401


def test_signed_jwt_authenticates() -> None:
    token = create_access_token(
        Principal(subject="test-user", display_name="Test User", roles=("administrator",))
    )
    use_fake_user("test-user", "Test User", "administrator")
    try:
        response = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert response.json()["role"] == "administrator"
        assert response.headers["X-Request-ID"]
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_tampered_jwt_is_rejected() -> None:
    token = create_access_token(
        Principal(subject="test-user", display_name="Test User", roles=("administrator",))
    )
    response = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token[:-1]}x"})
    assert response.status_code == 401


def test_non_administrator_cannot_access_user_management() -> None:
    token = create_access_token(
        Principal(subject="engineer", display_name="Engineer", roles=("designer",))
    )
    use_fake_user("engineer", "Engineer", "engineer")
    try:
        response = client.get("/api/v1/admin/users", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 403
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_non_administrator_cannot_include_archived_items() -> None:
    token = create_access_token(
        Principal(subject="engineer", display_name="Engineer", roles=("designer",))
    )
    use_fake_user("engineer", "Engineer", "engineer")
    try:
        response = client.get(
            "/api/v1/items?include_archived=true",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_database_role_overrides_stale_jwt_role() -> None:
    token = create_access_token(
        Principal(subject="changed-user", display_name="Old Name", roles=("administrator",))
    )
    use_fake_user("changed-user", "Current Name", "reader")
    try:
        response = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert response.json()["role"] == "reader"
        assert response.json()["display_name"] == "Current Name"
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_disabled_user_jwt_is_rejected_immediately() -> None:
    token = create_access_token(
        Principal(subject="disabled", display_name="Disabled", roles=("administrator",))
    )
    use_fake_user("disabled", "Disabled", "administrator")
    fake_db = app.dependency_overrides[get_db]()
    fake_db.scalar(None).is_active = False
    app.dependency_overrides[get_db] = lambda: fake_db
    try:
        response = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_revoked_auth_version_is_rejected_immediately() -> None:
    token = create_access_token(
        Principal(subject="revoked", display_name="Revoked", roles=("administrator",))
    )
    use_fake_user("revoked", "Revoked", "administrator")
    fake_db = app.dependency_overrides[get_db]()
    fake_db.scalar(None).auth_version = 1
    app.dependency_overrides[get_db] = lambda: fake_db
    try:
        response = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_engineer_cannot_archive_an_item() -> None:
    token = create_access_token(
        Principal(subject="engineer", display_name="Engineer", roles=("designer",))
    )
    use_fake_user("engineer", "Engineer", "engineer")
    try:
        response = client.patch(
            "/api/v1/items/00000000-0000-0000-0000-000000000001",
            headers={"Authorization": f"Bearer {token}"},
            json={"status": "ARCHIVED"},
        )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_engineer_cannot_delete_an_item() -> None:
    token = create_access_token(
        Principal(subject="engineer", display_name="Engineer", roles=("designer",))
    )
    use_fake_user("engineer", "Engineer", "engineer")
    try:
        response = client.delete(
            "/api/v1/items/00000000-0000-0000-0000-000000000001",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 403
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_production_rejects_development_authentication_defaults() -> None:
    with pytest.raises(ValidationError):
        Settings(environment="production", _env_file=None)


def test_liveness_does_not_require_database() -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
