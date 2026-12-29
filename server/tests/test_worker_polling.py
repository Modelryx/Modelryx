"""A short network failure does not end a job that a CAD worker is still doing."""

import uuid
from types import SimpleNamespace

import httpx
import pytest
from modelryx.core.config import Settings
from modelryx.services import cad_remote, worker_polling
from modelryx.services.worker_polling import STATUS_FAILURE_LIMIT, read_job_status


def poll(answers):
    waits = []
    queue = iter(answers)

    def handle(_request):
        answer = next(queue)
        if isinstance(answer, Exception):
            raise answer
        return answer

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        try:
            record = read_job_status(client, "http://worker/job", headers={}, wait=waits.append)
            return record, waits
        except Exception as error:
            return error, waits


def test_short_failures_are_waited_out():
    record, waits = poll([
        httpx.Response(503),
        httpx.ConnectError("refused"),
        httpx.Response(200, text="<html>proxy</html>"),
        httpx.Response(200, json={"state": "Converting"}),
    ])
    assert record == {"state": "Converting"}
    assert waits == [1, 2, 4]


def test_lasting_failure_is_reported():
    error, waits = poll([httpx.Response(503)] * STATUS_FAILURE_LIMIT)
    assert isinstance(error, httpx.HTTPStatusError)
    assert len(waits) == STATUS_FAILURE_LIMIT - 1
    assert sum(waits) >= 30


def test_final_answers_are_not_repeated():
    error, waits = poll([httpx.Response(404)])
    assert isinstance(error, httpx.HTTPStatusError) and waits == []


@pytest.mark.parametrize(("failures", "gives_up"), [(2, False), (99, True)])
def test_remote_job_is_cancelled_only_when_given_up(tmp_path, monkeypatch, failures, gives_up):
    source = tmp_path / "source" / "part.FCStd"
    source.parent.mkdir()
    source.write_bytes(b"part")
    calls = []

    def handle(request):
        path = request.url.path
        if path.endswith("/capabilities"):
            return httpx.Response(200, json={
                "contractVersion": "1.0", "cadSystem": "freecad", "documentKinds": ["part"],
                "outputRoles": list(cad_remote.OUTPUTS),
            })
        if request.method == "POST":
            calls.append("cancel" if path.endswith("/cancel") else "submit")
            return httpx.Response(202, json={})
        calls.append("status")
        if calls.count("status") <= failures:
            return httpx.Response(503)
        return httpx.Response(200, json={
            "id": path.rsplit("/", 1)[-1], "state": "Failed", "error": {"message": "Bad sketch"},
        })

    original = httpx.Client
    monkeypatch.setattr(
        cad_remote.httpx, "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )
    monkeypatch.setattr(cad_remote.time, "sleep", lambda _seconds: None)
    settings = Settings(
        cad_worker_url="http://worker", internal_worker_key="secret", converter_version="test"
    )
    job = SimpleNamespace(id=uuid.uuid4(), attempt_count=1, snapshot_id=uuid.uuid4())
    with pytest.raises(httpx.HTTPStatusError if gives_up else RuntimeError) as error:
        cad_remote.convert_remote(
            source, source.parent, tmp_path / "preview.pfg", settings, job, "part",
            lambda: None, lambda *_: None,
        )
    assert ("cancel" in calls) == gives_up
    assert calls.count("status") == (worker_polling.STATUS_FAILURE_LIMIT if gives_up else 3)
    if not gives_up:
        assert "Bad sketch" in str(error.value)
