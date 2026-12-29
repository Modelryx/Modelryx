"""New parts from a form: the queue, the result, and the way to the check-in page.

Everything here runs without a CAD system; the worker's own tests build real parts.
"""

import hashlib
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.cad import part_drafts
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.metadata import accept_part_metadata
from modelryx.models import AuditLog, PartDraft, StagingSession, User
from modelryx.services import general_worker
from modelryx.services.general_worker import WorkerClaims, maintain_part_drafts
from modelryx.services.reconcile import reconcile
from modelryx.services.storage import get_storage
from sqlalchemy import delete, select
from test_metadata_schema import valid_metadata

client = TestClient(app)
URL = "/api/v1/part-drafts"
FORM = {
    "shape": "l_bracket",
    "sizes": {"width": 50, "height": 50, "depth": 40, "thickness": 5},
    "holes": [{"name": "base", "diameter": 6.6, "positions": [[30, 10], [30, 30]]}],
}
GLB = b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little")
WORKER = {
    "id": "builder",
    "name": "Builder",
    "url": "http://builder.invalid",
    "enabled": True,
    "capabilities": {
        "cadSystem": "builder",
        "workerVersion": "1.0",
        "sourceExtensions": [".prt"],
        "outputRoles": ["modelryx-preview", "edited-source", "edit-report", "step"],
        "editing": {"version": "1", "documentKinds": ["part"], "operations": ["part.create"]},
    },
}


@pytest.fixture(autouse=True)
def workers(monkeypatch):
    offered = [WORKER]
    monkeypatch.setattr(part_drafts, "editing_workers", lambda *_: offered)

    def one(_db, _settings, worker_id):
        found = next((w for w in offered if w["id"] == worker_id), None)
        if found is None:
            raise ValueError("unknown")
        return found

    monkeypatch.setattr(part_drafts, "editing_worker", one)
    with SessionLocal() as db:
        db.execute(delete(PartDraft))
        db.commit()
    yield offered
    with SessionLocal() as db:
        db.execute(delete(PartDraft))
        db.commit()


@pytest.fixture
def cad(monkeypatch):
    """A CAD worker that returns a finished part. ``cad.during`` runs while it is busy."""

    class Worker:
        sent: list = []
        during = staticmethod(lambda check: None)
        report: dict = {}
        content = b""

    worker = Worker()
    worker.sent, worker.content = [], b"native " + uuid.uuid4().bytes

    def convert(source, workspace, output, settings, job, kind, check, *_args, edit_plan, **_kw):
        worker.sent.append((source.name, json.loads(source.read_text()), edit_plan, job))
        assert edit_plan["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        assert [path.name for path in workspace.iterdir()] == [source.name]
        worker.during(check)
        (output.parent / "edited-source.native").write_bytes(worker.content)
        report = {
            "output_sha256": hashlib.sha256(worker.content).hexdigest(),
            "requested_postconditions_passed": True,
            "feature_errors": [],
            "geometry": {"all_shapes_valid": True, "solid_count": 1},
            "observed_after": {"size_mm": [50, 40, 50], "holes": 2},
            **worker.report,
        }
        (output.parent / "edit-report.json").write_text(json.dumps(report))
        with zipfile.ZipFile(output, "w") as package:
            package.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "format": "Modelryx Graphics",
                        "version": 1,
                        "model": "model.glb",
                        "modelPreview": "model-preview.json",
                    }
                ),
            )
            package.writestr("model.glb", GLB)
            package.writestr("model-preview.json", json.dumps({"schemaVersion": 1, "items": []}))
        output.with_suffix(".cad-raw-metadata.json").write_text("{}")
        output.with_suffix(".part-metadata.json").write_text(json.dumps(valid_metadata()))
        (output.parent / "model.step").write_bytes(b"ISO-10303-21; step")

    monkeypatch.setattr("modelryx.cad.execution.convert_remote", convert)
    return worker


def headers_for(role: str) -> dict[str, str]:
    subject = f"part-draft-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(
            User(
                external_subject=subject,
                display_name=role,
                role=role,
                is_active=True,
                auth_version=0,
            )
        )
        db.commit()
    principal = Principal(subject=subject, display_name=role, roles=(role,))
    return {"Authorization": "Bearer " + create_access_token(principal)}


def create(name="Wall bracket", form=FORM, headers=AUTH, **more):
    return client.post(URL, headers=headers, json={"name": name, "form": form, **more})


def created(**values) -> str:
    response = create(**values)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def get(draft_id: str) -> dict:
    response = client.get(f"{URL}/{draft_id}", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


def work(monkeypatch) -> bool:
    """One turn of a job slot, for new parts only."""
    monkeypatch.setattr("modelryx.services.staging_workflow.claim_staging_workflow", lambda _: None)
    monkeypatch.setattr("modelryx.services.processing.claim_job", lambda _: None)
    return general_worker.run_job_slot_once(WorkerClaims(), get_settings())


def change(draft_id: str, **values) -> None:
    with SessionLocal() as db:
        draft = db.get(PartDraft, uuid.UUID(draft_id))
        for name, value in values.items():
            setattr(draft, name, value)
        db.commit()


def stored(draft_id: str) -> list[str]:
    return [
        item.key for item in get_storage(get_settings()).iter_objects(f"part-drafts/{draft_id}")
    ]


def test_part_is_built_looked_at_and_taken_to_the_check_in(monkeypatch, cad):
    draft_id = created(name='Wall/bracket  "A"')
    queued = get(draft_id)
    assert (queued["status"], queued["file_name"]) == ("QUEUED", "Wall bracket A.prt")
    assert client.post(f"{URL}/{draft_id}/check-in", headers=AUTH).status_code == 409
    assert work(monkeypatch) and not work(monkeypatch)

    [(name, form, plan, job)] = cad.sent
    assert name == "Wall bracket A.prt"
    assert form == queued["form"]
    # The worker gets the checked form, with everything filled in.
    assert form["holes"][0] == {
        "name": "BaseHole",
        "face": "base",
        "diameter": 6.6,
        "positions": [[30, 10], [30, 30]],
    }
    assert (plan["operation"], plan["new_value"], plan["expected_value"]) == ("part.create", {}, {})
    assert (str(job.id), job.attempt_count) == (draft_id, 1)

    ready = get(draft_id)
    assert (ready["status"], ready["detail"]) == ("READY", None)
    assert ready["measured"] == {"size_mm": [50, 40, 50], "holes": 2}
    assert ready["sizes"][0] == {"label": "Width", "value": "50 mm", "assumed": False}
    assert "2 × ⌀6.6 mm, through, base" in [size["value"] for size in ready["sizes"]]
    assert (ready["left_out"], ready["can_check_in"], ready["item_id"]) == ([], True, None)
    assert set(ready["files"]) == {"source", "model", "preview", "metadata", "step"}
    assert client.get(ready["files"]["model"]["url"], headers=AUTH).content == GLB
    source = client.get(ready["files"]["source"]["url"], headers=AUTH)
    assert source.content == cad.content
    assert "Wall%20bracket%20A.prt" in source.headers["content-disposition"]
    assert client.get(f"{URL}/{draft_id}/files/secrets", headers=AUTH).status_code == 404

    first = client.post(f"{URL}/{draft_id}/check-in", headers=AUTH)
    assert first.status_code == 200, first.text
    staging_id = first.json()["staging_id"]
    # Pressing the button twice does not make two uploads.
    assert client.post(f"{URL}/{draft_id}/check-in", headers=AUTH).json() == first.json()
    staging = client.get(f"/api/v1/staging/{staging_id}", headers=AUTH).json()
    [file] = staging["files"]
    assert (file["filename"], file["state"]) == ("Wall bracket A.prt", "VERIFIED")
    assert file["sha256"] == hashlib.sha256(cad.content).hexdigest()
    # The check-in page loads the file itself, for its owner only.
    loaded = client.get(file["upload_url"], headers=AUTH)
    assert (loaded.status_code, loaded.content) == (200, cad.content)
    stranger = headers_for("designer")
    assert client.get(file["upload_url"], headers=stranger).status_code == 404
    duplicates = f"/api/v1/staging/{staging_id}/duplicates"
    assert client.get(duplicates, headers=stranger).status_code == 404
    assert get(draft_id)["can_check_in"] is True
    with SessionLocal() as db:
        row = db.get(StagingSession, uuid.UUID(staging_id))
        assert row.operation == "CREATE_ITEM"
        assert row.metadata_json == accept_part_metadata(valid_metadata())
        assert row.status in {"APPROVED", "REVIEW_REQUIRED"}
        actions = set(
            db.scalars(select(AuditLog.action).where(AuditLog.entity_id == uuid.UUID(draft_id)))
        )
    assert actions == {"part_draft.created", "part_draft.built", "part_draft.checked_in"}
    assert client.post(f"{URL}/{draft_id}/discard", headers=AUTH).status_code == 409

    # A cancelled upload is no dead end.
    with SessionLocal() as db:
        db.get(StagingSession, uuid.UUID(staging_id)).status = "CANCELLED"
        db.commit()
    assert client.get(file["upload_url"], headers=AUTH).status_code == 409
    assert get(draft_id)["can_check_in"] is True
    again = client.post(f"{URL}/{draft_id}/check-in", headers=AUTH)
    assert again.status_code == 200 and again.json()["staging_id"] != staging_id


@pytest.mark.parametrize(
    ("status", "result", "expected"),
    [
        ("PREPARING", {"workflow": {"state": "RUNNING"}}, (False, None)),
        # The check-in stopped with a question, so its page is needed again.
        ("PREPARING", {"workflow": {"state": "REVIEW_REQUIRED"}}, (True, None)),
        ("COMPLETED", {"item_id": str(uuid.UUID(int=7))}, (False, str(uuid.UUID(int=7)))),
        ("PROMOTED", {}, (False, None)),
    ],
)
def test_the_page_knows_how_the_check_in_went(monkeypatch, cad, status, result, expected):
    draft_id = created()
    work(monkeypatch)
    opened = client.post(f"{URL}/{draft_id}/check-in", headers=AUTH).json()
    with SessionLocal() as db:
        staging = db.get(StagingSession, uuid.UUID(opened["staging_id"]))
        staging.status, staging.result_json = status, result
        db.commit()
    draft = get(draft_id)
    assert (draft["can_check_in"], draft["item_id"]) == expected


def test_a_part_with_the_same_shape_is_offered(monkeypatch, cad):
    from modelryx.models import DuplicateCandidate, DuplicateCheck, Item, Revision

    draft_id = created()
    work(monkeypatch)
    staging_id = client.post(f"{URL}/{draft_id}/check-in", headers=AUTH).json()["staging_id"]
    number = f"DRAFT-{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        owner = db.get(PartDraft, uuid.UUID(draft_id)).owner_id
        check = db.scalar(
            select(DuplicateCheck)
            .where(DuplicateCheck.source_staging_id == uuid.UUID(staging_id))
            .order_by(DuplicateCheck.created_at.desc())
        )
        db.execute(
            delete(DuplicateCandidate).where(DuplicateCandidate.duplicate_check_id == check.id)
        )
        item = Item(part_number=number, name="Old bracket", created_by=owner)
        db.add(item)
        db.flush()
        for code, kind, score in (
            ("A", "likely_duplicate", 0.91),
            ("B", "engineering_duplicate", 0.99),
            ("C", "similar", 0.8),
        ):
            revision = Revision(
                part_id=item.id,
                revision_code=code,
                cad_system="Builder",
                native_format="PRT",
                metadata_json={},
                package_sha256=hashlib.sha256(f"{number}{code}".encode()).hexdigest(),
                state="READY",
                created_by=owner,
            )
            db.add(revision)
            db.flush()
            db.add(
                DuplicateCandidate(
                    duplicate_check_id=check.id,
                    candidate_revision_id=revision.id,
                    classification=kind,
                    score_breakdown_json={"combined": score},
                    reasons_json=[],
                    differences_json=[],
                    recommended_action="review",
                )
            )
        db.commit()
        check_id = str(check.id)
    found = client.get(f"/api/v1/staging/{staging_id}/duplicates", headers=AUTH)
    assert found.status_code == 200, found.text
    # Best first, and without the part that is only similar.
    assert [(row["revision_code"], row["classification"]) for row in found.json()] == [
        ("B", "engineering_duplicate"),
        ("A", "likely_duplicate"),
    ]
    best = found.json()[0]
    assert (best["item_number"], best["duplicate_check_id"]) == (number, check_id)


def test_all_problems_of_a_form_are_reported_before_anything_is_queued():
    wrong = create(form={"shape": "plate", "sizes": {"width": 50}})
    assert wrong.status_code == 422
    assert wrong.json()["detail"]["problems"] == [
        "The depth is missing",
        "The thickness is missing",
    ]
    code = create(form={**FORM, "script": "import os"})
    assert "unknown fields: script" in code.json()["detail"]["problems"][0]
    assert create(name=" \t ").status_code == 422
    assert create(form={**FORM, "material": "x" * 70_000}).status_code == 422
    assert client.get(URL, headers=AUTH).json() == []


def test_a_worker_must_offer_new_parts(workers):
    assert create(worker_id="other").status_code == 409
    editing = {**WORKER["capabilities"]["editing"], "operations": ["material.set"]}
    workers[:] = [{**WORKER, "capabilities": {**WORKER["capabilities"], "editing": editing}}]
    refused = create()
    assert refused.status_code == 409
    assert "can build new parts" in refused.json()["detail"]


def test_only_the_owner_sees_a_part_and_viewers_make_none(monkeypatch, cad):
    draft_id = created()
    other = headers_for("designer")
    assert client.get(f"{URL}/{draft_id}", headers=other).status_code == 404
    assert client.post(f"{URL}/{draft_id}/discard", headers=other).status_code == 404
    assert client.get(URL, headers=other).json() == []
    assert create(headers=headers_for("reader")).status_code == 403


def test_nobody_fills_the_queue_alone():
    for _ in range(part_drafts.MAX_OPEN_DRAFTS):
        created()
    assert create().status_code == 409


def test_the_words_of_the_worker_reach_the_person(monkeypatch, cad):
    def refuse(_check):
        raise RuntimeError("The volume of the part is not right")

    cad.during = refuse
    draft_id = created()
    work(monkeypatch)
    failed = get(draft_id)
    assert (failed["status"], failed["detail"]) == ("FAILED", "The volume of the part is not right")
    assert stored(draft_id) == []


@pytest.mark.parametrize(
    "report",
    [
        {"output_sha256": "0" * 64},
        {"feature_errors": ["Pad"]},
        {"geometry": {"all_shapes_valid": False, "solid_count": 1}},
        {"requested_postconditions_passed": False},
    ],
)
def test_a_part_that_was_not_verified_is_not_offered(monkeypatch, cad, report):
    cad.report = report
    draft_id = created()
    work(monkeypatch)
    assert get(draft_id)["status"] == "FAILED"
    assert client.post(f"{URL}/{draft_id}/check-in", headers=AUTH).status_code == 409


def test_a_busy_worker_is_asked_again(monkeypatch, cad):
    def busy(_check):
        request = httpx.Request("POST", "http://builder.invalid/api/v1/jobs")
        raise httpx.HTTPStatusError(
            "no", request=request, response=httpx.Response(429, request=request)
        )

    cad.during = busy
    draft_id = created()
    work(monkeypatch)
    waiting = get(draft_id)
    assert waiting["status"] == "QUEUED"
    assert waiting["detail"] == "The CAD worker did not accept the job (HTTP 429)"
    assert not work(monkeypatch)  # Not at once.
    change(draft_id, available_at=datetime.now(UTC))
    cad.during = lambda _check: None
    assert work(monkeypatch)
    assert (get(draft_id)["status"], get(draft_id)["detail"]) == ("READY", None)

    cad.during = busy
    last = created()
    change(last, attempt_count=part_drafts.MAX_ATTEMPTS - 1)
    work(monkeypatch)
    assert get(last)["status"] == "FAILED"


def test_a_discarded_part_stops_and_leaves_no_files(monkeypatch, cad):
    draft_id = created()

    def discard(check):
        check()
        assert client.post(f"{URL}/{draft_id}/discard", headers=AUTH).status_code == 200
        with pytest.raises(part_drafts.PartDraftStopped):
            check()
        # Too late for the CAD worker: the result arrives anyway.

    cad.during = discard
    work(monkeypatch)
    assert get(draft_id)["status"] == "DISCARDED"
    assert stored(draft_id) == []
    assert client.get(URL, headers=AUTH).json() == []


def test_a_stopped_general_worker_does_not_lose_or_repeat_a_part(monkeypatch, cad):
    draft_id = created()

    def lose_lease(check):
        # The lease is renewed while the CAD worker is busy.
        change(draft_id, lease_expires_at=datetime.now(UTC) + timedelta(seconds=5))
        check()
        with SessionLocal() as db:
            left = db.get(PartDraft, uuid.UUID(draft_id)).lease_expires_at - datetime.now(UTC)
            assert left > part_drafts.RENEW_BEFORE
            maintain_part_drafts(db, get_settings())
        check()
        # This process hangs, and another one takes over.
        change(draft_id, lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        with SessionLocal() as db:
            maintain_part_drafts(db, get_settings())
        cad.during = lambda _check: None
        assert work(monkeypatch)
        assert get(draft_id)["status"] == "READY"

    cad.during = lose_lease
    work(monkeypatch)
    ready = get(draft_id)
    assert ready["status"] == "READY"
    assert client.get(ready["files"]["source"]["url"], headers=AUTH).content == cad.content
    assert all(f"/{draft_id}/2/" in key for key in stored(draft_id))

    crashing = created()
    for _ in range(part_drafts.MAX_CRASHES):
        with SessionLocal() as db:
            assert part_drafts.claim_part_draft(db).id == uuid.UUID(crashing)
        change(crashing, lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        with SessionLocal() as db:
            maintain_part_drafts(db, get_settings())
    assert get(crashing)["status"] == "FAILED"


def test_files_stay_until_the_part_expires(monkeypatch, cad):
    draft_id = created()
    work(monkeypatch)
    files = stored(draft_id)
    assert len(files) == 5
    monkeypatch.setattr(
        "modelryx.services.reconcile.get_settings",
        lambda: get_settings().model_copy(update={"orphan_grace_seconds": -60}),
    )
    assert not set(files) & set(reconcile().orphaned)
    with SessionLocal() as db:
        maintain_part_drafts(db, get_settings())
    assert stored(draft_id) == files
    change(draft_id, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    with SessionLocal() as db:
        maintain_part_drafts(db, get_settings())
    assert stored(draft_id) == []
    assert client.get(f"{URL}/{draft_id}", headers=AUTH).status_code == 404


def test_a_damaged_file_is_not_checked_in(monkeypatch, cad):
    draft_id = created()
    work(monkeypatch)
    [source] = [key for key in stored(draft_id) if key.endswith("edited-source.native")]
    get_storage(get_settings()).put_bytes(source, b"damaged")
    refused = client.post(f"{URL}/{draft_id}/check-in", headers=AUTH)
    assert refused.status_code == 409 and "damaged" in refused.json()["detail"]


def test_a_refused_check_in_gives_the_reason_and_leaves_no_file(monkeypatch, cad):
    draft_id = created()
    work(monkeypatch)
    storage = get_storage(get_settings())
    before = {row.key for row in storage.iter_objects("staging/")}

    def refuse(*args, **kwargs):
        assert {row.key for row in storage.iter_objects("staging/")} > before
        raise HTTPException(422, "Complete geometry metadata is required")

    with monkeypatch.context() as patched:
        patched.setattr("modelryx.api.part_drafts.record_staging_metadata", refuse)
        refused = client.post(f"{URL}/{draft_id}/check-in", headers=AUTH)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Complete geometry metadata is required"
    assert {row.key for row in storage.iter_objects("staging/")} == before
    assert client.post(f"{URL}/{draft_id}/check-in", headers=AUTH).status_code == 200


def test_file_names_are_accepted_everywhere():
    names = ["CON", "...", "a:b*c?", "  Träger 5 ", "x" * 120, "nul.txt"]
    assert [part_drafts.file_stem(name) for name in names] == [
        "New part",
        "New part",
        "a b c",
        "Träger 5",
        "x" * 120,
        "New part",
    ]


def test_switched_off_with_cad_editing():
    settings = get_settings()
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={"cad_editing_enabled": False}
    )
    try:
        assert create().status_code == 404
    finally:
        app.dependency_overrides.pop(get_settings, None)
