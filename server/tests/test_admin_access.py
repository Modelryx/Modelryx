import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from auth_helpers import AUTH  # noqa: F401 -- provisions the integration-test identity
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.db import SessionLocal
from modelryx.core.roles import ensure_system_group, grant_roles, holds_permission_condition
from modelryx.models import User
from sqlalchemy import select


def test_user_roles_are_the_union_of_group_memberships() -> None:
    username = f"designer-reviewer-{uuid.uuid4()}"
    suffix = uuid.uuid4().hex[:8]
    with TestClient(app) as client:
        mechanical = client.post(
            "/api/v1/admin/groups",
            headers=AUTH,
            json={"name": f"Mechanical {suffix}", "roles": ["designer"]},
        ).json()
        electrical = client.post(
            "/api/v1/admin/groups",
            headers=AUTH,
            json={"name": f"Electrical {suffix}", "roles": ["reviewer"]},
        ).json()
        created = client.post(
            "/api/v1/admin/users",
            headers=AUTH,
            json={
                "username": username,
                "display_name": "Designer Reviewer",
                "memberships": [{"group_id": mechanical["id"], "role": "designer"}],
                "password": "temporary-password",
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["roles"] == ["designer", "reader"]
        assert created.json()["memberships"][0]["is_default"] is True
        added = client.post(
            f"/api/v1/admin/groups/{electrical['id']}/members",
            headers=AUTH,
            json={"user_id": created.json()["id"], "role": "reviewer"},
        )
        assert added.status_code == 201, added.text
        assert added.json()["is_default"] is False

        login = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "temporary-password"},
        )
        assert login.status_code == 200, login.text
        assert login.json()["roles"] == ["designer", "reader", "reviewer"]
        assert login.json()["permissions"] == ["item.author", "revision.review"]
        session = client.get(
            "/api/v1/session",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        assert session.status_code == 200
        assert session.json()["roles"] == ["designer", "reader", "reviewer"]

        # A role the group does not offer cannot be granted there.
        refused = client.post(
            f"/api/v1/admin/groups/{mechanical['id']}/members",
            headers=AUTH,
            json={"user_id": created.json()["id"], "role": "reviewer"},
        )
        assert refused.status_code == 422
        # Deactivating a group removes the roles held through it.
        client.patch(
            f"/api/v1/admin/groups/{electrical['id']}", headers=AUTH, json={"is_active": False}
        )
        session = client.get(
            "/api/v1/session",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        assert session.json()["roles"] == ["designer", "reader"]


def test_administrator_can_revoke_user_sessions_and_read_activity() -> None:
    username = f"revoke-user-{uuid.uuid4()}"
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/admin/users",
            headers=AUTH,
            json={
                "username": username,
                "display_name": "Revoked Session User",
                "password": "temporary-password",
            },
        )
        assert created.status_code == 201, created.text
        login = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "temporary-password"},
        )
        assert login.status_code == 200, login.text
        token_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        assert client.get("/api/v1/session", headers=token_headers).status_code == 200

        revoked = client.post(
            f"/api/v1/admin/users/{created.json()['id']}/sessions/revoke", headers=AUTH
        )
        assert revoked.status_code == 204, revoked.text
        assert client.get("/api/v1/session", headers=token_headers).status_code == 401
        activity = client.get(
            f"/api/v1/admin/users/{created.json()['id']}/activity", headers=AUTH
        )
        assert activity.status_code == 200, activity.text
        assert any(row["action"] == "user.sessions_revoked" for row in activity.json())


def test_administrator_can_unlock_user_account() -> None:
    username = f"locked-user-{uuid.uuid4()}"
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/admin/users",
            headers=AUTH,
            json={
                "username": username,
                "display_name": "Locked User",
                "password": "temporary-password",
            },
        )
        assert created.status_code == 201, created.text
        user_id = uuid.UUID(created.json()["id"])
        with SessionLocal() as db:
            user = db.get(User, user_id)
            assert user is not None
            user.failed_login_attempts = 5
            user.locked_until = datetime.now(UTC) + timedelta(minutes=15)
            db.commit()

        unlocked = client.post(f"/api/v1/admin/users/{user_id}/unlock", headers=AUTH)
        assert unlocked.status_code == 204, unlocked.text
        with SessionLocal() as db:
            user = db.get(User, user_id)
            assert user is not None
            assert user.failed_login_attempts == 0
            assert user.locked_until is None
        activity = client.get(f"/api/v1/admin/users/{user_id}/activity", headers=AUTH)
        assert activity.status_code == 200
        assert any(row["action"] == "user.unlocked" for row in activity.json())


def _active_administrators(db):
    return list(
        db.scalars(
            select(User).where(
                User.is_active.is_(True), holds_permission_condition("system.administer")
            )
        )
    )


def _remove_access(client, headers, user_id, change):
    """Remove a user's administrator access by deactivating them or removing the membership."""
    if change == "deactivate":
        return client.patch(
            f"/api/v1/admin/users/{user_id}", headers=headers, json={"is_active": False}
        )
    with SessionLocal() as db:
        group_id = ensure_system_group(db, user_id).id
        db.commit()
    return client.delete(
        f"/api/v1/admin/groups/{group_id}/members/{user_id}/administrator", headers=headers
    )


@pytest.fixture
def administrators():
    with SessionLocal() as db:
        existing = _active_administrators(db)
        restore_ids = [user.id for user in existing]
        for user in existing:
            user.is_active = False
        pair = [
            User(
                external_subject=f"admin-guard-{uuid.uuid4()}",
                display_name="Guard test",
                is_active=True,
            )
            for _ in range(2)
        ]
        db.add_all(pair)
        db.flush()
        group = ensure_system_group(db, pair[0].id)
        for user in pair:
            grant_roles(db, user, group, ["administrator"])
        db.commit()
        identities = [
            (
                user.id,
                {
                    "Authorization": "Bearer "
                    + create_access_token(
                        Principal(
                            subject=user.external_subject,
                            display_name=user.display_name,
                            roles=("administrator",),
                        )
                    )
                },
            )
            for user in pair
        ]
    try:
        yield identities
    finally:
        with SessionLocal() as db:
            for user_id in restore_ids:
                db.get(User, user_id).is_active = True
            for user_id, _ in identities:
                db.get(User, user_id).is_active = False
            db.commit()


@pytest.mark.parametrize("change", ["deactivate", "remove_membership"])
def test_last_administrator_and_self_access_are_protected(administrators, change):
    (first, headers), (second, _) = administrators
    with TestClient(app) as client:
        self_change = _remove_access(client, headers, first, change)
        assert self_change.status_code == 409
        assert "own" in self_change.json()["detail"]
        assert _remove_access(client, headers, second, "deactivate").status_code == 200
    with SessionLocal() as db:
        assert [user.id for user in _active_administrators(db)] == [first]


def test_last_administrator_cannot_be_removed_through_the_group(administrators):
    (first, headers), (second, _) = administrators
    with TestClient(app) as client:
        assert _remove_access(client, headers, second, "remove_membership").status_code == 204
        with SessionLocal() as db:
            group_id = ensure_system_group(db, first).id
        deactivate_group = client.patch(
            f"/api/v1/admin/groups/{group_id}", headers=headers, json={"is_active": False}
        )
        assert deactivate_group.status_code == 409
        assert "administrator must remain" in deactivate_group.json()["detail"]


@pytest.mark.parametrize("change", ["deactivate", "remove_membership"])
def test_concurrent_mutual_access_removal_preserves_an_administrator(administrators, change):
    barrier = Barrier(2)

    def remove(index):
        _, headers = administrators[index]
        target, _ = administrators[1 - index]
        with TestClient(app) as client:
            barrier.wait(timeout=10)
            return _remove_access(client, headers, target, change).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(remove, [0, 1]))
    assert sum(code in {200, 204} for code in statuses) == 1
    assert any(code in {401, 403, 409} for code in statuses)
    with SessionLocal() as db:
        assert len(_active_administrators(db)) == 1
