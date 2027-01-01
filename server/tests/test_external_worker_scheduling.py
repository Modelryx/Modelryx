"""IV-05, IV-06, IV-07: retry ownership, waiting for a starting worker, and per-worker slots."""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from auth_helpers import AUTH  # noqa: F401 - provisions the test user and native worker
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import Artifact, Item, ProcessingJob, Revision, RevisionContentSnapshot
from modelryx.services import general_worker, processing
from modelryx.services.external_worker_slots import (
    ExternalWorkerBusy,
    advertised_slot_limit,
    external_worker_slot,
)
from modelryx.services.general_worker import WorkerClaims
from modelryx.services.processing import (
    ExternalWorkerJobFailed,
    ProcessingDeferred,
    classify_processing_failure,
)
from modelryx_worker_sdk import not_accepted
from test_general_worker import make_revision_jobs, only_these_jobs_due


# IV-05: the worker's retry decision wins over our message heuristics.
@pytest.mark.parametrize(
    ("code", "retryable", "expected_code"),
    [
        ("NATIVE_TIMEOUT", True, "TIMEOUT"),
        ("INVENTOR_UNAVAILABLE", True, "WORKER_UNAVAILABLE"),
        ("INVENTOR_UNRESPONSIVE", True, "WORKER_UNAVAILABLE"),
        ("SOLIDWORKS_UNAVAILABLE", True, "WORKER_UNAVAILABLE"),
        ("SOLIDWORKS_UNRESPONSIVE", True, "WORKER_UNAVAILABLE"),
        ("SOLIDWORKS_LICENSE_UNAVAILABLE", True, "WORKER_UNAVAILABLE"),
        ("SOLIDWORKS_TERMINATION_UNCONFIRMED", False, "WORKER_UNAVAILABLE"),
        ("STEP_CONFIGURATION", False, "WORKER_CONFIGURATION"),
        ("STEP_UNAVAILABLE", True, "WORKER_UNAVAILABLE"),
        ("STEP_TIMEOUT", True, "TIMEOUT"),
        ("STEP_CONVERSION_FAILED", False, "PROCESSING_ERROR"),
        ("INVALID_OUTPUT", False, "PROCESSING_ERROR"),
        ("WORKER_STORAGE", True, "PROCESSING_ERROR"),
        ("PROCESSING_FAILED", False, "PROCESSING_ERROR"),
        ("INVALID_INPUT", False, "INVALID_DOCUMENT"),
        ("WORKER_STOPPED", True, "WORKER_UNAVAILABLE"),
        # Codes with the name of a CAD system in front, also of one that is not known here.
        ("CREO_UNAVAILABLE", True, "WORKER_UNAVAILABLE"),
        ("SOLIDEDGE_UNRESPONSIVE", True, "WORKER_UNAVAILABLE"),
        ("GEOMETRY_TIMEOUT", True, "TIMEOUT"),
        ("ACME_ADAPTER_TIMEOUT", False, "TIMEOUT"),
        ("NX_ADAPTER_NOT_CONFIGURED", False, "WORKER_CONFIGURATION"),
        ("NX_SOURCE_INVALID", False, "INVALID_DOCUMENT"),
        ("INVALID_SOURCE", False, "INVALID_DOCUMENT"),
        ("TIMEOUT", True, "TIMEOUT"),
        ("OUT_OF_MEMORY", True, "OUT_OF_MEMORY"),
        ("NATIVE_CRASH", True, "NATIVE_PROCESS_CRASH"),
        ("SOURCE_TOO_LARGE", False, "RESOURCE_LIMIT"),
    ],
)
def test_worker_retry_decision_is_honored(code, retryable, expected_code):
    failure = classify_processing_failure(
        ExternalWorkerJobFailed(
            "Inventor server failed during native_extraction: x", code, retryable
        )
    )
    assert (failure.code, failure.retryable) == (expected_code, retryable)


def test_generated_output_errors_do_not_blame_the_uploaded_document():
    error = ExternalWorkerJobFailed("Invalid GLB", "INVALID_OUTPUT", False)
    assert classify_processing_failure(error).code == "PROCESSING_ERROR"
    failure = classify_processing_failure(
        ExternalWorkerJobFailed("host", "SOLIDWORKS_TERMINATION_UNCONFIRMED")
    )
    assert not failure.retryable
    license_failure = classify_processing_failure(
        ExternalWorkerJobFailed("host", "SOLIDWORKS_LICENSE_UNAVAILABLE")
    )
    assert "license" in license_failure.suggestion


def test_worker_failure_without_a_retry_flag_keeps_message_classification():
    error = ExternalWorkerJobFailed("Acme server failed during open: missing reference a.ipt")
    assert classify_processing_failure(error).code == "MISSING_REFERENCE"
    assert classify_processing_failure(error).retryable is False
    # A worker that says a missing reference can be retried still keeps our code and advice.
    flagged = ExternalWorkerJobFailed(str(error), "PROCESSING_FAILED", True)
    assert classify_processing_failure(flagged).code == "MISSING_REFERENCE"
    assert classify_processing_failure(flagged).retryable is True


# IV-13: the worker's code counts even when it sends no retry flag, and a more specific
# message still wins over INVALID_INPUT.
def test_worker_error_code_without_retry_flag():
    stopped = classify_processing_failure(
        ExternalWorkerJobFailed("Inventor server failed during starting: x", "WORKER_STOPPED")
    )
    assert (stopped.code, stopped.retryable) == ("WORKER_UNAVAILABLE", True)
    invalid = classify_processing_failure(
        ExternalWorkerJobFailed(
            "Inventor server failed during extracting: bad hash", "INVALID_INPUT"
        )
    )
    assert (invalid.code, invalid.retryable) == ("INVALID_DOCUMENT", False)
    reference = classify_processing_failure(
        ExternalWorkerJobFailed(
            "Inventor server failed during native_extraction: missing reference a.ipt",
            "INVALID_INPUT",
            False,
        )
    )
    assert reference.code == "MISSING_REFERENCE"
    unknown = classify_processing_failure(
        ExternalWorkerJobFailed("Acme server failed during open: x", "SOMETHING_NEW")
    )
    assert (unknown.code, unknown.retryable) == ("PROCESSING_ERROR", True)


def test_a_failure_that_cannot_be_retried_does_not_advise_a_retry():
    for code in ("GLB_CONVERSION_FAILED", None):
        failure = classify_processing_failure(ExternalWorkerJobFailed("x", code, False))
        assert (failure.code, failure.retryable) == ("PROCESSING_ERROR", False)
        assert not failure.suggestion.startswith("Retry")


# IV-07: slots per worker URL.
@pytest.mark.parametrize("value", [None, 0, -1, 65, "1", 1.0, True])
def test_invalid_concurrency_advertisement_means_no_limit(value):
    assert advertised_slot_limit({"maxConcurrentJobs": value}) is None


def test_slots_limit_parallel_dispatch_per_worker():
    url = f"http://inventor-{uuid.uuid4().hex}:5091"
    other = f"http://inventor-{uuid.uuid4().hex}:5091"
    with external_worker_slot(url, None) as unlimited:
        assert unlimited is None
    with external_worker_slot(url, 1) as first:
        assert first == 0
        with pytest.raises(ExternalWorkerBusy):
            with external_worker_slot(url + "/", 1):
                pass
        with external_worker_slot(other, 1) as independent:
            assert independent == 0
    with external_worker_slot(url, 1) as again:
        assert again == 0, "the slot is free again once released"
    with external_worker_slot(url, 2) as a, external_worker_slot(url, 2) as b:
        assert {a, b} == {0, 1}
        with pytest.raises(ExternalWorkerBusy):
            with external_worker_slot(url, 2):
                pass


def test_slot_is_released_when_the_block_fails():
    url = f"http://inventor-{uuid.uuid4().hex}:5091"
    with pytest.raises(RuntimeError):
        with external_worker_slot(url, 1):
            raise RuntimeError("dispatch failed")
    with external_worker_slot(url, 1) as slot:
        assert slot == 0


# IV-06 and IV-07 through the dispatcher, with a fake worker.
def _fake_job(tmp_path, monkeypatch, *, ready_status=200, max_concurrent=None, remote_error=None):
    source = b"native test source"
    (tmp_path / "source").write_bytes(source)
    job = SimpleNamespace(
        id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        snapshot_id=uuid.uuid4(),
        attempt_count=1,
        diagnostics_json={},
    )
    revision = SimpleNamespace(id=job.revision_id, part_id=uuid.uuid4(), cad_system="Inventor")
    artifact = SimpleNamespace(
        id=uuid.uuid4(), artifact_type="CAD_MODEL", classification="AUTHORITATIVE"
    )
    file = SimpleNamespace(
        id=uuid.uuid4(),
        artifact_id=artifact.id,
        role="PRIMARY",
        reference_name="part.ipt",
        original_filename="part.ipt",
        storage_key="source",
        byte_size=len(source),
        sha256=hashlib.sha256(source).hexdigest(),
        mime_type="application/octet-stream",
    )
    objects = {
        Revision: revision,
        RevisionContentSnapshot: SimpleNamespace(id=job.snapshot_id),
        Artifact: artifact,
        Item: SimpleNamespace(part_type="PART"),
    }
    db = SimpleNamespace(
        info={},
        get=lambda model, _: objects[model], commit=lambda: None, refresh=lambda *_, **__: None
    )
    capabilities = {
        "contractVersion": "1.0",
        "cadSystem": "inventor",
        "workerName": "Autodesk Inventor",
        "workerVersion": "1",
        "documentKinds": ["part"],
        "sourceExtensions": [".ipt"],
        "outputRoles": ["model-preview", "native-snapshot", "part-metadata"],
        "dependencyAnalysis": False,
    }
    advertised = dict(capabilities)
    if max_concurrent is not None:
        advertised["maxConcurrentJobs"] = max_concurrent
    monkeypatch.setattr(processing, "artifact_files_for_snapshot", lambda *_, **__: [file])
    monkeypatch.setattr(
        processing,
        "matching_workers",
        lambda *_: [{"id": "w", "url": "http://inventor:5091", "capabilities": capabilities}],
    )
    calls = {"posts": 0, "targets": [], "unavailable": {}}

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, **_):
            request = httpx.Request("GET", url)
            issue = calls["unavailable"].get(request.url.host)
            if issue == "offline":
                raise httpx.ConnectError("offline", request=request)
            if issue == "changed":
                return httpx.Response(
                    200, json={**advertised, "workerVersion": "2"}, request=request
                )
            if issue == "starting" and url.endswith("/ready"):
                return httpx.Response(503, json={"status": "starting"}, request=request)
            if url.endswith("/capabilities"):
                return httpx.Response(200, json=advertised, request=request)
            if url.endswith("/ready"):
                body = {"status": "starting" if ready_status == 503 else "ready"}
                body["license"] = {"status": "UNVERIFIED", "detail": "Inventor is being checked."}
                return httpx.Response(
                    ready_status, json=body, headers={"Retry-After": "15"}, request=request
                )
            return httpx.Response(
                200,
                json={"id": url.rsplit("/", 1)[-1], "state": "Failed", "error": remote_error},
                request=request,
            )

        def post(self, url, *, files=None, **_):
            if url.endswith("/cancel"):
                calls["cancels"] = calls.get("cancels", 0) + 1
                return httpx.Response(202, request=httpx.Request("POST", url))
            calls["posts"] += 1
            calls["targets"].append(httpx.URL(url).host)
            if calls.get("recovering"):
                return httpx.Response(
                    503,
                    headers={"Retry-After": "7"},
                    # Built by the SDK, so the workers and this server agree on the answer.
                    json=not_accepted(
                        json.load(files["request"][1])["jobId"],
                        detail="Inventor is restarting.",
                        recovering=True,
                    ),
                    request=httpx.Request("POST", url),
                )
            if refusal := calls.get("refusal"):
                status, body = refusal
                return httpx.Response(status, json=body, request=httpx.Request("POST", url))
            if calls.get("disconnect"):
                raise httpx.ReadTimeout("response lost", request=httpx.Request("POST", url))
            request = json.load(files["request"][1])
            return httpx.Response(
                202,
                json={"id": request["jobId"], "state": "Failed", "error": remote_error},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(processing.httpx, "Client", lambda **_: Client())
    settings = get_settings().model_copy(
        update={
            "storage_backend": "local",
            "storage_root": tmp_path,
            "internal_worker_key": "test-key",
            "external_worker_ready_wait_seconds": 600,
        }
    )
    return db, job, settings, calls


def _pool_job(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(
        tmp_path,
        monkeypatch,
        max_concurrent=1,
        remote_error={"code": "INVALID_INPUT", "message": "bad input", "retryable": False},
    )
    (first,) = processing.matching_workers(db)
    second = {**first, "id": "second", "url": "http://second:5091"}
    monkeypatch.setattr(processing, "matching_workers", lambda *_: [first, second])
    return db, job, settings, calls


def test_pool_balances_sequential_jobs_and_never_replays_a_failed_post(tmp_path, monkeypatch):
    db, job, settings, calls = _pool_job(tmp_path, monkeypatch)
    for _ in range(6):
        job.id = uuid.uuid4()
        with pytest.raises(ExternalWorkerJobFailed):
            processing.process_external_cad_job(db, job, settings)
    assert sorted(calls["targets"][:2]) == ["inventor", "second"]
    assert calls["targets"] == calls["targets"][:2] * 3


@pytest.mark.parametrize("issue", ["offline", "changed", "starting"])
def test_pool_skips_unavailable_workers_before_upload(tmp_path, monkeypatch, issue):
    db, job, settings, calls = _pool_job(tmp_path, monkeypatch)
    calls["unavailable"]["inventor"] = issue
    monkeypatch.setattr(processing, "dispatch_order", lambda workers: workers)
    with pytest.raises(ExternalWorkerJobFailed):
        processing.process_external_cad_job(db, job, settings)
    assert calls["targets"] == ["second"]


def test_pool_never_resubmits_when_upload_response_is_lost(tmp_path, monkeypatch):
    db, job, settings, calls = _pool_job(tmp_path, monkeypatch)
    calls["disconnect"] = True
    with pytest.raises(httpx.ReadTimeout):
        processing.process_external_cad_job(db, job, settings)
    assert calls["posts"] == 1


def test_pool_filters_unsupported_document_kinds_before_dispatch(tmp_path, monkeypatch):
    db, job, settings, calls = _pool_job(tmp_path, monkeypatch)
    first, second = processing.matching_workers(db)
    first["capabilities"] = {**first["capabilities"], "documentKinds": ["drawing"]}

    def ordered(workers):
        assert workers == [second]
        return workers

    monkeypatch.setattr(processing, "dispatch_order", ordered)
    with pytest.raises(ExternalWorkerJobFailed):
        processing.process_external_cad_job(db, job, settings)
    assert calls["targets"] == ["second"]


def test_pool_exhausts_free_slots_before_deferring(tmp_path, monkeypatch):
    db, job, settings, calls = _pool_job(tmp_path, monkeypatch)
    monkeypatch.setattr(processing, "dispatch_order", lambda workers: workers)
    with external_worker_slot("http://inventor:5091", 1):
        with pytest.raises(ExternalWorkerJobFailed):
            processing.process_external_cad_job(db, job, settings)
        with external_worker_slot("http://second:5091", 1):
            with pytest.raises(ProcessingDeferred) as deferred:
                processing.process_external_cad_job(db, job, settings)
            assert not deferred.value.limited
    assert calls["targets"] == ["second"]


def test_starting_worker_defers_the_job_without_uploading(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch, ready_status=503)
    with pytest.raises(ProcessingDeferred) as deferred:
        processing.process_external_cad_job(db, job, settings)
    assert deferred.value.delay_seconds == 15 and deferred.value.limited
    assert "starting" in str(deferred.value)
    assert calls["posts"] == 0


def test_recovery_during_upload_preserves_wait_and_releases_slot(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch, max_concurrent=1)
    calls["recovering"] = True
    since = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
    job.diagnostics_json = {"waiting_for_worker_since": since}
    with pytest.raises(ProcessingDeferred, match="recovering: Inventor is restarting$") as deferred:
        processing.process_external_cad_job(db, job, settings)
    assert deferred.value.delay_seconds == 7 and deferred.value.limited
    assert job.diagnostics_json["waiting_for_worker_since"] == since
    assert calls["posts"] == 1
    with external_worker_slot("http://inventor:5091", 1):
        pass
    job.diagnostics_json = {
        "waiting_for_worker_since": (datetime.now(UTC) - timedelta(seconds=601)).isoformat()
    }
    with pytest.raises(processing.WorkerWaitExceeded):
        processing.process_external_cad_job(db, job, settings)


def test_claim_lost_after_acceptance_cancels_the_remote_job(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch)
    job.diagnostics_json = {"waiting_for_worker_since": datetime.now(UTC).isoformat()}

    def claim(*_, **__):
        if calls["posts"]:
            raise processing.JobClaimLost("another worker has the job")

    monkeypatch.setattr(processing, "hold_job_claim", claim)
    with pytest.raises(processing.JobClaimLost):
        processing.process_external_cad_job(db, job, settings)
    assert (calls["posts"], calls.get("cancels")) == (1, 1)


@pytest.mark.parametrize(
    "change",
    [{"jobId": "different"}, {"accepted": True}, {"accepted": 0}, {"code": "BUSY"}, {}],
)
def test_ambiguous_post_is_not_deferred(tmp_path, monkeypatch, change):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch)
    body = {
        "jobId": str(uuid.uuid5(job.id, "attempt:1")),
        "code": "WORKER_NOT_ACCEPTED",
        "accepted": False,
    }
    calls["refusal"] = (503, {**body, **change} if change else {})
    with pytest.raises(httpx.HTTPStatusError):
        processing.process_external_cad_job(db, job, settings)
    assert calls["posts"] == 1


def test_worker_that_stays_unavailable_fails_after_the_wait_limit(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch, ready_status=503)
    job.diagnostics_json = {
        "waiting_for_worker_since": (datetime.now(UTC) - timedelta(seconds=601)).isoformat()
    }
    with pytest.raises(RuntimeError) as failed:
        processing.process_external_cad_job(db, job, settings)
    assert not isinstance(failed.value, ProcessingDeferred)
    failure = classify_processing_failure(failed.value)
    assert (failure.code, failure.retryable) == ("WORKER_UNAVAILABLE", True)
    assert calls["posts"] == 0


def test_a_worker_that_is_off_defers_the_job(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch)
    calls["unavailable"]["inventor"] = "offline"
    with pytest.raises(ProcessingDeferred, match="cannot be reached") as deferred:
        processing.process_external_cad_job(db, job, settings)
    assert deferred.value.limited and calls["posts"] == 0
    job.diagnostics_json = {
        "waiting_for_worker_since": (datetime.now(UTC) - timedelta(seconds=601)).isoformat()
    }
    with pytest.raises(processing.WorkerWaitExceeded) as failed:
        processing.process_external_cad_job(db, job, settings)
    assert classify_processing_failure(failed.value).code == "WORKER_UNAVAILABLE"


@pytest.mark.parametrize("unreachable", [True, False])
def test_an_unregistered_worker_that_is_off_defers_the_job(tmp_path, monkeypatch, unreachable):
    db, job, settings, _ = _fake_job(tmp_path, monkeypatch)
    monkeypatch.setattr(processing, "matching_workers", lambda *_: [])
    monkeypatch.setattr(processing, "default_worker_unreachable", lambda *_: unreachable)
    expected = ProcessingDeferred if unreachable else RuntimeError
    with pytest.raises(expected) as raised:
        processing.process_external_cad_job(db, job, settings)
    assert type(raised.value) is expected


@pytest.mark.parametrize(
    ("status", "body", "code", "text"),
    [
        (400, {"error": "The source hash is wrong."}, "PROCESSING_ERROR", "The source hash"),
        (400, {"detail": "Bad root", "code": "INVALID_SOURCE"}, "INVALID_DOCUMENT", "Bad root"),
        (401, {}, "WORKER_CONFIGURATION", "worker key"),
        (413, {}, "RESOURCE_LIMIT", "HTTP 413"),
    ],
)
def test_a_refused_job_keeps_the_reason_and_is_not_retried(
    tmp_path, monkeypatch, status, body, code, text
):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch)
    calls["refusal"] = (status, body)
    with pytest.raises(ExternalWorkerJobFailed, match=text) as refused:
        processing.process_external_cad_job(db, job, settings)
    failure = classify_processing_failure(refused.value)
    assert (failure.code, failure.retryable) == (code, False)


def test_a_worker_error_that_can_pass_keeps_the_reason_and_is_retried(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch)
    calls["refusal"] = (500, {"detail": "The disk is full."})
    with pytest.raises(httpx.HTTPStatusError, match="The disk is full") as failed:
        processing.process_external_cad_job(db, job, settings)
    assert classify_processing_failure(failed.value).retryable


@pytest.mark.parametrize(
    "body",
    [
        {"detail": "No license."},
        {"reason": "No license.", "license": {"detail": "other"}},
        {"license": {"status": "UNVERIFIED", "detail": "No license."}},
    ],
)
def test_the_reason_of_a_worker_that_is_not_ready_is_shown(body):
    job = SimpleNamespace(diagnostics_json={})
    response = httpx.Response(503, json={"status": "not_ready", **body})
    with pytest.raises(ProcessingDeferred, match="is not ready: No license$"):
        processing._wait_for_external_worker(job, get_settings(), "nx", response)


def test_busy_worker_defers_the_job_without_uploading(tmp_path, monkeypatch):
    db, job, settings, calls = _fake_job(tmp_path, monkeypatch, max_concurrent=1)
    with external_worker_slot("http://inventor:5091", 1):
        with pytest.raises(ProcessingDeferred) as deferred:
            processing.process_external_cad_job(db, job, settings)
    assert deferred.value.delay_seconds == settings.external_worker_busy_retry_seconds
    assert not deferred.value.limited, "waiting for a busy worker has no time limit"
    assert calls["posts"] == 0


def test_free_worker_dispatches_and_reports_the_worker_retry_decision(tmp_path, monkeypatch):
    error = {
        "code": "NATIVE_TIMEOUT",
        "message": "Inventor adapter timed out after 900 seconds.",
        "retryable": True,
        "stage": "native_extraction",
    }
    db, job, settings, calls = _fake_job(
        tmp_path, monkeypatch, max_concurrent=1, remote_error=error
    )
    with pytest.raises(ExternalWorkerJobFailed) as failed:
        processing.process_external_cad_job(db, job, settings)
    assert calls["posts"] == 1
    assert (failed.value.code, failed.value.retryable) == ("NATIVE_TIMEOUT", True)
    assert classify_processing_failure(failed.value).code == "TIMEOUT"
    with external_worker_slot("http://inventor:5091", 1) as slot:
        assert slot == 0, "the slot was released after the dispatch"


# A deferred job goes back to the queue without using an attempt.
def test_general_worker_defers_without_using_an_attempt(monkeypatch):
    job_ids = make_revision_jobs(1, revisions=1)
    with only_these_jobs_due(job_ids):

        def deferring(db, job, settings):
            raise ProcessingDeferred("The Inventor worker is starting", 30)

        monkeypatch.setattr(processing, "process_job", deferring)
        assert general_worker.run_job_slot_once(WorkerClaims(), get_settings())
        with SessionLocal() as db:
            job = db.get(ProcessingJob, job_ids[0])
            assert (job.state, job.stage, job.attempt_count) == ("PENDING", "WAITING_FOR_WORKER", 0)
            assert job.available_at > datetime.now(UTC) + timedelta(seconds=20)
            assert job.diagnostics_json["waiting_for_worker"]["reason"].startswith("The Inventor")
            since = job.diagnostics_json["waiting_for_worker_since"]
            job.available_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        # A second deferral keeps the first wait's start, so the wait limit counts from there.
        assert general_worker.run_job_slot_once(WorkerClaims(), get_settings())
        with SessionLocal() as db:
            job = db.get(ProcessingJob, job_ids[0])
            assert job.attempt_count == 0
            assert job.diagnostics_json["waiting_for_worker_since"] == since


def test_the_attempts_of_a_job_share_one_wait_for_the_worker(monkeypatch):
    """Each attempt would otherwise wait the full time again."""
    job_ids = make_revision_jobs(1, revisions=1)
    settings = get_settings().model_copy(update={"external_worker_ready_wait_seconds": 600})
    waits = []

    def offline(db, job, settings):
        waits.append((job.diagnostics_json or {}).get("waiting_for_worker_since"))
        processing._wait_for_external_worker(job, settings, "nx", None)

    monkeypatch.setattr(processing, "process_job", offline)
    with only_these_jobs_due(job_ids):
        for _ in range(4):
            assert general_worker.run_job_slot_once(WorkerClaims(), settings)
            with SessionLocal() as db:
                job = db.get(ProcessingJob, job_ids[0])
                if len(waits) == 1:
                    assert (job.state, job.attempt_count) == ("PENDING", 0)
                    long_ago = (datetime.now(UTC) - timedelta(seconds=601)).isoformat()
                    job.diagnostics_json = {"waiting_for_worker_since": long_ago}
                job.available_at = datetime.now(UTC) - timedelta(seconds=1)
                state = job.state
                db.commit()
        assert state == "FAILED"
    assert waits[0] is None and waits[1:] == [long_ago] * 3
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_ids[0])
        # A retry by a person starts a new wait.
        assert "waiting_for_worker_since" not in job.diagnostics_json
        assert job.diagnostics_json["errors"][0]["code"] == "WORKER_UNAVAILABLE"
