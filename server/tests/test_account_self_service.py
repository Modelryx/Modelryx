import uuid

from auth_helpers import AUTH  # noqa: F401 -- provisions the integration-test identity
from fastapi.testclient import TestClient
from modelryx.api.main import app


def _sign_in(client: TestClient, username: str, password: str) -> dict[str, str]:
    login = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_any_user_can_edit_their_own_profile_and_password() -> None:
    username = f"self-service-{uuid.uuid4()}"
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/admin/users",
            headers=AUTH,
            json={"username": username, "display_name": "Before", "password": "first-password"},
        )
        assert created.status_code == 201, created.text
        headers = _sign_in(client, username, "first-password")

        profile = client.get("/api/v1/me/profile", headers=headers)
        assert profile.json() == {
            "username": username,
            "display_name": "Before",
            "email": None,
            "email_topics": ["reviews", "releases", "processing"],
            "email_available": False,
        }
        renamed = client.patch(
            "/api/v1/me/profile", headers=headers, json={"display_name": "  After  "}
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["display_name"] == "After"
        blank = client.patch("/api/v1/me/profile", headers=headers, json={"display_name": " "})
        assert blank.status_code == 422

        wrong = client.post(
            "/api/v1/me/password",
            headers=headers,
            json={"current_password": "not-it", "new_password": "second-password"},
        )
        assert wrong.status_code == 400
        same = client.post(
            "/api/v1/me/password",
            headers=headers,
            json={"current_password": "first-password", "new_password": "first-password"},
        )
        assert same.status_code == 422
        changed = client.post(
            "/api/v1/me/password",
            headers=headers,
            json={"current_password": "first-password", "new_password": "second-password"},
        )
        assert changed.status_code == 204, changed.text

        # The old token is revoked; only the new password signs in.
        assert client.get("/api/v1/session", headers=headers).status_code == 401
        old = client.post(
            "/api/v1/auth/login", json={"username": username, "password": "first-password"}
        )
        assert old.status_code == 401
        fresh = _sign_in(client, username, "second-password")
        session = client.get("/api/v1/session", headers=fresh)
        assert session.json()["display_name"] == "After"
        activity = client.get(f"/api/v1/admin/users/{created.json()['id']}/activity", headers=AUTH)
        actions = {row["action"] for row in activity.json()}
        assert {"user.profile_updated", "user.password_changed"} <= actions
