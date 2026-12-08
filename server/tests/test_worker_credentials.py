"""Per-worker credentials: outbound keys bind to one worker, heartbeats bind to one type."""

import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import Settings, get_settings
from modelryx.core.worker_credentials import (
    heartbeat_key_matches,
    outbound_worker_headers,
    outbound_worker_key,
    worker_origin,
)
from modelryx.services import external_workers
from pydantic import ValidationError

STEP_KEY = "step-server-key-" + "s" * 24
STEP_HEARTBEAT = "step-heartbeat-key-" + "h" * 24
INVENTOR_KEY = "inventor-server-key-" + "i" * 24
INVENTOR_HEARTBEAT = "inventor-heartbeat-key-" + "j" * 24
SHARED = "legacy-shared-worker-key-" + "k" * 24


def settings(**values) -> Settings:
    base = {
        "internal_worker_key": None,
        "step_worker_key": None,
        "step_heartbeat_key": None,
        "cad_worker_keys": {},
        "worker_heartbeat_keys": {},
        "step_worker_url": "http://step-worker:8080",
    }
    return get_settings().model_copy(update={**base, **values})


def test_worker_origin_normalizes_scheme_host_and_default_port() -> None:
    assert worker_origin("HTTP://Inventor-Host:5091/api/") == "http://inventor-host:5091"
    assert worker_origin("https://worker.example") == "https://worker.example:443"
    assert worker_origin("http://[::1]:8090") == "http://[::1]:8090"
    assert worker_origin("ftp://worker") is None
    assert worker_origin("not a url") is None
    assert worker_origin(None) is None


def test_outbound_keys_bind_to_their_worker_origin() -> None:
    config = settings(
        step_worker_key=STEP_KEY,
        cad_worker_keys={"http://inventor-host:5091": INVENTOR_KEY},
    )
    assert outbound_worker_key(config, "http://step-worker:8080/") == STEP_KEY
    assert outbound_worker_key(config, "http://INVENTOR-host:5091/x") == INVENTOR_KEY
    # Another port or host on the same machine is a different worker and gets nothing.
    assert outbound_worker_key(config, "http://inventor-host:5092") is None
    assert outbound_worker_key(config, "http://attacker.example:5091") is None
    with pytest.raises(RuntimeError, match="No worker key"):
        outbound_worker_headers(config, "http://attacker.example:5091")


def test_shared_key_remains_the_fallback_for_single_key_installs() -> None:
    legacy = settings(internal_worker_key=SHARED)
    assert outbound_worker_key(legacy, "http://step-worker:8080") == SHARED
    assert outbound_worker_key(legacy, "http://inventor-host:5091") == SHARED
    assert heartbeat_key_matches(legacy, "STEP", SHARED)

    mixed = settings(internal_worker_key=SHARED, step_worker_key=STEP_KEY)
    assert outbound_worker_key(mixed, "http://step-worker:8080") == STEP_KEY
    assert outbound_worker_key(mixed, "http://inventor-host:5091") == SHARED


def test_heartbeat_keys_only_report_for_their_worker_type() -> None:
    config = settings(
        step_heartbeat_key=STEP_HEARTBEAT,
        worker_heartbeat_keys={"inventor": [INVENTOR_HEARTBEAT, "next-" + INVENTOR_HEARTBEAT]},
    )
    assert heartbeat_key_matches(config, "STEP", STEP_HEARTBEAT)
    assert heartbeat_key_matches(config, "INVENTOR", INVENTOR_HEARTBEAT)
    assert heartbeat_key_matches(config, "INVENTOR", "next-" + INVENTOR_HEARTBEAT)
    assert not heartbeat_key_matches(config, "STEP", INVENTOR_HEARTBEAT)
    assert not heartbeat_key_matches(config, "INVENTOR", STEP_HEARTBEAT)
    assert not heartbeat_key_matches(config, "GENERAL", STEP_HEARTBEAT)
    assert not heartbeat_key_matches(config, "STEP", None)
    assert not heartbeat_key_matches(config, "STEP", "")


def test_heartbeat_endpoint_rejects_a_key_for_another_worker_type() -> None:
    config = settings(worker_heartbeat_keys={"INVENTOR": INVENTOR_HEARTBEAT})
    app.dependency_overrides[get_settings] = lambda: config
    try:
        client = TestClient(app)
        payload = {
            "worker_type": "STEP",
            "machine_name": f"spoof-{uuid.uuid4()}",
            "worker_version": "1.0.0",
        }
        spoofed = client.put(
            "/api/v1/workers/heartbeat",
            headers={"X-Modelryx-Worker-Key": INVENTOR_HEARTBEAT},
            json=payload,
        )
        assert spoofed.status_code == 401
        own = client.put(
            "/api/v1/workers/heartbeat",
            headers={"X-Modelryx-Worker-Key": INVENTOR_HEARTBEAT},
            json={**payload, "worker_type": "INVENTOR"},
        )
        assert own.status_code == 204, own.text
    finally:
        app.dependency_overrides.pop(get_settings, None)


def test_settings_parse_worker_keys_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("MODELRYX_STEP_WORKER_KEY", STEP_KEY)
    monkeypatch.setenv(
        "MODELRYX_CAD_WORKER_KEYS", json.dumps({"http://inventor-host:5091": INVENTOR_KEY})
    )
    monkeypatch.setenv("MODELRYX_WORKER_HEARTBEAT_KEYS", '{"INVENTOR": ["a", "b"]}')
    parsed = Settings()
    assert parsed.step_worker_key == STEP_KEY
    assert parsed.cad_worker_keys == {"http://inventor-host:5091": INVENTOR_KEY}
    assert parsed.worker_heartbeat_keys == {"INVENTOR": ["a", "b"]}

    monkeypatch.setenv("MODELRYX_CAD_WORKER_KEYS", '{"http://inventor-host:5091/jobs": "x"}')
    with pytest.raises(ValidationError, match="worker origin"):
        Settings()


def production(**values) -> dict:
    return {
        "environment": "production",
        "jwt_secret": "production-jwt-secret-" + "q" * 24,
        "bootstrap_admin_password": "Admin-password-Xy7!",
        "internal_worker_key": None,
        "step_worker_url": "http://step-worker:8080",
        **values,
    }


def test_production_accepts_dedicated_keys_without_a_shared_key() -> None:
    Settings(
        **production(
            step_worker_key=STEP_KEY,
            step_heartbeat_key=STEP_HEARTBEAT,
            cad_worker_keys={"http://inventor-host:5091": INVENTOR_KEY},
            worker_heartbeat_keys={"INVENTOR": INVENTOR_HEARTBEAT},
        )
    )
    Settings(**production(internal_worker_key=SHARED))


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({}, "STEP worker key"),
        ({"step_worker_key": "short"}, "MODELRYX_STEP_WORKER_KEY"),
        ({"step_worker_key": "replace-" + "x" * 40}, "MODELRYX_STEP_WORKER_KEY"),
        (
            {"step_worker_key": STEP_KEY, "step_heartbeat_key": STEP_KEY},
            "different key for each worker credential",
        ),
        (
            {
                "step_worker_key": STEP_KEY,
                "cad_worker_keys": {"http://inventor-host:5091": "too-short"},
            },
            "http://inventor-host:5091",
        ),
    ],
)
def test_production_rejects_weak_missing_or_reused_worker_keys(values, message) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(**production(**values))


def test_configured_cad_worker_discovery_sends_only_that_workers_key(monkeypatch) -> None:
    sent: list[tuple[str, str | None]] = []

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, headers):
            sent.append((url, headers.get("X-Modelryx-Worker-Key")))
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(external_workers.httpx, "Client", Client)
    monkeypatch.setattr(external_workers, "registered_workers", lambda _db: [])
    monkeypatch.setattr(
        "modelryx.services.cad_worker_settings.configured_url",
        lambda _db, _key, default: "http://inventor-host:5091",
    )
    config = settings(
        step_worker_key=STEP_KEY,
        cad_worker_keys={"http://inventor-host:5091": INVENTOR_KEY},
    )
    assert external_workers.discover_workers(object(), config) == []
    assert sent == [("http://inventor-host:5091/api/v1/capabilities", INVENTOR_KEY)]

    sent.clear()
    unkeyed = settings(step_worker_key=STEP_KEY)
    assert external_workers.discover_workers(object(), unkeyed) == []
    assert sent == []
