import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import hash_password
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.core.sessions import COOKIE_NAME, CSRF_HEADER, ROTATION_GRACE
from modelryx.models import AuthSession, LoginAttempt, User
from pydantic import ValidationError
from sqlalchemy import delete, select, update

PASSWORD = "correct horse battery staple"
ORIGIN = "http://localhost:5173"
SESSION_HEADERS = {CSRF_HEADER: "1", "Origin": ORIGIN}


def _client() -> TestClient:
    value = uuid.uuid4().int
    return TestClient(app, client=(f"203.0.113.{value % 250 + 1}", 50000))


@pytest.fixture
def account():
    username = f"session-{uuid.uuid4().hex[:12]}"
    with SessionLocal() as db:
        db.add(
            User(
                external_subject=username,
                display_name="Session Test",
                role="engineer",
                password_hash=hash_password(PASSWORD),
                is_active=True,
                auth_version=0,
            )
        )
        db.commit()
    try:
        yield username
    finally:
        with SessionLocal() as db:
            db.execute(delete(LoginAttempt).where(LoginAttempt.username == username))
            db.execute(delete(User).where(User.external_subject == username))
            db.commit()


def _session_login(client: TestClient, username: str):
    return client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD, "session": True},
        headers=SESSION_HEADERS,
    )


def _refresh(client: TestClient, cookie: str | None = None):
    if cookie is not None:
        client.cookies.set(COOKIE_NAME, cookie, path="/api/v1/auth")
    return client.post("/api/v1/auth/refresh", headers=SESSION_HEADERS)


def _set_cookie(response) -> str:
    return "; ".join(response.headers.get_list("set-cookie"))


def test_plain_login_is_unchanged_for_scripts(account) -> None:
    client = _client()
    response = client.post("/api/v1/auth/login", json={"username": account, "password": PASSWORD})
    assert response.status_code == 200
    assert response.json()["expires_in"] == get_settings().jwt_expiry_minutes * 60
    assert "set-cookie" not in response.headers
    token = response.json()["access_token"]
    session = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
    assert session.status_code == 200


def test_session_login_sets_httponly_cookie_and_short_token(account) -> None:
    client = _client()
    response = _session_login(client, account)
    assert response.status_code == 200
    body = response.json()
    assert body["expires_in"] == get_settings().session_access_token_minutes * 60
    cookie = _set_cookie(response)
    assert f"{COOKIE_NAME}=" in cookie
    assert "HttpOnly" in cookie
    assert "Path=/api/v1/auth" in cookie
    assert "SameSite=strict" in cookie
    assert "Secure" not in cookie  # plain HTTP test client
    assert response.headers["Cache-Control"] == "no-store"
    session = client.get(
        "/api/v1/session", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert session.status_code == 200


def test_session_login_requires_session_header(account) -> None:
    client = _client()
    response = client.post(
        "/api/v1/auth/login",
        json={"username": account, "password": PASSWORD, "session": True},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


def test_session_calls_reject_unknown_origins(account) -> None:
    client = _client()
    assert _session_login(client, account).status_code == 200
    response = client.post(
        "/api/v1/auth/refresh", headers={CSRF_HEADER: "1", "Origin": "https://evil.example"}
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("peer", "origin", "accepted"),
    [
        ("10.213.47.2", "https://pdm.example", True),
        ("10.213.47.2", "http://pdm.example", False),
        ("10.213.47.2", "https://evil.example", False),
        # Anyone else could send the header, so it does not count.
        ("203.0.113.9", "https://pdm.example", False),
    ],
)
def test_trusted_https_proxy_shares_its_origin_with_the_api(peer, origin, accepted) -> None:
    settings = Settings(trusted_proxies=["10.213.47.2"], cors_origins=[ORIGIN])
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        response = TestClient(app, base_url="http://pdm.example", client=(peer, 50000)).post(
            "/api/v1/auth/refresh",
            headers={CSRF_HEADER: "1", "Origin": origin, "X-Forwarded-Proto": "https"},
        )
    finally:
        app.dependency_overrides.pop(get_settings)
    # Without a cookie, an accepted request only learns that there is no session.
    assert response.status_code == (401 if accepted else 403)


def test_refresh_rotates_cookie_and_returns_token(account) -> None:
    client = _client()
    first = _session_login(client, account).cookies[COOKIE_NAME]
    response = _refresh(client)
    assert response.status_code == 200
    second = response.cookies[COOKIE_NAME]
    assert second and second != first
    token = response.json()["access_token"]
    session = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
    assert session.json()["subject"] == account
    assert _refresh(client).status_code == 200


def test_concurrent_refresh_with_previous_token_is_allowed_briefly(account) -> None:
    client = _client()
    first = _session_login(client, account).cookies[COOKIE_NAME]
    rotated = _refresh(client)
    assert rotated.status_code == 200
    other_tab = _client()
    again = _refresh(other_tab, first)
    assert again.status_code == 200
    assert COOKIE_NAME not in again.cookies  # keeps the cookie the first tab already set
    assert _refresh(client).status_code == 200


def test_replayed_old_token_after_grace_revokes_session(account) -> None:
    client = _client()
    first = _session_login(client, account).cookies[COOKIE_NAME]
    assert _refresh(client).status_code == 200
    with SessionLocal() as db:
        user_id = db.scalar(select(User.id).where(User.external_subject == account))
        db.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user_id)
            .values(rotated_at=datetime.now(UTC) - ROTATION_GRACE - timedelta(seconds=1))
        )
        db.commit()
    replay = _refresh(_client(), first)
    assert replay.status_code == 401
    assert f'{COOKIE_NAME}=""' in _set_cookie(replay)
    # The legitimate holder is signed out too, because the cookie may have been copied.
    assert _refresh(client).status_code == 401


def test_logout_revokes_session_and_clears_cookie(account) -> None:
    client = _client()
    cookie = _session_login(client, account).cookies[COOKIE_NAME]
    response = client.post("/api/v1/auth/logout", headers=SESSION_HEADERS)
    assert response.status_code == 204
    assert f'{COOKIE_NAME}=""' in _set_cookie(response)
    assert _refresh(_client(), cookie).status_code == 401


def test_password_change_or_disable_ends_session(account) -> None:
    client = _client()
    cookie = _session_login(client, account).cookies[COOKIE_NAME]
    with SessionLocal() as db:
        db.execute(update(User).where(User.external_subject == account).values(auth_version=1))
        db.commit()
    assert _refresh(_client(), cookie).status_code == 401


def test_idle_session_expires(account) -> None:
    client = _client()
    cookie = _session_login(client, account).cookies[COOKIE_NAME]
    hours = get_settings().session_idle_hours
    with SessionLocal() as db:
        user_id = db.scalar(select(User.id).where(User.external_subject == account))
        db.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user_id)
            .values(last_used_at=datetime.now(UTC) - timedelta(hours=hours, seconds=1))
        )
        db.commit()
    assert _refresh(_client(), cookie).status_code == 401


def test_refresh_without_cookie_is_unauthorized() -> None:
    assert _refresh(_client()).status_code == 401


def test_refresh_token_is_stored_hashed(account) -> None:
    client = _client()
    cookie = _session_login(client, account).cookies[COOKIE_NAME]
    with SessionLocal() as db:
        user_id = db.scalar(select(User.id).where(User.external_subject == account))
        stored = db.scalar(select(AuthSession.token_hash).where(AuthSession.user_id == user_id))
    assert stored and stored != cookie and len(stored) == 64


def test_api_responses_carry_security_headers() -> None:
    response = _client().get("/api/v1/session")
    assert response.status_code == 401
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    assert "Strict-Transport-Security" not in response.headers


def test_samesite_none_requires_secure_cookie() -> None:
    with pytest.raises(ValidationError):
        Settings(session_cookie_samesite="none", session_cookie_secure=False)
