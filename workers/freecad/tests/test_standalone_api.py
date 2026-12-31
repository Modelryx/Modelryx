import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import time
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

import pytest
from fastapi.testclient import TestClient

from standalone.api import create_app
from standalone.conversion import OUTPUTS, ConversionRequest, materialize_source
from standalone.jobs import ACTIVE, JobConflict, JobStore

KEY = {"X-Modelryx-Worker-Key": "test-key"}


class Converter:
    generator = "test-freecad"
    worker_version = "test"

    def __init__(self):
        self.sources = []
        self.entered = Event()
        self.block = False

    def compatibility(self):
        return "COMPATIBLE", None

    def application_version(self):
        return "1.1.3"

    def convert(self, source, preview, *, cancellation_callback, **_kwargs):
        self.entered.set()
        while self.block:
            cancellation_callback()
            time.sleep(0.01)
        self.sources.append((source.read_bytes(), (source.parent / "child.FCStd").read_bytes()))
        with ZipFile(preview, "w") as package:
            package.writestr("model-preview.json", '{"schemaVersion":1,"items":[]}')
            package.writestr("model.glb", b"glTF" + (2).to_bytes(4,"little") + (12).to_bytes(4,"little"))
            package.writestr("diagnostics.json", '{"warnings":[{"message":"Example warning"}]}')
        for role, (name, _, _) in OUTPUTS.items():
            if role in {"part-metadata", "native-snapshot"}:
                (preview.parent / name).write_text("{}", encoding="utf-8")

    def export_drawing_pdf(self, source, output, **_kwargs):
        output.write_bytes(b"%PDF-1.4\n%%EOF\n")

    def export_step(self, source, output, **_kwargs):
        output.write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")

    def export_mesh(self, source, outputs, **_kwargs):
        for output in outputs:
            output.write_bytes(b"PK\x03\x04 mesh")

    def export_sizes(self, source, output, **_kwargs):
        output.write_bytes(b"PK\x03\x04 sizes")


def source_package():
    source = io.BytesIO()
    with ZipFile(source, "w") as package:
        package.writestr("Components/Root.FCStd", b"native")
        package.writestr("Components/child.FCStd", b"dependency")
        package.writestr("_modelryx/dependency-report.json", "{}")
    return source.getvalue()


def request_for(source):
    return ConversionRequest(
        contractVersion="1.0",
        jobId=str(uuid4()),
        attempt=1,
        cadSystem="freecad",
        documentKind="assembly",
        source={
            "snapshotId": str(uuid4()),
            "rootPath": "Components/Root.FCStd",
            "size": len(source),
            "sha256": hashlib.sha256(source).hexdigest(),
        },
        requiredOutputs=list(OUTPUTS),
        expiresAt=datetime.now(UTC) + timedelta(minutes=1),
    )


def wait_for_terminal(store, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with store.lock:
            record = store.get(job_id)
        if record["state"] not in ACTIVE:
            return record
        time.sleep(0.01)
    pytest.fail(f"Job did not finish: {record}")


@pytest.mark.parametrize("required", [False, True])
def test_missing_drawing_pdf_respects_required_outputs(tmp_path, required):
    class NoDrawing(Converter):
        def export_drawing_pdf(self, source, output, **_kwargs):
            pass

    source = source_package()
    request = request_for(source)
    if not required:
        request = request.model_copy(update={
            "requiredOutputs": [role for role in request.requiredOutputs if role != "drawing-pdf"],
            "preferredOutputs": ["drawing-pdf"],
            "documentKind": "drawing",
        })
    jobs = JobStore(tmp_path, NoDrawing())
    jobs.submit(request, io.BytesIO(source), "application/zip")
    jobs.start()
    try:
        result = wait_for_terminal(jobs, request.jobId)
        if required:
            assert result["state"] == "Failed"
        else:
            assert result["state"] == "Partial"
            assert "FreeCAD document contains no exportable drawing pages." in result["result"]["warnings"]
            assert "drawing-pdf" not in {output["role"] for output in result["result"]["outputs"]}
    finally:
        jobs.close()


def test_recovers_a_job_and_replays_without_reprocessing(tmp_path):
    converter = Converter()
    jobs = JobStore(tmp_path, converter)
    source = source_package()
    job = request_for(source)
    record = jobs.submit(job, io.BytesIO(source), "application/zip")
    jobs.write(record, state="Extracting")
    jobs.start()
    try:
        result = wait_for_terminal(jobs, job.jobId)
        assert result["state"] == "Partial"
        assert result["result"]["warnings"] == ["Example warning"]
        assert {role["role"] for role in result["result"]["outputs"]} == set(OUTPUTS)
        replay = jobs.submit(job, io.BytesIO(source), "application/zip")
        assert replay == result
        assert converter.sources == [(b"native", b"dependency")]
        with pytest.raises(JobConflict):
            jobs.submit(
                job.model_copy(update={"attempt": 2}), io.BytesIO(source), "application/zip"
            )
    finally:
        jobs.close()


def test_active_cancel_never_exposes_outputs(tmp_path):
    converter = Converter()
    converter.block = True
    jobs = JobStore(tmp_path, converter)
    source = source_package()
    job = request_for(source)
    jobs.start()
    try:
        jobs.submit(job, io.BytesIO(source), "application/zip")
        assert converter.entered.wait(5)
        assert jobs.cancel(job.jobId)
        assert wait_for_terminal(jobs, job.jobId)["state"] == "Cancelled"
        assert not any((tmp_path / job.jobId / name).exists() for name, _, _ in OUTPUTS.values())
    finally:
        jobs.close()


@pytest.mark.parametrize(
    "entry", ["../escape.FCStd", "components/child.FCStd", "Components/CON.FCStd"]
)
def test_rejects_unsafe_dependency_paths(tmp_path, entry):
    path = tmp_path / "source.zip"
    with ZipFile(path, "w") as package:
        package.writestr("Components/Root.FCStd", b"native")
        package.writestr(entry, b"unsafe")
    with pytest.raises(ValueError):
        materialize_source(
            path, tmp_path / "input", "Components/Root.FCStd", "application/zip", lambda: None
        )


def test_rejects_symlink_before_extraction(tmp_path):
    path = tmp_path / "source.zip"
    symlink = ZipInfo("Child.FCStd")
    symlink.create_system = 3
    symlink.external_attr = stat.S_IFLNK << 16
    with ZipFile(path, "w") as package:
        package.writestr("Root.FCStd", b"native")
        package.writestr(symlink, b"../secret")
    with pytest.raises(ValueError, match="regular files"):
        materialize_source(path, tmp_path / "input", "Root.FCStd", "application/zip", lambda: None)


def test_worker_http_contract(tmp_path):
    app = create_app(adapter=Converter(), root=tmp_path, worker_key="test-key")
    source = source_package()
    job = request_for(source)
    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        assert client.get("/api/v1/capabilities").status_code == 401
        assert client.get("/api/v1/capabilities", headers=KEY).json()["cadSystem"] == "freecad"
        files = {
            "request": ("request.json", job.model_dump_json(), "application/json"),
            "source": ("source.zip", source, "application/zip"),
        }
        rejected = {**files, "source": ("source.zip", b"wrong bytes", "application/zip")}
        assert client.post("/api/v1/jobs", files=rejected, headers=KEY).status_code == 400
        submission = client.post("/api/v1/jobs", files=files, headers=KEY)
        assert submission.status_code == 202
        path = submission.headers["location"]
        wait_for_terminal(app.state.store, job.jobId)
        status = client.get(path, headers=KEY).json()
        for manifest in status["result"]["outputs"]:
            assert client.get(manifest["downloadUrl"]).status_code == 401
            output = client.get(manifest["downloadUrl"], headers=KEY)
            assert output.status_code == 200
            assert len(output.content) == manifest["size"]
            assert hashlib.sha256(output.content).hexdigest() == manifest["sha256"]
        assert client.post("/api/v1/jobs", files=files, headers=KEY).json() == status
        assert client.post(f"{path}/cancel", headers=KEY).status_code == 202
        assert client.get(path, headers=KEY).json() == status


def test_standalone_worker_exposes_authenticated_analyzer(tmp_path, monkeypatch):
    import preprocessor_api

    monkeypatch.setenv("MODELRYX_INTERNAL_WORKER_KEY", "test-key")
    monkeypatch.setattr(
        preprocessor_api,
        "_analyze_archive",
        lambda _archive, root: {"root_file": str(root), "missing_references": []},
    )
    app = create_app(adapter=Converter(), root=tmp_path, worker_key="test-key")
    headers = {
        **KEY,
        "X-Modelryx-Root-Path-B64": base64.b64encode(b"Components/Root.FCStd").decode(),
    }
    with TestClient(app) as client:
        assert client.post("/analyze", content=source_package()).status_code == 401
        response = client.post("/analyze", content=source_package(), headers=headers)
        assert response.status_code == 200
        assert response.json()["root_file"] == "Components/Root.FCStd"


def test_generic_external_profile_and_legacy_profile(tmp_path):
    """Generic registration and the embedded server's legacy remote client both work."""
    app = create_app(adapter=Converter(), root=tmp_path, worker_key="test-key")
    source = source_package()
    with TestClient(app) as client:
        capabilities = client.get("/api/v1/capabilities", headers=KEY).json()
        assert capabilities["workerName"] == "FreeCAD"
        assert capabilities["workerVersion"] == "test"
        assert capabilities["cadVersion"] == "FreeCAD 1.1.3"
        assert capabilities["maxConcurrentJobs"] == 1
        assert {"native-snapshot", "part-metadata", "model-preview", "glb", "drawing-pdf"} <= set(capabilities["outputRoles"])
        for required, preferred in [
            (["native-snapshot", "part-metadata", "model-preview"], ["glb"]),
            (["native-snapshot", "part-metadata", "modelryx-preview"], []),
        ]:
            job = request_for(source).model_copy(update={"requiredOutputs": required, "preferredOutputs": preferred})
            response = client.post("/api/v1/jobs", headers=KEY, files={
                "request": ("request.json", job.model_dump_json(), "application/json"),
                "source": ("source.zip", source, "application/zip"),
            })
            assert response.status_code == 202
            record = wait_for_terminal(app.state.store, job.jobId)
            assert record["state"] == "Partial"
            outputs = record["result"]["outputs"]
            assert {output["role"] for output in outputs} == set(required + preferred)
            for output in outputs:
                raw = client.get(output["downloadUrl"], headers=KEY).content
                assert hashlib.sha256(raw).hexdigest() == output["sha256"]
                assert output["provenance"]["generator"] == "test-freecad"


@pytest.mark.parametrize("role,payload", [("glb", b"invalid geometry"), ("model-preview", b"[]")])
def test_invalid_generic_preview_is_not_published(tmp_path, role, payload):
    from standalone.jobs import export_preview_members

    archive = tmp_path / "preview.pfg"
    with ZipFile(archive, "w") as package:
        package.writestr(OUTPUTS[role][0], payload)
    with ZipFile(archive) as package, pytest.raises(ValueError):
        export_preview_members(package, tmp_path, {role})


def test_techdraw_document_kind_is_advertised_and_accepted():
    source = source_package()
    request = request_for(source).model_dump(mode="json")
    request["documentKind"] = "drawing"
    assert ConversionRequest.model_validate(request).documentKind == "drawing"
    from standalone.conversion import DOCUMENT_KINDS

    assert "drawing" in DOCUMENT_KINDS


class Editor(Converter):
    """Applies a plan by appending to the source, so the test can see what was converted."""

    def __init__(self, fail=None):
        super().__init__()
        self.fail = fail
        self.plans = []

    def execute_plan(self, plan, source, output, report, **_kwargs):
        import json

        self.plans.append(json.loads(plan.read_text()))
        if self.fail:
            raise RuntimeError(f"Traceback (most recent call last):\nValueError: {self.fail}\n")
        output.write_bytes(source.read_bytes() + b"-edited")
        report.write_text('{"observed_before": 8.0, "observed_after": 12.0}')

    def convert(self, source, preview, *, cancellation_callback, **_kwargs):
        self.sources.append(source.read_bytes())
        with ZipFile(preview, "w") as package:
            package.writestr("model-preview.json", '{"schemaVersion":1,"items":[]}')
            package.writestr("model.glb", b"glTF" + (2).to_bytes(4,"little") + (12).to_bytes(4,"little"))
            package.writestr("diagnostics.json", '{"warnings":[]}')
        for role, (name, _, _) in OUTPUTS.items():
            if role in {"part-metadata", "native-snapshot"}:
                (preview.parent / name).write_text("{}", encoding="utf-8")


def edit_request(source, **plan):
    digest = hashlib.sha256(source).hexdigest()
    return ConversionRequest(
        contractVersion="1.0",
        jobId=str(uuid4()),
        attempt=1,
        cadSystem="freecad",
        documentKind="part",
        source={"snapshotId": str(uuid4()), "rootPath": "Plate.FCStd", "size": len(source),
                "sha256": digest},
        requiredOutputs=["native-snapshot", "part-metadata", "model-preview",
                         "edited-source", "edit-report"],
        expiresAt=datetime.now(UTC) + timedelta(minutes=1),
        editPlan={"operation": "feature.parameter.set_value", "target_id": "Pad",
                  "parameter": "length_mm", "expected_value": 8, "new_value": 12,
                  "source_sha256": digest, **plan},
    )


def submit_edit(client, job, source):
    return client.post(
        "/api/v1/jobs",
        files={
            "request": ("request.json", job.model_dump_json(), "application/json"),
            "source": ("Plate.FCStd", source, "application/octet-stream"),
        },
        headers=KEY,
    )


def test_edit_job_converts_the_edited_document_and_publishes_it(tmp_path, monkeypatch):
    monkeypatch.setenv("MODELRYX_FREECAD_EDITING_ENABLED", "true")
    editor = Editor()
    app = create_app(adapter=editor, root=tmp_path, worker_key="test-key")
    source = b"native-plate"
    job = edit_request(source)
    with TestClient(app) as client:
        editing = client.get("/api/v1/capabilities", headers=KEY).json()["editing"]
        assert editing["documentKinds"] == ["part"]
        assert "feature.parameter.set_value" in editing["operations"]
        assert submit_edit(client, job, source).status_code == 202
        status = wait_for_terminal(app.state.store, job.jobId)
        assert status["state"] == "ReadyToPublish", status
        assert editor.plans == [job.editPlan]
        assert editor.sources == [b"native-plate-edited"]
        outputs = {item["role"]: item for item in status["result"]["outputs"]}
        edited = client.get(outputs["edited-source"]["downloadUrl"], headers=KEY)
        assert edited.content == b"native-plate-edited"
        report = client.get(outputs["edit-report"]["downloadUrl"], headers=KEY).json()
        assert report["observed_after"] == 12.0


def test_failed_edit_reports_freecads_reason(tmp_path):
    app = create_app(
        adapter=Editor(fail="Native parameter precondition failed"),
        root=tmp_path,
        worker_key="test-key",
    )
    source = b"native-plate"
    job = edit_request(source)
    with TestClient(app) as client:
        assert submit_edit(client, job, source).status_code == 202
        status = wait_for_terminal(app.state.store, job.jobId)
    assert status["state"] == "Failed"
    assert status["error"]["code"] == "EDIT_FAILED"
    assert status["error"]["message"] == (
        "FreeCAD could not apply the edit: Native parameter precondition failed"
    )
    assert "result" not in status


def test_editing_is_advertised_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("MODELRYX_FREECAD_EDITING_ENABLED", raising=False)
    app = create_app(adapter=Editor(), root=tmp_path, worker_key="test-key")
    with TestClient(app) as client:
        assert "editing" in client.get("/api/v1/capabilities", headers=KEY).json()


@pytest.mark.parametrize("value", ["false", "0", "no", "off", " False "])
def test_editing_is_not_advertised_when_switched_off(tmp_path, monkeypatch, value):
    monkeypatch.setenv("MODELRYX_FREECAD_EDITING_ENABLED", value)
    app = create_app(adapter=Editor(), root=tmp_path, worker_key="test-key")
    with TestClient(app) as client:
        assert "editing" not in client.get("/api/v1/capabilities", headers=KEY).json()


@pytest.mark.parametrize(
    "change",
    [
        {"documentKind": "assembly"},
        {"requiredOutputs": ["native-snapshot", "part-metadata", "model-preview"]},
        {"editPlan": {"operation": "x", "target_id": "Pad", "source_sha256": "0" * 64}},
        {"editPlan": {"operation": "x", "target_id": "Pad", "script": "import os"}},
    ],
)
def test_edit_requests_are_strict(change):
    source = b"native-plate"
    job = edit_request(source).model_copy(update=change)
    with pytest.raises(ValueError):
        job.check_profile()


def test_edit_outputs_need_an_edit_plan():
    source = b"native-plate"
    job = edit_request(source).model_copy(update={"editPlan": None})
    with pytest.raises(ValueError):
        job.check_profile()


def without_required_pdf(source, **changes):
    return request_for(source).model_copy(update={
        "requiredOutputs": [role for role in OUTPUTS if role != "drawing-pdf"],
        "preferredOutputs": ["drawing-pdf"],
        **changes,
    })


def test_late_drawing_pdf_does_not_lose_the_finished_model(tmp_path):
    class SlowDrawing(Converter):
        def export_drawing_pdf(self, source, output, *, timeout_seconds, cancellation_callback):
            output.write_bytes(b"half a PDF")
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                cancellation_callback()
                time.sleep(0.01)
            raise subprocess.TimeoutExpired("freecad", timeout_seconds)

    source = source_package()
    request = without_required_pdf(
        source, expiresAt=datetime.now(UTC) + timedelta(seconds=3)
    )
    jobs = JobStore(tmp_path, SlowDrawing())
    jobs.submit(request, io.BytesIO(source), "application/zip")
    jobs.start()
    try:
        record = wait_for_terminal(jobs, request.jobId)
    finally:
        jobs.close()
    assert record["state"] == "Partial", record
    assert (
        "The drawing PDF took too long and is missing. The model is complete."
        in record["result"]["warnings"]
    )
    roles = {output["role"] for output in record["result"]["outputs"]}
    assert "glb" in roles and "drawing-pdf" not in roles


@pytest.mark.parametrize(
    "content",
    ["", "{", "[]", "{}", '{"id": "%s"}', '{"id": "%s", "state": "Queued", "request": {}}'],
)
def test_damaged_job_file_does_not_stop_the_queue(tmp_path, content):
    broken = tmp_path / str(uuid4())
    broken.mkdir()
    (broken / "job.json").write_text(content.replace("%s", broken.name), encoding="utf-8")
    source = source_package()
    request = request_for(source)
    jobs = JobStore(tmp_path, Converter())
    jobs.start()
    try:
        jobs.submit(request, io.BytesIO(source), "application/zip")
        assert wait_for_terminal(jobs, request.jobId)["state"] == "Partial"
        # The same job can be sent again.
        again = request.model_copy(update={"jobId": broken.name})
        jobs.submit(again, io.BytesIO(source), "application/zip")
        assert wait_for_terminal(jobs, again.jobId)["state"] == "Partial"
    finally:
        jobs.close()
    aside = list(tmp_path.glob(".damaged-*"))
    assert len(aside) == 1 and (aside[0] / "job.json").is_file()
    os.utime(aside[0], (0, 0))
    jobs.remove_old_damaged()
    assert not aside[0].exists()


def test_queue_survives_an_error_and_finishes_the_interrupted_job(tmp_path, monkeypatch):
    source = source_package()
    request = request_for(source)
    jobs = JobStore(tmp_path, Converter())
    jobs.submit(request, io.BytesIO(source), "application/zip")
    process, calls = jobs.process, []

    def full_disk_once(record):
        calls.append(record["id"])
        if len(calls) == 1:
            jobs.write(record, state="Extracting")
            raise OSError("No space left on device")
        process(record)

    monkeypatch.setattr(jobs, "process", full_disk_once)
    monkeypatch.setattr(jobs.stop, "wait", lambda _seconds: time.sleep(0.01))
    jobs.start()
    try:
        assert wait_for_terminal(jobs, request.jobId)["state"] == "Partial"
        assert jobs.thread.is_alive() and calls == [request.jobId] * 2
    finally:
        jobs.close()


def test_unreadable_source_is_named_as_the_reason(tmp_path):
    class Failing(Converter):
        def convert(self, source, preview, **_kwargs):
            raise RuntimeError("Traceback with internal paths")

    source = source_package()
    request = request_for(source)
    jobs = JobStore(tmp_path, Failing())
    jobs.submit(request, io.BytesIO(source), "application/zip")
    jobs.start()
    try:
        error = wait_for_terminal(jobs, request.jobId)["error"]
    finally:
        jobs.close()
    assert error["code"] == "INVALID_SOURCE" and error["retryable"] is False
    assert error["message"] == "Root.FCStd is not a FreeCAD document, or it is damaged."


def test_refused_jobs_say_why(tmp_path):
    source = source_package()
    good = request_for(source)
    root = good.source.model_copy(update={"rootPath": "Part.step"})
    expired = good.model_copy(update={"expiresAt": datetime.now(UTC) - timedelta(minutes=1)})
    cases = [
        (good, source, "text/plain", "UNSUPPORTED_MEDIA_TYPE", "application/octet-stream"),
        (good, b"short", "application/zip", "SOURCE_SIZE_MISMATCH", "size"),
        (good, b"x" * len(source), "application/zip", "SOURCE_CHECKSUM_MISMATCH", "SHA-256"),
        (expired, source, "application/zip", "REQUEST_EXPIRED", "expired"),
        (good.model_copy(update={"source": root}), source, "application/zip",
         "INVALID_REQUEST", "source.rootPath"),
        (good.model_copy(update={"cadSystem": "other"}), source, "application/zip",
         "INVALID_REQUEST", "CAD system"),
    ]
    app = create_app(adapter=Converter(), root=tmp_path, worker_key="test-key")
    with TestClient(app) as client:
        for job, content, media_type, code, reason in cases:
            response = client.post("/api/v1/jobs", headers=KEY, files={
                "request": ("request.json", job.model_dump_json(), "application/json"),
                "source": ("source.zip", content, media_type),
            })
            assert response.status_code == 400
            assert response.json()["code"] == code
            assert reason in response.json()["detail"]
        assert app.state.store.records() == []


def step_job(source, **changes):
    return request_for(source).model_copy(update={
        "requiredOutputs": ["native-snapshot", "part-metadata", "model-preview"],
        "preferredOutputs": ["glb", "step"],
        **changes,
    })


def run_step_job(tmp_path, export, **changes):
    converter = Converter()
    converter.export_step = export
    source = source_package()
    request = step_job(source, **changes)
    jobs = JobStore(tmp_path, converter)
    jobs.submit(request, io.BytesIO(source), "application/zip")
    jobs.start()
    try:
        return wait_for_terminal(jobs, request.jobId)
    finally:
        jobs.close()


def step_failure(source, output, **_kwargs):
    output.write_bytes(b"half a file")
    raise RuntimeError("FreeCAD crashed")


@pytest.mark.parametrize(
    ("export", "delivered", "warning"),
    [
        (lambda source, output, **_: output.write_bytes(b"ISO-10303-21;"), True, None),
        # A document without shapes, such as a mesh, is no problem.
        (lambda source, output, **_: None, False, None),
        (lambda source, output, **_: output.write_bytes(b"no STEP"), False,
         "FreeCAD could not export the STEP file."),
        (step_failure, False, "FreeCAD could not export the STEP file."),
    ],
)
def test_step_file_is_an_extra(tmp_path, export, delivered, warning):
    record = run_step_job(tmp_path, export)
    assert record["state"] == "Partial", record
    roles = {output["role"] for output in record["result"]["outputs"]}
    assert ("step" in roles) is delivered and "glb" in roles
    # The fake converter always gives one warning of its own.
    assert record["result"]["warnings"] == ["Example warning"] + ([warning] if warning else [])


def test_required_step_file_must_exist(tmp_path):
    record = run_step_job(
        tmp_path, lambda source, output, **_: None,
        requiredOutputs=["native-snapshot", "part-metadata", "model-preview", "step"],
        preferredOutputs=[],
    )
    assert record["state"] == "Failed"


@pytest.mark.parametrize(("value", "offered"), [(None, True), ("true", True), ("false", False)])
def test_step_file_can_be_switched_off(tmp_path, monkeypatch, value, offered):
    if value is None:
        monkeypatch.delenv("MODELRYX_FREECAD_STEP_ENABLED", raising=False)
    else:
        monkeypatch.setenv("MODELRYX_FREECAD_STEP_ENABLED", value)
    app = create_app(adapter=Converter(), root=tmp_path, worker_key="test-key")
    with TestClient(app) as client:
        capabilities = client.get("/api/v1/capabilities", headers=KEY).json()
    preferred = capabilities["processingProfile"]["preferredOutputs"]
    assert set(preferred) == set(capabilities["documentKinds"])
    assert ("step" in capabilities["outputRoles"]) is offered
    assert ("step" in preferred["part"]) is ("step" in preferred["assembly"]) is offered
    assert preferred["drawing"] == ["glb", "drawing-pdf"]
    assert preferred["part"][-1] == preferred["assembly"][-1] == "drawing-pdf"


@pytest.mark.parametrize(
    ("kind", "pages", "exports", "warning"),
    [
        ("part", True, 1, None),
        ("assembly", True, 1, None),
        # No page: do not start the FreeCAD window, and nothing is missing.
        ("part", False, 0, None),
        ("drawing", False, 1, "FreeCAD document contains no exportable drawing pages."),
    ],
)
def test_pages_inside_a_model_file_are_exported(tmp_path, kind, pages, exports, warning):
    class Pages(Editor):
        calls = 0

        def export_drawing_pdf(self, source, output, **_kwargs):
            self.calls += 1
            if pages:
                output.write_bytes(b"%PDF-1.4\n%%EOF\n")

    page = '<Object type="TechDraw::DrawPage" name="Page"/>' if pages else ""
    package = io.BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr(
            "Document.xml",
            f'<Document><Objects><Object type="Part::Box" name="Box"/>{page}</Objects></Document>',
        )
    source = package.getvalue()
    request = edit_request(source).model_copy(update={
        "editPlan": None,
        "documentKind": kind,
        "requiredOutputs": ["native-snapshot", "part-metadata", "model-preview"],
        "preferredOutputs": ["glb", "drawing-pdf"],
    })
    converter = Pages()
    jobs = JobStore(tmp_path, converter)
    jobs.submit(request, io.BytesIO(source), "application/octet-stream")
    jobs.start()
    try:
        record = wait_for_terminal(jobs, request.jobId)
    finally:
        jobs.close()
    assert converter.calls == exports
    assert record["result"]["warnings"] == ([warning] if warning else [])
    roles = {output["role"] for output in record["result"]["outputs"]}
    assert ("drawing-pdf" in roles) is pages


def run_part(tmp_path, converter, source, roles):
    request = edit_request(source).model_copy(update={
        "editPlan": None,
        "requiredOutputs": ["native-snapshot", "part-metadata", "model-preview"],
        "preferredOutputs": ["glb", *roles],
    })
    jobs = JobStore(tmp_path, converter)
    jobs.submit(request, io.BytesIO(source), "application/octet-stream")
    jobs.start()
    try:
        record = wait_for_terminal(jobs, request.jobId)
    finally:
        jobs.close()
    return record, {output["role"] for output in record["result"]["outputs"]}


@pytest.mark.parametrize("fails", [False, True])
def test_files_for_printing_are_made_together(tmp_path, fails):
    class Printing(Editor):
        calls = 0

        def export_mesh(self, source, outputs, **limits):
            self.calls += 1
            assert [output.name for output in outputs] == ["model.stl", "model.3mf"]
            super().export_mesh(source, outputs, **limits)
            if fails:
                raise RuntimeError("The surface could not be closed")

    converter = Printing()
    record, roles = run_part(tmp_path, converter, b"native", ["mesh-stl", "mesh-3mf"])
    assert converter.calls == 1
    assert {"mesh-stl", "mesh-3mf"}.isdisjoint(roles) is fails and "glb" in roles
    assert record["result"]["warnings"] == (
        ["FreeCAD could not export the 3D printing file."] if fails else []
    )


@pytest.mark.parametrize(
    ("available", "made"), [(["Small", "Large"], True), (["Only"], False), (None, False)]
)
def test_only_a_part_with_sizes_gets_a_list_of_them(tmp_path, available, made):
    class Sized(Editor):
        def convert(self, source, preview, **limits):
            super().convert(source, preview, **limits)
            states = [] if available is None else [{"kind": "model_state", "available": available}]
            (preview.parent / OUTPUTS["part-metadata"][0]).write_text(
                json.dumps({"configurations": states}), encoding="utf-8"
            )

    record, roles = run_part(tmp_path, Sized(), b"native", ["size-family"])
    assert ("size-family" in roles) is made
    assert record["result"]["warnings"] == []


@pytest.mark.parametrize(
    ("variable", "missing"),
    [
        ("MODELRYX_FREECAD_MESH_ENABLED", {"mesh-stl", "mesh-3mf"}),
        ("MODELRYX_FREECAD_SIZES_ENABLED", {"size-family"}),
    ],
)
def test_print_files_and_sizes_can_be_switched_off(tmp_path, monkeypatch, variable, missing):
    extra = {"step", "mesh-stl", "mesh-3mf", "size-family"}

    def offered():
        app = create_app(adapter=Converter(), root=tmp_path, worker_key="test-key")
        with TestClient(app) as client:
            found = client.get("/api/v1/capabilities", headers=KEY).json()
        preferred = found["processingProfile"]["preferredOutputs"]
        assert extra & set(preferred["assembly"]) == {"step"}
        assert extra & set(preferred["part"]) == extra & set(found["outputRoles"])
        return extra & set(found["outputRoles"])

    assert offered() == extra
    monkeypatch.setenv(variable, "false")
    assert offered() == extra - missing


class Configurable(Editor):
    def __init__(self, fail=None):
        super().__init__()
        self.fail = fail
        self.chosen = []

    def apply_configuration(self, source, name, **_kwargs):
        self.chosen.append(name)
        if self.fail:
            raise RuntimeError(f"Traceback (most recent call last):\nValueError: {self.fail}\n")
        source.write_bytes(source.read_bytes() + b"-" + name.encode())


def configured_request(source, name="Large"):
    return ConversionRequest.model_validate({
        **edit_request(source).model_dump(mode="json"),
        "editPlan": None,
        "requiredOutputs": ["native-snapshot", "part-metadata", "model-preview"],
        "configuration": {"name": name},
    })


def test_chosen_configuration_is_converted(tmp_path):
    converter = Configurable()
    app = create_app(adapter=converter, root=tmp_path, worker_key="test-key")
    source = b"native-plate"
    job = configured_request(source)
    with TestClient(app) as client:
        capabilities = client.get("/api/v1/capabilities", headers=KEY).json()
        assert capabilities["modelStateSelection"] is True
        assert set(capabilities["modelStateSourceExtensions"]) <= set(
            capabilities["sourceExtensions"]
        )
        assert submit_edit(client, job, source).status_code == 202
        record = wait_for_terminal(app.state.store, job.jobId)
    assert record["state"] == "ReadyToPublish", record
    assert converter.sources == [b"native-plate-Large"]
    # The result repeats the request, which names the source as it was sent.
    assert record["result"]["configuration"] == {"name": "Large"}
    assert record["result"]["sourceSha256"] == hashlib.sha256(source).hexdigest()


def test_unknown_configuration_is_explained(tmp_path):
    converter = Configurable(fail="The file has no configuration 'Huge'. It has: Small, Large")
    source = b"native-plate"
    # A real document, so that the file itself is not to blame.
    package = io.BytesIO()
    with ZipFile(package, "w") as archive:
        archive.writestr("Document.xml", "<Document/>")
    source = package.getvalue()
    job = configured_request(source, "Huge")
    jobs = JobStore(tmp_path, converter)
    jobs.submit(job, io.BytesIO(source), "application/octet-stream")
    jobs.start()
    try:
        error = wait_for_terminal(jobs, job.jobId)["error"]
    finally:
        jobs.close()
    assert error["code"] == "CONFIGURATION_FAILED" and error["retryable"] is False
    assert error["message"] == (
        "FreeCAD could not use the configuration: "
        "The file has no configuration 'Huge'. It has: Small, Large"
    )
    assert converter.sources == []


def test_edit_cannot_choose_a_configuration():
    source = b"native-plate"
    job = edit_request(source).model_copy(
        update={"configuration": configured_request(source).configuration}
    )
    with pytest.raises(ValueError, match="cannot choose a configuration"):
        job.check_profile()
