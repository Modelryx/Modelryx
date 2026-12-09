import asyncio
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal, create_access_token, current_principal
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AiCapacityReservation, ApplicationSetting, AuditLog, User
from modelryx.services.ai_adapters import post_json
from modelryx.services.ai_capacity import (
    POLICY_ACTION,
    POLICY_KEY,
    REQUEST_SCOPE,
    CapacityPolicy,
    RequestScope,
    capacity_status,
    check_request,
    provider_admission,
    update_policy,
)
from modelryx.services.ai_request_context import AIRequestContextMiddleware
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError

client = TestClient(app)


@pytest.fixture
def capacity():
    with SessionLocal() as db:
        db.execute(delete(ApplicationSetting).where(ApplicationSetting.key == POLICY_KEY))
        db.execute(delete(AuditLog).where(AuditLog.action == POLICY_ACTION))
        db.execute(delete(AiCapacityReservation))
        actor_id = db.scalar(
            select(User.id).where(User.external_subject == "local-development-user")
        )
        db.commit()
    settings = get_settings().model_copy(update={"ai_provider_limits_enabled": True})
    yield settings, actor_id
    with SessionLocal() as db:
        db.execute(delete(ApplicationSetting).where(ApplicationSetting.key == POLICY_KEY))
        db.execute(delete(AuditLog).where(AuditLog.action == POLICY_ACTION))
        db.execute(delete(AiCapacityReservation))
        db.commit()


@contextmanager
def caller(subject):
    context = RequestScope(subject, time.monotonic() + 30)
    token = REQUEST_SCOPE.set(context)
    try:
        yield context
    finally:
        REQUEST_SCOPE.reset(token)


def test_shared_concurrency_and_actor_slots_across_independent_connections(capacity):
    settings, actor_id = capacity
    policy = CapacityPolicy(concurrency=2, actor_concurrency=1)
    update_policy(settings, policy, actor_id)
    entered, finish = threading.Event(), threading.Event()

    def other_replica():
        with caller("second-user"), provider_admission(settings, 10, 10, "chat"):
            entered.set()
            assert finish.wait(5)

    with caller("first-user"), provider_admission(settings, 10, 10, "chat"):
        with pytest.raises(HTTPException) as same_actor:
            with provider_admission(settings, 10, 10, "chat"):
                pytest.fail("Per-actor capacity was exceeded")
        assert same_actor.value.status_code == 429
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(other_replica)
            try:
                assert entered.wait(5)
                with caller("third-user"), pytest.raises(HTTPException) as global_limit:
                    with provider_admission(settings, 10, 10, "chat"):
                        pytest.fail("Deployment capacity was exceeded")
                assert global_limit.value.status_code == 429
                assert global_limit.value.headers["Retry-After"]
                with pytest.raises(HTTPException) as changed:
                    update_policy(settings, CapacityPolicy(), actor_id)
                assert changed.value.status_code == 409
            finally:
                finish.set()
            task.result(timeout=5)
    update_policy(settings, CapacityPolicy(), actor_id)
    assert capacity_status(settings)["reserved_today"]["calls"] == 2


@pytest.mark.parametrize(
    "limits",
    [
        {"daily_calls": 1, "actor_daily_calls": 1},
        {"daily_input_bytes": 10, "actor_daily_input_bytes": 10},
        {"daily_output_tokens": 10, "actor_daily_output_tokens": 10},
    ],
)
def test_daily_reservations_are_atomic_and_failures_do_not_refund_unknown_usage(capacity, limits):
    settings, actor_id = capacity
    update_policy(settings, CapacityPolicy(**limits), actor_id)
    with caller("user"):
        with pytest.raises(RuntimeError):
            with provider_admission(settings, 6, 6, "chat"):
                raise RuntimeError("private provider body")
        with pytest.raises(HTTPException) as budget:
            with provider_admission(settings, 6, 6, "chat"):
                pytest.fail("Daily quota was exceeded")
        assert budget.value.status_code == 429
    with SessionLocal() as db:
        records = list(db.scalars(select(AiCapacityReservation)))
        assert [row.outcome for row in records] == ["failed"]
        assert records[0].completed_at is not None
        assert "private provider body" not in json.dumps(
            [{**row.usage_json, "kind": row.kind, "request": row.request_id} for row in records]
        )
        assert not db.scalar(select(AuditLog.id).where(AuditLog.action.like("ai.provider.%")))
    assert capacity_status(settings)["reserved_today"]["calls"] == 1


def test_transport_caps_payloads_responses_and_keeps_usage_separate(capacity, monkeypatch):
    settings, actor_id = capacity
    update_policy(
        settings, CapacityPolicy(max_request_bytes=1024, max_response_bytes=1024), actor_id
    )
    calls = []

    def response(request, timeout):
        calls.append(timeout)
        return io.BytesIO(
            json.dumps(
                {
                    "choices": [],
                    "usage": {
                        "total_tokens": 7,
                        "completion_tokens": 3,
                        "provider_secret": "omit",
                        "input_tokens": True,
                    },
                }
            ).encode()
        )

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", response)
    with caller("user"):
        post_json(
            "https://provider.test",
            {"message": "private"},
            {},
            10,
            settings=settings,
            output_tokens=20,
        )
        with pytest.raises(HTTPException) as too_large:
            post_json(
                "https://provider.test",
                {"message": "private" * 1024},
                {},
                10,
                settings=settings,
                output_tokens=20,
            )
        assert too_large.value.status_code == 413
        assert len(calls) == 1
        monkeypatch.setattr(
            "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
            lambda *_args, **_kwargs: io.BytesIO(b"x" * 2048),
        )
        with pytest.raises(HTTPException) as oversized:
            post_json("https://provider.test", {}, {}, 10, settings=settings)
        assert oversized.value.status_code == 502
    with SessionLocal() as db:
        completed = list(
            db.scalars(
                select(AiCapacityReservation.usage_json).where(
                    AiCapacityReservation.outcome == "completed"
                )
            )
        )
        assert {"total_tokens": 7, "completion_tokens": 3} in completed
        assert "private" not in json.dumps(completed)
    assert capacity_status(settings)["reserved_today"]["output_tokens"] == 20


def test_request_call_cap_deadline_and_cancellation_prevent_new_provider_work(
    capacity, monkeypatch
):
    settings, _ = capacity
    settings = settings.model_copy(update={"ai_provider_max_calls_per_request": 1})
    calls = []
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
        lambda *_args, **kwargs: calls.append(kwargs["timeout"]) or io.BytesIO(b"{}"),
    )
    with caller("user") as scope:
        scope.deadline = time.monotonic() + 2
        post_json("https://provider.test", {}, {}, 10, settings=settings)
        assert calls[0] <= 2
        with pytest.raises(HTTPException) as limit:
            post_json("https://provider.test", {}, {}, 10, settings=settings)
        assert limit.value.status_code == 429
        scope.cancelled.set()
        with pytest.raises(HTTPException) as cancelled:
            post_json("https://provider.test", {}, {}, 10, settings=settings)
        assert cancelled.value.status_code == 499
        scope.cancelled.clear()
        scope.deadline = time.monotonic() - 1
        with pytest.raises(HTTPException) as deadline:
            post_json("https://provider.test", {}, {}, 10, settings=settings)
        assert deadline.value.status_code == 504
    assert len(calls) == 1


def test_disconnect_monitor_preserves_body_and_binds_the_authenticated_header():
    first = create_access_token(Principal("first", "First", "administrator"))
    second = create_access_token(Principal("second", "Second", "administrator"))

    async def exercise():
        messages = iter(
            [
                {"type": "http.request", "body": b"hello", "more_body": True},
                {"type": "http.request", "body": b"world", "more_body": False},
                {"type": "http.disconnect"},
            ]
        )

        async def receive():
            return next(messages)

        async def downstream(scope, recv, send):
            assert (await recv())["body"] == b"hello"
            assert (await recv())["body"] == b"world"
            assert (await recv())["type"] == "http.disconnect"
            assert (await recv())["type"] == "http.disconnect"
            assert REQUEST_SCOPE.get().subject == "first"
            with pytest.raises(HTTPException) as cancelled:
                check_request()
            assert cancelled.value.status_code == 499

        await AIRequestContextMiddleware(downstream)(
            {
                "type": "http",
                "headers": [
                    (b"authorization", f"Bearer {first}".encode()),
                    (b"authorization", f"Bearer {second}".encode()),
                ],
            },
            receive,
            None,
        )
        assert REQUEST_SCOPE.get() is None

    asyncio.run(exercise())


def test_crashed_process_releases_slots_without_resetting_reserved_budget(capacity):
    settings, actor_id = capacity
    update_policy(settings, CapacityPolicy(concurrency=1, actor_concurrency=1), actor_id)
    script = """
import os, time
from modelryx.core.config import get_settings
from modelryx.services.ai_capacity import REQUEST_SCOPE, RequestScope, provider_admission
REQUEST_SCOPE.set(RequestScope('crashed-user', time.monotonic() + 30))
reservation = provider_admission(get_settings(), 1, 1, 'chat')
reservation.__enter__()
os._exit(0)
"""
    task_env = dict(os.environ)
    task_env["MODELRYX_AI_PROVIDER_LIMITS_ENABLED"] = "true"
    task_env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src" / "server")
    subprocess.run(
        [sys.executable, "-c", script], env=task_env, check=True, timeout=15, capture_output=True
    )
    with caller("crashed-user"), provider_admission(settings, 1, 1, "chat"):
        pass
    assert capacity_status(settings)["reserved_today"]["calls"] == 2


def test_capacity_management_requires_administrator(capacity, monkeypatch):
    assert client.get("/api/v1/ai/capacity").status_code == 401
    result = client.put("/api/v1/ai/capacity", headers=AUTH, json=CapacityPolicy().model_dump())
    assert result.status_code == 200, result.text
    assert client.get("/api/v1/ai/capacity", headers=AUTH).json()["policy"]["concurrency"] == 4
    monkeypatch.setitem(
        app.dependency_overrides, current_principal, lambda: Principal("reader", "Reader", "viewer")
    )
    assert client.get("/api/v1/ai/capacity", headers=AUTH).status_code == 403
    assert (
        client.put(
            "/api/v1/ai/capacity", headers=AUTH, json=CapacityPolicy().model_dump()
        ).status_code
        == 403
    )


def test_actor_daily_budget_does_not_consume_another_users_allowance(capacity):
    settings, actor_id = capacity
    update_policy(settings, CapacityPolicy(daily_calls=10, actor_daily_calls=1), actor_id)
    with caller("first"):
        with provider_admission(settings, 1, 1, "chat"):
            pass
        with pytest.raises(HTTPException) as limited:
            with provider_admission(settings, 1, 1, "chat"):
                pytest.fail("Actor quota exceeded")
        assert limited.value.status_code == 429
    with caller("second"), provider_admission(settings, 1, 1, "chat"):
        pass
    assert capacity_status(settings)["reserved_today"]["calls"] == 2


def test_storage_outage_denies_dispatch_and_policy_corruption_can_be_repaired(
    capacity, monkeypatch
):
    settings, actor_id = capacity
    calls = []
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
        lambda *_args, **_kwargs: calls.append(1),
    )
    with monkeypatch.context() as patch:

        def unavailable(_):
            raise OperationalError("storage unavailable", {}, RuntimeError("private connection"))

        patch.setattr("modelryx.services.ai_capacity.capacity_engine", unavailable)
        with pytest.raises(HTTPException) as unavailable_response:
            post_json("https://provider.test", {}, {}, 10, settings=settings)
        assert unavailable_response.value.status_code == 503
        assert unavailable_response.value.headers["Retry-After"]
        assert not calls
    update_policy(settings, CapacityPolicy(), actor_id)
    with SessionLocal() as db:
        db.get(ApplicationSetting, POLICY_KEY).value = "broken policy"
        db.commit()
    with pytest.raises(HTTPException) as corrupted:
        post_json("https://provider.test", {}, {}, 10, settings=settings)
    assert corrupted.value.status_code == 503
    assert not calls
    update_policy(settings, CapacityPolicy(), actor_id)
    assert capacity_status(settings)["policy"]["concurrency"] == 4


def test_absolute_transport_payload_limit_prevents_dispatch_even_if_shared_limits_disabled(
    monkeypatch,
):
    from unittest.mock import Mock

    dispatch = Mock()
    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", dispatch)
    with pytest.raises(HTTPException) as too_large:
        post_json(
            "https://provider.test",
            {"text": "x" * (4 * 1024**2 + 1)},
            {},
            10,
            settings=get_settings().model_copy(update={"ai_provider_limits_enabled": False}),
        )
    assert too_large.value.status_code == 413
    dispatch.assert_not_called()


def test_cancelled_request_stops_the_next_tool_round():
    from modelryx.assistant.tool_loop import run_tool_loop
    from test_ai_tools import adapter, config, registry

    model = adapter()
    tools = registry()
    with caller("user") as scope:
        scope.cancelled.set()
        result = run_tool_loop(model, tools, config(), "Find housing", {})
    model.tool_turn.assert_not_called()
    tools.execute.assert_not_called()
    assert result.warnings
