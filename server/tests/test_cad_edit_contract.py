"""Edit contract version 1: the server sends a checked plan in the worker's conversion job."""

import hashlib
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from modelryx.core.config import Settings
from modelryx.services.cad_remote import EDIT_EXTRA_OUTPUTS, OUTPUTS, convert_remote
from modelryx.services.external_workers import validate_editing_capabilities

EDITING = {
    "version": "1",
    "documentKinds": ["part"],
    "operations": ["feature.parameter.set_value", "sketch.constraint.set_value"],
}
PLAN = {
    "operation": "feature.parameter.set_value",
    "target_id": "Pad",
    "parameter": "length_mm",
    "expected_value": 8.0,
    "new_value": 12.0,
    "source_sha256": "0" * 64,
}


def test_editing_capabilities_are_strict():
    assert validate_editing_capabilities(EDITING, ["part", "assembly"])["operations"] == sorted(
        EDITING["operations"]
    )
    for bad in (
        {**EDITING, "version": "2"},
        {**EDITING, "documentKinds": ["assembly"]},
        {**EDITING, "operations": ["shell.run"]},
        {**EDITING, "operations": []},
        {**EDITING, "extra": True},
        "yes",
    ):
        with pytest.raises(ValueError):
            validate_editing_capabilities(bad, ["part"])
    with pytest.raises(ValueError):
        validate_editing_capabilities(EDITING, ["drawing"])


def fake_worker(monkeypatch, editing, sent, extra=()):
    contents = {role: role.encode() for role in [*OUTPUTS, "edited-source", "edit-report", *extra]}
    media = {"edited-source": "application/octet-stream", "edit-report": "application/json"}
    media.update({role: value[1] for role, value in EDIT_EXTRA_OUTPUTS.items()})
    media.update({role: value[1] for role, value in OUTPUTS.items()})

    def handle(request):
        if request.url.path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "contractVersion": "1.0",
                    "cadSystem": "freecad",
                    "documentKinds": ["part"],
                    "outputRoles": list(contents),
                    **({"editing": editing} if editing else {}),
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            body = request.read()
            start = body.index(b'{"contractVersion"')
            envelope = json.loads(body[start : body.index(b"\r\n--", start)])
            sent.update(envelope)
            return httpx.Response(202, json={})
        if "/outputs/" in request.url.path:
            return httpx.Response(200, content=contents[request.url.path.rsplit("/", 1)[-1]])
        result = {
            **{key: sent[key] for key in ("contractVersion", "jobId", "attempt", "cadSystem")},
            "configuration": None,
            "sourceSha256": sent["source"]["sha256"],
            "adapterVersion": "test",
            "status": "complete",
            "warnings": [],
            "outputs": [
                {
                    "role": role,
                    "mediaType": media[role],
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "downloadUrl": f"/api/v1/jobs/{sent['jobId']}/outputs/{role}",
                    "provenance": {"generator": "test", "source_role": "PRIMARY"},
                }
                for role, content in contents.items()
            ],
        }
        return httpx.Response(
            200, json={"id": sent["jobId"], "state": "ReadyToPublish", "result": result}
        )

    original = httpx.Client
    monkeypatch.setattr(
        "modelryx.services.cad_remote.httpx.Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )


def run(tmp_path, plan):
    source_dir = tmp_path / "upload"
    source_dir.mkdir()
    source = source_dir / "Plate.FCStd"
    source.write_bytes(b"plate")
    output = tmp_path / "preview.pfg"
    settings = Settings(internal_worker_key="secret", converter_version="test")
    job = SimpleNamespace(id=uuid.uuid4(), attempt_count=1, snapshot_id=uuid.uuid4())
    convert_remote(
        source,
        source_dir,
        output,
        settings,
        job,
        "part",
        lambda: None,
        lambda *_: None,
        endpoint="http://freecad",
        edit_plan=plan,
    )
    return output


def test_edit_job_sends_the_plan_and_downloads_the_edited_file(tmp_path, monkeypatch):
    sent = {}
    fake_worker(monkeypatch, EDITING, sent)
    output = run(tmp_path, PLAN)
    assert sent["editPlan"] == PLAN
    assert {"edited-source", "edit-report"} <= set(sent["requiredOutputs"])
    assert (tmp_path / "edited-source.native").read_bytes() == b"edited-source"
    assert (tmp_path / "edit-report.json").read_bytes() == b"edit-report"
    assert output.read_bytes() == b"modelryx-preview"


def test_edit_job_brings_the_step_file_and_drawing_of_the_edited_part(tmp_path, monkeypatch):
    sent = {}
    fake_worker(monkeypatch, EDITING, sent, extra=("step", "drawing-pdf"))
    run(tmp_path, PLAN)
    assert sent["preferredOutputs"] == ["step", "drawing-pdf"]
    assert (tmp_path / "model.step").read_bytes() == b"step"
    assert (tmp_path / "drawing.pdf").read_bytes() == b"drawing-pdf"


def test_only_an_edited_part_brings_print_files_and_sizes(tmp_path, monkeypatch):
    extra = ("step", "mesh-stl", "mesh-3mf", "size-family")
    sent = {}
    fake_worker(monkeypatch, EDITING, sent, extra=extra)
    run(tmp_path, PLAN)
    assert sent["preferredOutputs"] == list(extra)
    assert (tmp_path / "model.stl").read_bytes() == b"mesh-stl"
    assert (tmp_path / "sizes.zip").read_bytes() == b"size-family"


def test_a_new_part_brings_only_what_is_shown_before_the_check_in(tmp_path, monkeypatch):
    sent = {}
    editing = {**EDITING, "operations": ["part.create"]}
    fake_worker(monkeypatch, editing, sent, extra=("step", "mesh-stl", "size-family"))
    # The fake worker returns every file that it offers, wanted or not.
    with pytest.raises(RuntimeError, match="result is invalid"):
        run(tmp_path, {**PLAN, "operation": "part.create"})
    assert sent["preferredOutputs"] == ["step"]


def test_drawing_job_requires_the_pdf(tmp_path, monkeypatch):
    sent = {}
    plan = {**PLAN, "operation": "drawing.create"}
    editing = {**EDITING, "operations": ["drawing.create"]}
    fake_worker(monkeypatch, editing, sent, extra=("step", "drawing-pdf"))
    run(tmp_path, plan)
    assert "drawing-pdf" in sent["requiredOutputs"] and sent["preferredOutputs"] == ["step"]


def test_drawing_needs_a_worker_that_makes_pdf_files(tmp_path, monkeypatch):
    fake_worker(monkeypatch, {**EDITING, "operations": ["drawing.create"]}, {})
    with pytest.raises(RuntimeError, match="cannot make a PDF"):
        run(tmp_path, {**PLAN, "operation": "drawing.create"})


def test_edit_is_not_sent_to_a_worker_that_does_not_offer_it(tmp_path, monkeypatch):
    sent = {}
    fake_worker(monkeypatch, None, sent)
    with pytest.raises(RuntimeError, match="does not offer this edit"):
        run(tmp_path, PLAN)
    assert sent == {}
