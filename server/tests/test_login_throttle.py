import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import hash_password
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.core.login_throttle import client_address, record_attempt
from modelryx.models import AuditLog, LoginAttempt, User
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from starlette.requests import Request

PASSWORD = "correct horse battery staple"


def _address() -> str:
    # A fresh documentation-range address per client keeps tests independent of each other.
    value = uuid.uuid4().int
    return f"198.51.{value % 250}.{(value >> 8) % 250 + 1}"


def _client(address: str | None = None) -> TestClient:
    return TestClient(app, client=(address or _address(), 50000))


def _login(client: TestClient, username: str, password: str):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


@pytest.fixture
def account():
    username = f"throttle-{uuid.uuid4().hex[:12]}"
    with SessionLocal() as db:
        user = User(
            external_subject=username,
            display_name="Throttle Test",
            role="engineer",
            password_hash=hash_password(PASSWORD),
            is_active=True,
            auth_version=0,
        )
        db.add(user)
        db.commit()
    try:
        yield username
    finally:
        with SessionLocal() as db:
            db.execute(delete(LoginAttempt).where(LoginAttempt.username.like("throttle-%")))
            user_id = db.scalar(select(User.id).where(User.external_subject == username))
            db.execute(delete(AuditLog).where(AuditLog.actor_id == user_id))
            db.execute(delete(User).where(User.id == user_id))
            db.commit()


@pytest.fixture
def limits():
    def apply(**values):
        settings = get_settings().model_copy(update=values)
        app.dependency_overrides[get_settings] = lambda: settings
        return settings

    try:
        yield apply
    finally:
        app.dependency_overrides.pop(get_settings, None)


def _user(username: str) -> User:
    with SessionLocal() as db:
        return db.scalar(select(User).where(User.external_subject == username))


def test_login_returns_a_usable_jwt(account) -> None:
    client = _client()
    response = _login(client, account, PASSWORD)
    assert response.status_code == 200
    assert _user(account).last_login_at is not None
    token = response.json()["access_token"]
    session = client.get("/api/v1/session", headers={"Authorization": f"Bearer {token}"})
    assert session.status_code == 200
    assert session.json()["subject"] == account


def test_failures_from_one_client_throttle_that_client_only(account, limits) -> None:
    limits(login_max_failures_per_account_and_ip=5, login_account_lock_failures=100)
    attacker = _client()
    for _ in range(5):
        assert _login(attacker, account, "wrong-password").status_code == 401

    throttled = _login(attacker, account, PASSWORD)
    assert throttled.status_code == 429
    assert 0 < int(throttled.headers["Retry-After"]) <= 15 * 60
    assert "Try again in" in throttled.json()["detail"]

    # The account owner, on another address, is not affected.
    assert _login(_client(), account, PASSWORD).status_code == 200


def test_unknown_usernames_are_throttled_the_same_way(limits) -> None:
    limits(login_max_failures_per_account_and_ip=3)
    attacker = _client()
    ghost = f"throttle-ghost-{uuid.uuid4().hex[:8]}"
    try:
        for _ in range(3):
            assert _login(attacker, ghost, "wrong-password").status_code == 401
        assert _login(attacker, ghost, "wrong-password").status_code == 429
    finally:
        with SessionLocal() as db:
            db.execute(delete(LoginAttempt).where(LoginAttempt.username == ghost))
            db.commit()


def test_many_failures_from_one_address_throttle_every_account(account, limits) -> None:
    limits(login_max_failures_per_ip=4, login_max_failures_per_account_and_ip=100)
    attacker = _client()
    for index in range(4):
        response = _login(attacker, f"throttle-spray-{uuid.uuid4().hex[:8]}-{index}", "guess")
        assert response.status_code == 401
    assert _login(attacker, account, PASSWORD).status_code == 429
    assert _login(_client(), account, PASSWORD).status_code == 200


def test_account_lock_does_not_block_a_known_client(account, limits) -> None:
    limits(
        login_max_failures_per_account_and_ip=100,
        login_max_failures_per_ip=100,
        login_account_lock_failures=3,
    )
    owner = _client()
    assert _login(owner, account, PASSWORD).status_code == 200

    attacker = _client()
    for _ in range(3):
        assert _login(attacker, account, "wrong-password").status_code == 401
    assert _user(account).locked_until is not None

    # The lock refuses correct passwords from the attacker and from new addresses ...
    assert _login(attacker, account, PASSWORD).status_code == 401
    assert _login(_client(), account, PASSWORD).status_code == 401
    # ... but the owner's known address still signs in, and the lock stays for the others.
    assert _login(owner, account, PASSWORD).status_code == 200
    assert _user(account).locked_until is not None
    assert _login(attacker, account, PASSWORD).status_code == 401


def test_expired_lock_lets_any_client_sign_in(account, limits) -> None:
    limits(login_max_failures_per_account_and_ip=100, login_account_lock_failures=2)
    attacker = _client()
    for _ in range(2):
        assert _login(attacker, account, "wrong-password").status_code == 401
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == account))
        assert user.locked_until is not None
        user.locked_until = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()

    assert _login(_client(), account, PASSWORD).status_code == 200
    user = _user(account)
    assert user.locked_until is None
    assert user.failed_login_attempts == 0


def test_known_client_period_zero_disables_the_bypass(account, limits) -> None:
    limits(
        login_max_failures_per_account_and_ip=100,
        login_account_lock_failures=2,
        login_known_client_days=0,
    )
    owner = _client()
    assert _login(owner, account, PASSWORD).status_code == 200
    attacker = _client()
    for _ in range(2):
        assert _login(attacker, account, "wrong-password").status_code == 401
    assert _login(owner, account, PASSWORD).status_code == 401


def test_old_attempts_are_pruned(account) -> None:
    settings = get_settings()
    address = _address()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.add(
            LoginAttempt(
                attempted_at=now - timedelta(days=2),
                client_ip=address,
                username=account,
                succeeded=False,
            )
        )
        db.commit()
        record_attempt(
            db, settings, username=account, client_ip=address, user=None, succeeded=False, now=now
        )
        db.commit()
        remaining = db.scalar(
            select(func.count()).select_from(LoginAttempt).where(LoginAttempt.client_ip == address)
        )
    assert remaining == 1


def _request(peer: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "client": (peer, 1234), "headers": headers})


def test_forwarded_header_is_ignored_unless_the_peer_is_a_trusted_proxy() -> None:
    untrusted = Settings(trusted_proxies=[])
    assert client_address(_request("203.0.113.9", "192.0.2.1"), untrusted) == "203.0.113.9"

    trusted = Settings(trusted_proxies=["172.16.0.0/12", "127.0.0.1"])
    assert client_address(_request("203.0.113.9", "192.0.2.1"), trusted) == "203.0.113.9"
    assert client_address(_request("172.18.0.1", "192.0.2.1"), trusted) == "192.0.2.1"
    # A client-supplied entry on the left cannot override the address the proxy appended.
    assert client_address(_request("172.18.0.1", "10.9.9.9, 192.0.2.1"), trusted) == "192.0.2.1"
    # Chained trusted proxies are skipped.
    assert client_address(_request("127.0.0.1", "192.0.2.1, 172.18.0.5"), trusted) == "192.0.2.1"
    # No header: the proxy itself is all we know.
    assert client_address(_request("172.18.0.1"), trusted) == "172.18.0.1"


def test_trusted_proxies_must_be_addresses_or_ranges() -> None:
    with pytest.raises(ValidationError):
        Settings(trusted_proxies=["proxy.example.com"])


@pytest.mark.parametrize(
    "request_id",
    ["x" * 65, "x" * 5000, "a b", "<script>"],
    ids=["too long", "far too long", "space", "markup"],
)
def test_an_unusable_request_id_cannot_prevent_the_account_lock(
    account, limits, request_id
) -> None:
    limits(
        login_max_failures_per_account_and_ip=100,
        login_max_failures_per_ip=100,
        login_account_lock_failures=3,
    )
    attacker = _client()
    attacker.headers["X-Request-ID"] = request_id
    for _ in range(3):
        response = _login(attacker, account, "wrong-password")
        assert response.status_code == 401
        assert uuid.UUID(response.headers["X-Request-ID"])
    assert _user(account).locked_until is not None
    assert _login(attacker, account, PASSWORD).status_code == 401


def test_a_usable_request_id_is_kept() -> None:
    kept = "trace-1:a/b+c=" + "x" * 50
    response = _client().get("/health/live", headers={"X-Request-ID": kept})
    assert response.headers["X-Request-ID"] == kept
