import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from modelryx.services import processing


def _minimal_glb() -> bytes:
    return b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little")


READY_RECORD = {
    "state": "READY",
    "links": {
        "self": "/api/v1/jobs/job-1",
        "glb": "/api/v1/jobs/job-1/glb",
        "metadata": "/api/v1/jobs/job-1/metadata",
        "preview": "/api/v1/jobs/job-1/preview",
        "raw_metadata": "/api/v1/jobs/job-1/raw-metadata",
    },
    "worker_version": "2.0.0",
}


def _step_settings(**overrides):
    values = {
        "internal_worker_key": "worker-key",
        "step_worker_url": "http://step-worker:8080",
        "converter_timeout_seconds": 30,
        "worker_poll_seconds": 0.01,
        "max_preview_glb_bytes": 1024 * 1024,
        "max_preview_bom_bytes": 1024 * 1024,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _serve_step_worker(monkeypatch, outputs: dict[str, httpx.Response]) -> list[str]:
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.method == "POST":
            return httpx.Response(202, json=READY_RECORD)
        return outputs[request.url.path.rsplit("/", 1)[-1]]

    original = httpx.Client
    monkeypatch.setattr(
        processing.httpx,
        "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )
    return requested


def _chunked(body: bytes, chunk: int = 64 * 1024):
    """A response body with no Content-Length, delivered in pieces."""
    return httpx.Response(200, content=(body[i : i + chunk] for i in range(0, len(body), chunk)))


def test_step_processing_downloads_complete_worker_output(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "bracket.step"
    source.write_bytes(b"step")
    output = tmp_path / "output"
    requested = _serve_step_worker(
        monkeypatch,
        {
            "glb": httpx.Response(200, content=_minimal_glb()),
            "metadata": httpx.Response(200, content=b"{}"),
            "preview": httpx.Response(200, content=b"{}"),
            "raw-metadata": httpx.Response(200, content=b"{}"),
        },
    )

    result = processing.run_step_processing_job(source, output, _step_settings())

    assert (output / "model.glb").read_bytes() == _minimal_glb()
    assert (output / "part-metadata.json").read_bytes() == b"{}"
    assert (output / "model-preview.json").read_bytes() == b"{}"
    assert (output / "step-raw-metadata.json").read_bytes() == b"{}"
    assert result["worker_version"] == "2.0.0"
    assert requested[0] == "/api/v1/jobs"


def test_pictures_of_annotations_are_downloaded_when_there_are_some(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "bracket.step"
    source.write_bytes(b"step")
    links = {**READY_RECORD["links"], "pmi": "/api/v1/jobs/job-1/pmi"}
    monkeypatch.setitem(READY_RECORD, "links", links)
    pictures = _minimal_glb() + b"pictures"
    outputs = {
        name: httpx.Response(200, content=b"{}") for name in ("metadata", "preview", "raw-metadata")
    }
    outputs["glb"] = httpx.Response(200, content=_minimal_glb())
    outputs["pmi"] = httpx.Response(200, content=pictures)
    _serve_step_worker(monkeypatch, outputs)

    processing.run_step_processing_job(source, tmp_path / "out", _step_settings())

    assert (tmp_path / "out" / "pmi.glb").read_bytes() == pictures


def test_step_glb_is_streamed_to_disk_in_chunks(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "large.step"
    source.write_bytes(b"step")
    body = _minimal_glb() + bytes(3 * 1024 * 1024)
    seen_chunks: list[int] = []
    original_iter = httpx.Response.iter_bytes

    def tracking_iter(self, chunk_size=None):
        for chunk in original_iter(self, chunk_size):
            seen_chunks.append(len(chunk))
            yield chunk

    monkeypatch.setattr(httpx.Response, "iter_bytes", tracking_iter)
    _serve_step_worker(
        monkeypatch,
        {
            "glb": _chunked(body),
            "metadata": httpx.Response(200, content=b"{}"),
            "preview": httpx.Response(200, content=b"{}"),
            "raw-metadata": httpx.Response(200, content=b"{}"),
        },
    )

    processing.run_step_processing_job(
        source, tmp_path / "out", _step_settings(max_preview_glb_bytes=len(body))
    )

    assert (tmp_path / "out" / "model.glb").stat().st_size == len(body)
    assert max(seen_chunks) <= processing.DOWNLOAD_CHUNK_BYTES
    assert len(seen_chunks) > 1


def test_step_glb_over_limit_is_refused_by_content_length(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "big.step"
    source.write_bytes(b"step")
    _serve_step_worker(monkeypatch, {"glb": httpx.Response(200, content=bytes(2048))})

    with pytest.raises(processing.WorkerOutputTooLarge, match="model.glb"):
        processing.run_step_processing_job(
            source, tmp_path / "out", _step_settings(max_preview_glb_bytes=1024)
        )
    assert not (tmp_path / "out" / "model.glb").exists()


def test_step_output_over_limit_without_length_is_aborted_and_removed(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "big.step"
    source.write_bytes(b"step")
    _serve_step_worker(
        monkeypatch,
        {
            "glb": httpx.Response(200, content=_minimal_glb()),
            "metadata": _chunked(b"{" + b" " * 4096 + b"}", chunk=512),
        },
    )

    with pytest.raises(processing.WorkerOutputTooLarge, match="part-metadata.json"):
        processing.run_step_processing_job(
            source, tmp_path / "out", _step_settings(max_preview_bom_bytes=1024)
        )
    assert (tmp_path / "out" / "model.glb").exists()
    assert not (tmp_path / "out" / "part-metadata.json").exists()


def test_cancellation_during_step_output_download_removes_partial_file(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "cancel.step"
    source.write_bytes(b"step")
    _serve_step_worker(monkeypatch, {"glb": _chunked(_minimal_glb() + bytes(4 * 1024 * 1024))})
    calls = 0

    def cancel_on_second_chunk():
        nonlocal calls
        calls += 1
        if calls > 2:
            raise processing.ProcessingCancelled("requested")

    with pytest.raises(processing.ProcessingCancelled):
        processing.run_step_processing_job(
            source,
            tmp_path / "out",
            _step_settings(max_preview_glb_bytes=8 * 1024 * 1024),
            cancellation_callback=cancel_on_second_chunk,
            job_id=uuid.uuid4(),
        )
    assert not (tmp_path / "out" / "model.glb").exists()


def test_cancelled_step_conversion_is_terminal(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "cancelled.step"
    source.write_bytes(b"step")
    record = {
        "state": "CANCELLED",
        "error": "job cancelled by request",
        "links": {
            "self": "/api/v1/jobs/job-1",
            "glb": "/api/v1/jobs/job-1/glb",
            "metadata": "/api/v1/jobs/job-1/metadata",
            "preview": "/api/v1/jobs/job-1/preview",
            "raw_metadata": "/api/v1/jobs/job-1/raw-metadata",
        },
        "worker_version": "2.0.0",
    }

    class Response:
        is_success = True
        status_code = 202
        text = ""

        def json(self):
            return record

        def raise_for_status(self) -> None:
            return None

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, _url, **_kwargs):
            return Response()

    monkeypatch.setattr(processing.httpx, "Client", Client)
    settings = SimpleNamespace(
        internal_worker_key="worker-key",
        step_worker_url="http://step-worker:8080",
        converter_timeout_seconds=30,
        worker_poll_seconds=0.01,
    )

    with pytest.raises(processing.ProcessingCancelled, match="cancelled"):
        processing.run_step_processing_job(source, tmp_path / "output", settings)


def test_cancellation_is_propagated_and_does_not_share_another_jobs_conversion(
    tmp_path, monkeypatch
):
    source = tmp_path / "same.step"
    source.write_bytes(b"same source")
    calls = []

    def handle(request):
        calls.append((request.method, request.url.path, request.headers["Idempotency-Key"]))
        return httpx.Response(
            202, json={"state": "PROCESSING", "links": {"self": "/api/v1/jobs/unique"}}
        )

    original = httpx.Client
    monkeypatch.setattr(
        processing.httpx,
        "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )
    settings = SimpleNamespace(
        internal_worker_key="test-key",
        step_worker_url="http://geometry",
        converter_timeout_seconds=30,
        worker_poll_seconds=0.1,
    )

    def cancelled():
        raise processing.ProcessingCancelled("requested")

    for job_id in (uuid.uuid4(), uuid.uuid4()):
        with pytest.raises(processing.ProcessingCancelled):
            processing.run_step_processing_job(
                source,
                tmp_path / "output",
                settings,
                cancellation_callback=cancelled,
                job_id=job_id,
            )
    assert [path for _, path, _ in calls] == ["/api/v1/jobs", "/api/v1/jobs/unique/cancel"] * 2
    assert calls[0][2] != calls[2][2]


def test_cancellable_requests_require_unique_job_identity(tmp_path):
    with pytest.raises(ValueError, match="unique processing job ID"):
        processing.run_step_processing_job(
            tmp_path / "unused.step", tmp_path, None, cancellation_callback=lambda: None
        )


def _answer(monkeypatch, handle) -> None:
    original = httpx.Client
    monkeypatch.setattr(
        processing.httpx,
        "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )


def test_a_step_worker_that_does_not_take_the_job_is_waited_for(tmp_path, monkeypatch) -> None:
    source = tmp_path / "part.step"
    source.write_bytes(b"step")

    def offline(request):
        raise httpx.ConnectError("refused", request=request)

    _answer(monkeypatch, offline)
    with pytest.raises(processing.StepWorkerNotReady) as error:
        processing.run_step_processing_job(source, tmp_path / "out", _step_settings())
    assert error.value.response is None


@pytest.mark.parametrize("status", [429, 503])
def test_a_full_step_queue_is_waited_for(tmp_path, monkeypatch, status) -> None:
    source = tmp_path / "part.step"
    source.write_bytes(b"step")
    _answer(monkeypatch, lambda _: httpx.Response(status, json={"detail": "queue is full"}))
    with pytest.raises(processing.StepWorkerNotReady) as error:
        processing.run_step_processing_job(source, tmp_path / "out", _step_settings())
    job = SimpleNamespace(diagnostics_json={})
    settings = SimpleNamespace(external_worker_ready_wait_seconds=900)
    with pytest.raises(processing.ProcessingDeferred, match="STEP worker is .*: queue is full"):
        processing._wait_for_external_worker(job, settings, "STEP", error.value.response)


def test_a_step_conversion_that_took_too_long_is_a_timeout(tmp_path, monkeypatch) -> None:
    source = tmp_path / "part.step"
    source.write_bytes(b"step")
    record = {**READY_RECORD, "state": "FAILED", "error": "conversion timed out", "timed_out": True}
    _answer(monkeypatch, lambda _: httpx.Response(202, json=record))
    accepted = []
    with pytest.raises(TimeoutError) as error:
        processing.run_step_processing_job(
            source,
            tmp_path / "out",
            _step_settings(),
            accepted_callback=lambda: accepted.append(1),
        )
    assert accepted == [1]
    assert processing.classify_processing_failure(error.value).code == "TIMEOUT"
