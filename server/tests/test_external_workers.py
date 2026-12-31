import base64
import hashlib
import json
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api import admin
from modelryx.api.artifact_commits import _native_processing_type
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    ApplicationSetting,
    Artifact,
    ArtifactFile,
    BomLine,
    BomViewRevision,
    Item,
    ProcessingJob,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
    User,
)
from modelryx.services import processing
from modelryx.services.artifact_content import current_artifact_files
from modelryx.services.bom_cycles import ensure_no_bom_cycle, unresolved_native_occurrences
from modelryx.services.external_workers import (
    JOB_TYPE,
    AmbiguousWorkerError,
    matching_worker,
    validate_capabilities,
)
from modelryx.services.storage import work_root
from sqlalchemy import select
from test_size_families import package as sizes_package

client = TestClient(app)
# Registration and dispatch scenarios supply their own native worker registrations.
MANAGES_NATIVE_WORKERS = True
CAPABILITIES = {
    "workerName": "Example CAD",
    "workerVersion": "2.1.0",
    "contractVersion": "1.0",
    "cadSystem": "example_cad",
    "documentKinds": ["part"],
    "sourceExtensions": [".GENERIC", ".FCStd"],
    "outputRoles": ["native-snapshot", "part-metadata", "model-preview"],
}


class CapabilityClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, *, headers):
        assert headers["X-Modelryx-Worker-Key"]
        return httpx.Response(200, json=CAPABILITIES, request=httpx.Request("GET", url))


def test_external_worker_availability_tracks_registration_and_readiness(monkeypatch):
    status = {"offline": False, "changed": False, "calls": 0}

    class Probe(CapabilityClient):
        async def get(self, url, *, headers=None):
            status["calls"] += 1
            if status["offline"]:
                raise httpx.ConnectError("unavailable")
            if url.endswith("/ready"):
                return httpx.Response(
                    200, json={"status": "ready"}, request=httpx.Request("GET", url)
                )
            assert headers["X-Modelryx-Worker-Key"]
            # The CAD runtime version is display information, never part of the registration.
            capabilities = {
                **CAPABILITIES,
                "maxConcurrentJobs": 3,
                "cadVersion": status.get("cadVersion", "Example CAD 2027"),
                "geometryConversion": {"status": "AVAILABLE", "detail": None},
            }
            if status["changed"]:
                capabilities["outputRoles"] = [*CAPABILITIES["outputRoles"], "glb"]
            return httpx.Response(200, json=capabilities, request=httpx.Request("GET", url))

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_kwargs: Probe())
    worker_id = "status_" + uuid.uuid4().hex
    assert client.get("/api/v1/admin/external-workers/status").status_code == 401
    registered = client.put(
        f"/api/v1/admin/external-workers/{worker_id}",
        headers=AUTH,
        json={"url": "https://worker.example", "enabled": True},
    )
    assert registered.status_code == 200, registered.text
    assert registered.json()["cadSystemId"] == "examplecad"
    assert registered.json()["cadSystemLabel"] == "example_cad"

    def current():
        response = client.get("/api/v1/admin/external-workers/status", headers=AUTH)
        assert response.status_code == 200, response.text
        return next(row for row in response.json() if row["id"] == worker_id)

    try:
        assert current()["availability"] == "ONLINE"
        assert current()["maxConcurrentJobs"] == 3
        assert current()["probeMs"] >= 0
        assert current()["cadVersion"] == "Example CAD 2027"
        assert current()["geometryConversion"] == {"status": "AVAILABLE", "detail": None}
        # Updating the CAD software must not ask the administrator to re-register the worker.
        status["cadVersion"] = "Example CAD 2028"
        upgraded = current()
        assert upgraded["availability"] == "ONLINE"
        assert upgraded["cadVersion"] == "Example CAD 2028"
        status["changed"] = True
        assert current()["availability"] == "CHANGED"
        status["offline"] = True
        offline = current()
        assert offline["availability"] == "OFFLINE"
        assert offline["cadSystemLabel"] == "example_cad"
        disabled = client.put(
            f"/api/v1/admin/external-workers/{worker_id}",
            headers=AUTH,
            json={"url": "https://worker.example", "enabled": False},
        )
        assert disabled.status_code == 200, disabled.text
        previous = status["calls"]
        assert current()["availability"] == "DISABLED"
        assert status["calls"] == previous
    finally:
        client.delete(f"/api/v1/admin/external-workers/{worker_id}", headers=AUTH)


def test_rejects_indirect_subassembly_cycle():
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        revisions = []
        for index in range(3):
            item = Item(
                part_number=f"CYCLE-{index}-{uuid.uuid4().hex}",
                name="Assembly",
                part_type="ASSEMBLY",
                created_by=user.id,
            )
            db.add(item)
            db.flush()
            revision = Revision(
                part_id=item.id,
                revision_code="A",
                cad_system="example_cad",
                native_format="GENERIC",
                metadata_json={},
                created_by=user.id,
            )
            db.add(revision)
            db.flush()
            snapshot = RevisionContentSnapshot(
                revision_id=revision.id, sequence=1, commit_id=uuid.uuid4(), created_by=user.id
            )
            db.add(snapshot)
            db.flush()
            view = BomViewRevision(
                revision_id=revision.id, snapshot_id=snapshot.id, sequence=1, created_by=user.id
            )
            db.add(view)
            db.flush()
            revisions.append((revision, view))
        for index in range(2):
            db.add(
                BomLine(
                    bom_view_revision_id=revisions[index][1].id,
                    parent_revision_id=revisions[index][0].id,
                    child_revision_id=revisions[index + 1][0].id,
                    occurrence_key=f"child-{index}",
                )
            )
        db.flush()
        ensure_no_bom_cycle(db, revisions[0][0].id, {revisions[1][0].id})
        occurrences = [
            {"id": "child-0", "parent_id": None},
            {"id": "child-1", "parent_id": "child-0"},
        ]
        assert not unresolved_native_occurrences(db, revisions[0][0].id, occurrences)
        occurrences.append({"id": "missing", "parent_id": "child-0"})
        assert unresolved_native_occurrences(db, revisions[0][0].id, occurrences)
        with pytest.raises(HTTPException, match="cycle"):
            ensure_no_bom_cycle(db, revisions[2][0].id, {revisions[0][0].id})
        db.rollback()


def test_admin_registers_and_removes_external_worker(monkeypatch):
    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_kwargs: CapabilityClient())
    worker_id = "example_" + uuid.uuid4().hex
    assert client.get("/api/v1/admin/external-workers").status_code == 401
    response = client.put(
        f"/api/v1/admin/external-workers/{worker_id}",
        headers=AUTH,
        json={"url": "https://worker.example", "enabled": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["capabilities"]["sourceExtensions"] == [".fcstd", ".generic"]
    try:
        assert any(
            w["id"] == worker_id
            for w in client.get("/api/v1/admin/external-workers", headers=AUTH).json()
        )
        with SessionLocal() as db:
            assert matching_worker(db, "file.GENERIC", "Unknown")["id"] == worker_id
            assert _native_processing_type("file.generic", "Unknown", db) == JOB_TYPE
        formats = client.get("/api/v1/workers/external-formats", headers=AUTH).json()
        registered_format = next(w for w in formats if w["id"] == worker_id)
        assert registered_format["workerName"] == "Example CAD"
        assert registered_format["workerVersion"] == "2.1.0"
        assert any(w["id"] == worker_id and "url" not in w for w in formats)
        assert ".fcstd" in registered_format["sourceExtensions"]

        async def offline(*_args, **_kwargs):
            raise AssertionError("Disabling must work when the worker is offline")

        monkeypatch.setattr(CapabilityClient, "get", offline)
        disabled = client.put(
            f"/api/v1/admin/external-workers/{worker_id}",
            headers=AUTH,
            json={"url": "https://worker.example", "enabled": False},
        )
        assert disabled.status_code == 200
        assert not any(
            w["id"] == worker_id
            for w in client.get("/api/v1/workers/external-formats", headers=AUTH).json()
        )
    finally:
        assert (
            client.delete(f"/api/v1/admin/external-workers/{worker_id}", headers=AUTH).status_code
            == 204
        )


def test_external_dependency_analysis_is_authenticated_and_capability_checked(monkeypatch):
    capabilities = {**CAPABILITIES, "documentKinds": ["assembly"], "dependencyAnalysis": True}
    calls = []

    class Analyzer(CapabilityClient):
        async def get(self, url, *, headers):
            calls.append(("capabilities", headers["X-Modelryx-Worker-Key"]))
            return httpx.Response(200, json=capabilities, request=httpx.Request("GET", url))

        async def post(self, url, *, headers, content):
            calls.append(("analyze", headers["X-Modelryx-Worker-Key"]))
            assert b"".join([chunk async for chunk in content]) == b"archive"
            assert headers["Content-Length"] == "7"
            assert base64.b64decode(headers["X-Modelryx-Root-Path-B64"]) == b"root.generic"
            return httpx.Response(
                200, json={"document_type": "ASSEMBLY"}, request=httpx.Request("POST", url)
            )

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_kwargs: Analyzer())
    worker_id = "analyzer_" + uuid.uuid4().hex
    response = client.put(
        f"/api/v1/admin/external-workers/{worker_id}",
        headers=AUTH,
        json={"url": "https://worker.example", "enabled": True},
    )
    assert response.status_code == 200, response.text
    try:
        response = client.post(
            f"/api/v1/cad/analyze?worker_id={worker_id}",
            headers={
                **AUTH,
                "X-Modelryx-Root-Path-B64": base64.b64encode(b"root.generic").decode(),
            },
            content=b"archive",
        )
        assert response.status_code == 200, response.text
        assert [call[0] for call in calls] == ["capabilities", "capabilities", "analyze"]
        assert all(call[1] for call in calls)
        capabilities["outputRoles"] = [*CAPABILITIES["outputRoles"], "glb"]
        changed = client.post(
            f"/api/v1/cad/analyze?worker_id={worker_id}",
            headers={
                **AUTH,
                "X-Modelryx-Root-Path-B64": base64.b64encode(b"root.generic").decode(),
            },
            content=b"archive",
        )
        assert changed.status_code == 409, changed.text
        assert [call[0] for call in calls].count("analyze") == 1
        # The scratch copies of the packages are gone.
        assert not list((work_root(get_settings()) / "analysis").iterdir())
    finally:
        client.delete(f"/api/v1/admin/external-workers/{worker_id}", headers=AUTH)


def test_pooled_preflight_and_dependency_analysis_respect_explicit_ids(monkeypatch):
    capabilities = {**CAPABILITIES, "documentKinds": ["assembly"], "dependencyAnalysis": True}
    offline = set()
    uploads = []

    class Analyzer(CapabilityClient):
        async def get(self, url, *, headers=None):
            request = httpx.Request("GET", url)
            if request.url.host in offline:
                raise httpx.ConnectError("Offline", request=request)
            if url.endswith("/ready"):
                return httpx.Response(200, request=request)
            assert headers["X-Modelryx-Worker-Key"]
            return httpx.Response(200, json=capabilities, request=request)

        async def post(self, url, *, headers, content):
            assert headers["X-Modelryx-Worker-Key"]
            assert b"".join([chunk async for chunk in content]) == b"archive"
            uploads.append(httpx.URL(url).host)
            return httpx.Response(200, json={"document_type": "ASSEMBLY"})

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_: Analyzer())
    first, second = ("pool_" + name + uuid.uuid4().hex for name in ("a", "b"))
    headers = {**AUTH, "X-Modelryx-Root-Path-B64": base64.b64encode(b"root.generic").decode()}
    preflight = "/api/v1/workers/preflight?worker_type=example_cad"
    analyze = "/api/v1/cad/analyze?cad_system=example_cad"
    try:
        for worker_id, host in [(first, "a.example"), (second, "b.example")]:
            result = client.put(
                f"/api/v1/admin/external-workers/{worker_id}",
                headers=AUTH,
                json={"url": f"https://{host}", "enabled": True},
            )
            assert result.status_code == 200, result.text
        offline.add("a.example")
        assert client.get(preflight, headers=AUTH).json()["available"]
        assert not client.get(f"{preflight}&worker_id={first}", headers=AUTH).json()["available"]
        assert client.post(analyze, headers=headers, content=b"archive").status_code == 200
        pinned = client.post(
            f"/api/v1/cad/analyze?worker_id={first}", headers=headers, content=b"archive"
        )
        assert pinned.status_code == 503
        assert uploads == ["b.example"]
        offline.clear()
        for _ in range(2):
            assert client.post(analyze, headers=headers, content=b"archive").status_code == 200
        assert sorted(uploads[1:]) == ["a.example", "b.example"]
    finally:
        for worker_id in (first, second):
            client.delete(f"/api/v1/admin/external-workers/{worker_id}", headers=AUTH)


def test_ambiguous_workers_never_select_an_arbitrary_endpoint():
    suffix = uuid.uuid4().hex
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        keys = [f"external_worker.{suffix}_{number}" for number in range(2)]
        for key in keys:
            db.add(
                ApplicationSetting(
                    key=key,
                    value=json.dumps(
                        {
                            "url": "https://worker.example",
                            "enabled": True,
                            "capabilities": validate_capabilities(CAPABILITIES),
                        }
                    ),
                    updated_by=user.id,
                )
            )
        db.commit()
        try:
            with pytest.raises(AmbiguousWorkerError):
                matching_worker(db, "part.generic", "Unknown")
        finally:
            for key in keys:
                db.delete(db.get(ApplicationSetting, key))
            db.commit()


def test_staged_external_file_queues_generic_job(monkeypatch):
    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_kwargs: CapabilityClient())
    worker_id = "staging_" + uuid.uuid4().hex
    response = client.put(
        f"/api/v1/admin/external-workers/{worker_id}",
        headers=AUTH,
        json={"url": "https://worker.example", "enabled": True},
    )
    assert response.status_code == 200, response.text
    try:
        item_number = "EXT-" + uuid.uuid4().hex
        committed = commit_item(
            client,
            item_number=item_number,
            name="External source",
            files=[("part.generic", b"external source")],
            cad_system="EXAMPLE_CAD",
            native_format="GENERIC",
        )
        with SessionLocal() as db:
            assert db.scalar(
                select(ProcessingJob)
                .join(Revision, ProcessingJob.revision_id == Revision.id)
                .join(Item, Revision.part_id == Item.id)
                .where(ProcessingJob.type == JOB_TYPE, Item.part_number == item_number)
            )
            revision = db.get(Revision, uuid.UUID(committed["revision_id"]))
            revision.state = "READY"
            db.commit()
        copied = client.post(
            f"/api/v1/items/{committed['item_id']}/revisions/copy",
            headers=AUTH,
            json={"source_revision_id": committed["revision_id"], "revision_code": "B"},
        )
        assert copied.status_code == 201, copied.text
        assert copied.json()["state"] == "PROCESSING"
        with SessionLocal() as db:
            assert db.scalar(
                select(ProcessingJob).where(
                    ProcessingJob.revision_id == uuid.UUID(copied.json()["id"]),
                    ProcessingJob.type == JOB_TYPE,
                )
            )
    finally:
        client.delete(f"/api/v1/admin/external-workers/{worker_id}", headers=AUTH)


def test_external_assembly_package_staging(monkeypatch):
    capabilities = {**CAPABILITIES, "documentKinds": ["assembly"]}

    async def get_capabilities(self, url, *, headers):
        return httpx.Response(200, json=capabilities, request=httpx.Request("GET", url))

    monkeypatch.setattr(CapabilityClient, "get", get_capabilities)
    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_kwargs: CapabilityClient())
    worker_id = "assembly_" + uuid.uuid4().hex
    response = client.put(
        f"/api/v1/admin/external-workers/{worker_id}",
        headers=AUTH,
        json={"url": "https://worker.example", "enabled": True},
    )
    assert response.status_code == 200, response.text
    try:
        files = [("assembly/root.generic", b"assembly"), ("assembly/support/data.dat", b"data")]
        response = client.post(
            "/api/v1/staging",
            headers=AUTH,
            json={
                "client_staging_id": str(uuid.uuid4()),
                "files": [
                    {
                        "logical_path": path,
                        "filename": path.rsplit("/", 1)[-1],
                        "mime_type": "application/octet-stream",
                        "byte_size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                    for path, data in files
                ],
            },
        )
        assert response.status_code == 201, response.text
        stage = response.json()
        staged = {entry["logical_path"]: entry for entry in stage["files"]}
        proposal = {
            "expected_snapshot_version": stage["snapshot_version"],
            "operation": "CREATE_ITEM",
            "item": {
                "item_number": "EXT-" + uuid.uuid4().hex,
                "name": "Assembly",
                "item_type": "ASSEMBLY",
            },
            "revision": {
                "revision_code": "A",
                "cad_system": "example_cad",
                "native_format": "GENERIC",
            },
            "artifacts": [
                {
                    "client_artifact_id": str(uuid.uuid4()),
                    "artifact_type": "CAD_ASSEMBLY",
                    "name": "Assembly",
                    "classification": "AUTHORITATIVE",
                    "relation_type": "SPECIFICATION",
                    "is_primary": True,
                    "files": [
                        {
                            "staged_file_id": staged[path]["id"],
                            "reference_name": path,
                            "role": "PRIMARY" if index == 0 else "SECONDARY",
                        }
                        for index, (path, _) in enumerate(files)
                    ],
                }
            ],
            "identity_decisions": [
                {"staged_file_id": staged[files[0][0]]["id"], "decision": "CREATE_NEW"}
            ],
            "bom": [],
        }
        response = client.put(
            f"/api/v1/staging/{stage['id']}/proposal", headers=AUTH, json=proposal
        )
        assert response.status_code == 200, response.text
        for path, data in files:
            response = client.put(
                staged[path]["upload_url"],
                headers={**AUTH, "Content-Type": "application/octet-stream"},
                content=data,
            )
            assert response.status_code == 200, response.text
        response = client.post(f"/api/v1/staging/{stage['id']}/validate", headers=AUTH)
        assert response.status_code == 200, response.text
        response = client.post(
            f"/api/v1/staging/{stage['id']}/ready",
            headers=AUTH,
            json={"expected_snapshot_version": stage["snapshot_version"] + 1},
        )
        assert response.status_code == 200, response.text
        response = client.post(
            f"/api/v1/uploads/{stage['id']}/commit",
            headers=AUTH,
            json={
                "snapshot_version": response.json()["snapshot_version"],
                "commit_id": str(uuid.uuid4()),
            },
        )
        assert response.status_code == 200, response.text
        assembly = response.json()
        with SessionLocal() as db:
            assert db.scalar(
                select(ProcessingJob)
                .join(Revision, ProcessingJob.revision_id == Revision.id)
                .join(Item, Revision.part_id == Item.id)
                .where(
                    ProcessingJob.type == JOB_TYPE,
                    Item.part_number == proposal["item"]["item_number"],
                )
            )
        part = commit_item(
            client,
            item_number="PART-" + uuid.uuid4().hex,
            name="Managed part",
            files=[("part.fcstd", b"managed part")],
        )
        with SessionLocal() as db:
            db.get(Revision, uuid.UUID(assembly["revision_id"])).state = "READY_WITH_WARNINGS"
            db.get(Revision, uuid.UUID(part["revision_id"])).state = "READY"
            db.commit()
        edit = client.post(
            f"/api/v1/staging/items/{assembly['item_id']}/revisions/{assembly['revision_id']}/edit",
            headers=AUTH,
            json={"client_staging_id": str(uuid.uuid4())},
        )
        assert edit.status_code == 201, edit.text
        edit_stage = edit.json()
        edit_proposal = {
            **edit_stage["proposal"],
            "expected_snapshot_version": edit_stage["snapshot_version"],
        }
        edit_proposal["bom"] = [
            {
                "parent_revision_id": assembly["revision_id"],
                "child_revision_id": part["revision_id"],
                "instance_name": "occurrence:1",
                "quantity": 1,
                "properties": {"native_placement": "unavailable"},
            }
        ]
        updated = client.put(
            f"/api/v1/staging/{edit_stage['id']}/proposal", headers=AUTH, json=edit_proposal
        )
        assert updated.status_code == 200, updated.text
        validated = client.post(f"/api/v1/staging/{edit_stage['id']}/validate", headers=AUTH)
        assert validated.status_code == 200, validated.text
        ready = client.post(
            f"/api/v1/staging/{edit_stage['id']}/ready",
            headers=AUTH,
            json={"expected_snapshot_version": updated.json()["snapshot_version"]},
        )
        assert ready.status_code == 200, ready.text
        committed = client.post(
            f"/api/v1/uploads/{edit_stage['id']}/commit",
            headers=AUTH,
            json={
                "snapshot_version": ready.json()["snapshot_version"],
                "commit_id": str(uuid.uuid4()),
            },
        )
        assert committed.status_code == 200, committed.text
        with SessionLocal() as db:
            assert db.scalar(
                select(ProcessingJob).where(
                    ProcessingJob.snapshot_id == uuid.UUID(committed.json()["content_snapshot_id"]),
                    ProcessingJob.type == JOB_TYPE,
                )
            )
            db.get(Revision, uuid.UUID(assembly["revision_id"])).state = "READY_WITH_WARNINGS"
            db.commit()
        edit = client.post(
            f"/api/v1/staging/items/{assembly['item_id']}/revisions/{assembly['revision_id']}/edit",
            headers=AUTH,
            json={"client_staging_id": str(uuid.uuid4())},
        )
        assert edit.status_code == 201, edit.text
        edit_stage = edit.json()
        package = [
            ("model/root.generic", b"updated assembly"),
            ("model/part.generic", b"new component"),
        ]
        manifest = [
            {
                "logical_path": path,
                "filename": path.rsplit("/", 1)[-1],
                "byte_size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for path, data in package
        ]
        report = {
            "document_type": "ASSEMBLY",
            "root_logical_path": package[0][0],
            "files": [
                {
                    "logical_path": path,
                    "is_root": index == 0,
                    "document_type": "ASSEMBLY" if index == 0 else "PART",
                }
                for index, (path, _) in enumerate(package)
            ],
            "missing_references": [],
            "references": [
                {
                    "parent_logical_path": package[0][0],
                    "child_logical_path": package[1][0],
                    "instance_name": name,
                }
                for name in ("new-one", "new-two")
            ],
        }
        analyzed = client.put(
            f"/api/v1/staging/{edit_stage['id']}/assembly-analysis",
            headers=AUTH,
            json={
                "expected_snapshot_version": edit_stage["snapshot_version"],
                "report": report,
                "files": manifest,
            },
        )
        assert analyzed.status_code == 200, analyzed.text
        current = analyzed.json()
        identity = {
            "item_number": "NEW-" + uuid.uuid4().hex,
            "name": "New component",
            "item_type": "PART",
        }
        for occurrence in ("new-one", "new-two"):
            decided = client.put(
                f"/api/v1/staging/{edit_stage['id']}/assembly-identity",
                headers=AUTH,
                json={
                    "expected_snapshot_version": current["snapshot_version"],
                    "parent_logical_path": package[0][0],
                    "occurrence_key": occurrence,
                    "decision": "CREATE_NEW",
                    "item": identity,
                    "revision": {
                        "revision_code": "A",
                        "cad_system": "example_cad",
                        "native_format": "GENERIC",
                    },
                },
            )
            assert decided.status_code == 200, decided.text
            current = decided.json()
        for expected, (_, data) in zip(manifest, package, strict=True):
            added = client.post(
                f"/api/v1/staging/{edit_stage['id']}/files",
                headers=AUTH,
                json={
                    **expected,
                    "mime_type": "application/octet-stream",
                    "expected_snapshot_version": current["snapshot_version"],
                },
            )
            assert added.status_code == 201, added.text
            current = added.json()
            entry = next(
                row for row in current["files"] if row["logical_path"] == expected["logical_path"]
            )
            uploaded = client.put(
                entry["upload_url"],
                headers={**AUTH, "Content-Type": "application/octet-stream"},
                content=data,
            )
            assert uploaded.status_code == 200, uploaded.text
            current = uploaded.json()
        staged = client.post(
            f"/api/v1/staging/{edit_stage['id']}/assembly-reconciliation/stage",
            headers=AUTH,
            json={"expected_snapshot_version": current["snapshot_version"]},
        )
        assert staged.status_code == 200, staged.text
        assert len(staged.json()["proposal"]["identity_decisions"]) == 1
        assert len(staged.json()["proposal"]["bom"]) == 2
        validated = client.post(f"/api/v1/staging/{edit_stage['id']}/validate", headers=AUTH)
        assert validated.status_code == 200, validated.text
        ready = client.post(
            f"/api/v1/staging/{edit_stage['id']}/ready",
            headers=AUTH,
            json={"expected_snapshot_version": staged.json()["snapshot_version"]},
        )
        assert ready.status_code == 200, ready.text
        result = client.post(
            f"/api/v1/uploads/{edit_stage['id']}/commit",
            headers=AUTH,
            json={
                "snapshot_version": ready.json()["snapshot_version"],
                "commit_id": str(uuid.uuid4()),
            },
        )
        assert result.status_code == 200, result.text
        assert len(result.json()["created_item_ids"]) == 1
        with SessionLocal() as db:
            lines = list(
                db.scalars(
                    select(BomLine).where(
                        BomLine.bom_view_revision_id
                        == uuid.UUID(result.json()["bom_view_revision_id"])
                    )
                )
            )
            assert len(lines) == 2 and lines[0].child_revision_id == lines[1].child_revision_id
    finally:
        client.delete(f"/api/v1/admin/external-workers/{worker_id}", headers=AUTH)


@pytest.mark.parametrize("tamper,package", [(False, False), (True, False), (False, True)])
@pytest.mark.parametrize("system", ["example_cad", "freecad", "inventor"])
def test_external_worker_dispatch_validates_and_publishes(
    monkeypatch, tmp_path, tamper, package, system
):
    native = b"independent-worker-source"
    capabilities = {
        **CAPABILITIES, "cadSystem": system,
        "documentKinds": ["assembly"] if package else ["part"],
    }
    selected_model_state = "Machined" if system == "inventor" else None
    filename = {"freecad": "source.FCStd", "inventor": "source.ipt"}.get(system, "source.generic")
    if selected_model_state is not None:
        capabilities.update(sourceExtensions=[".ipt"], modelStateSelection=True)
    metadata = (
        Path(__file__).parent / "fixtures/external-worker/assembly.part-metadata.json"
    ).read_bytes()
    if selected_model_state is not None:
        model_metadata = json.loads(metadata)
        model_metadata.setdefault("native", {})["active_model_state"] = selected_model_state
        metadata = json.dumps(model_metadata).encode()
    preview = json.dumps(
        {
            "schemaVersion": 1,
            "rootOccurrenceId": "root",
            "items": [
                {"occurrenceId": "root", "partId": "root", "name": "Root", "nodeType": "assembly"}
            ],
        }
    ).encode()
    payloads = {"native-snapshot": b"{}", "part-metadata": metadata, "model-preview": preview}
    if system == "inventor":
        # A model with dimensions and tolerances.
        capabilities["outputRoles"] = [*CAPABILITIES["outputRoles"], "glb", "pmi", "size-family"]
        kind = capabilities["documentKinds"][0]
        capabilities["processingProfile"] = {"preferredOutputs": {kind: ["glb", "size-family"]}}
        payloads["size-family"] = sizes_package("Default", "Machined", active="Machined")
        annotated = json.loads(metadata)
        annotated["pmi"] = [{"stable_id": "pmi-1", "type": "DIMENSION", "value": 20, "unit": "mm"}]
        glb = b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little")
        payloads.update({"part-metadata": json.dumps(annotated).encode(), "glb": glb, "pmi": glb})
    beside = {
        "mesh-stl": ("model/stl", b"binary mesh"),
        "mesh-3mf": ("model/3mf", b"PK mesh"),
        "size-family": ("application/zip", sizes_package("M6", "M8", active="M8")),
    }
    if system == "freecad" and not package:
        # A part with a table of sizes.
        capabilities["outputRoles"] = [*CAPABILITIES["outputRoles"], *beside]
        capabilities["processingProfile"] = {"preferredOutputs": {"part": list(beside)}}
        payloads.update({role: content for role, (_, content) in beside.items()})
    media = {"glb": "model/gltf-binary", "pmi": "model/gltf-binary"}
    media.update({role: media_type for role, (media_type, _) in beside.items()})
    observed = {"downloads": 0}

    class Worker:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get(self, url, **_kwargs):
            body = capabilities if url.endswith("/capabilities") else {"status": "ready"}
            return httpx.Response(200, json=body, request=httpx.Request("GET", url))

        def post(self, url, *, headers, files):
            request = json.load(files["request"][1])
            observed["request"] = request
            if package:
                assert request["documentKind"] == "assembly"
                assert files["source"][2] == "application/zip"
                with zipfile.ZipFile(files["source"][1]) as archive:
                    assert archive.read(request["source"]["rootPath"]) == native
                    assert archive.read("references/material.dat") == b"support data"
            else:
                assert files["source"][1].read() == native
            outputs = []
            for role, data in payloads.items():
                outputs.append(
                    {
                        "role": role,
                        "mediaType": media.get(role, "application/json"),
                        "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "downloadUrl": f"/api/v1/jobs/{request['jobId']}/outputs/{role}",
                        "provenance": {
                            "generator": "example-worker",
                            "source_role": "native-snapshot",
                        },
                    }
                )
            if tamper:
                outputs[0]["downloadUrl"] = "https://attacker.example/secret"
            result = {
                **{
                    key: request[key]
                    for key in ("contractVersion", "jobId", "attempt", "cadSystem", "configuration")
                },
                "sourceSha256": request["source"]["sha256"],
                "adapterVersion": "1.0",
                "status": "complete",
                "warnings": [],
                "outputs": outputs,
            }
            return httpx.Response(
                200,
                json={"state": "ReadyToPublish", "result": result},
                request=httpx.Request("POST", url),
            )

        @contextmanager
        def stream(self, _method, url, *, headers):
            observed["downloads"] += 1
            yield httpx.Response(
                200, content=payloads[url.rsplit("/", 1)[1]], request=httpx.Request("GET", url)
            )

    monkeypatch.setattr(processing.httpx, "Client", lambda **_kwargs: Worker())
    monkeypatch.setattr(processing, "index_ai_best_effort", lambda *_args: None)
    monkeypatch.setattr(processing, "duplicate_check_best_effort", lambda *_args: None)
    worker_id = "test_" + uuid.uuid4().hex
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        db.add(
            ApplicationSetting(
                key=f"external_worker.{worker_id}",
                value=json.dumps(
                    {
                        "url": "https://worker.example",
                        "enabled": True,
                        "capabilities": validate_capabilities(capabilities),
                    }
                ),
                updated_by=user.id,
            )
        )
        item = Item(
            part_number="EXT-" + uuid.uuid4().hex,
            name="External",
            created_by=user.id,
            part_type="ASSEMBLY" if package else "PART",
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system=system,
            native_format=Path(filename).suffix[1:],
            metadata_json={},
            state="PROCESSING",
            created_by=user.id,
        )
        db.add(revision)
        db.flush()
        artifact = Artifact(
            artifact_type="CAD_MODEL",
            name="Source",
            classification="AUTHORITATIVE",
            created_by=user.id,
        )
        db.add(artifact)
        db.flush()
        storage_key = f"{worker_id}.generic"
        source = tmp_path / storage_key
        source.write_bytes(native)
        db.add(
            ArtifactFile(
                artifact_id=artifact.id,
                revision_id=revision.id,
                reference_name="MODEL",
                role="PRIMARY",
                kind="NATIVE",
                storage_key=storage_key,
                original_filename=filename,
                mime_type="application/octet-stream",
                byte_size=len(native),
                sha256=hashlib.sha256(native).hexdigest(),
                state="VERIFIED",
            )
        )
        if package:
            support = b"support data"
            support_key = f"{worker_id}.dat"
            (tmp_path / support_key).write_bytes(support)
            db.add(
                ArtifactFile(
                    artifact_id=artifact.id,
                    revision_id=revision.id,
                    reference_name="references/material.dat",
                    role="SECONDARY",
                    kind="NATIVE",
                    storage_key=support_key,
                    original_filename="material.dat",
                    mime_type="application/octet-stream",
                    byte_size=len(support),
                    sha256=hashlib.sha256(support).hexdigest(),
                    state="VERIFIED",
                )
            )
        relation = RevisionArtifactRelation(
            revision_id=revision.id,
            artifact_id=artifact.id,
            relation_type="SPECIFICATION",
            is_primary=True,
            created_by=user.id,
        )
        db.add(relation)
        snapshot = RevisionContentSnapshot(
            revision_id=revision.id, sequence=1, commit_id=uuid.uuid4(), created_by=user.id
        )
        db.add(snapshot)
        db.flush()
        db.add(RevisionContentSnapshotArtifact(snapshot_id=snapshot.id, relation_id=relation.id))
        job = ProcessingJob(
            revision_id=revision.id,
            snapshot_id=snapshot.id,
            type=JOB_TYPE,
            state="RUNNING",
            attempt_count=1,
            idempotency_key=str(uuid.uuid4()),
            diagnostics_json=(
                {"requested_model_state": selected_model_state} if selected_model_state else None
            ),
        )
        db.add(job)
        db.commit()
        try:
            settings = get_settings().model_copy(
                update={
                    "storage_backend": "local",
                    "storage_root": tmp_path,
                    "internal_worker_key": "test-key",
                }
            )
            if tamper:
                with pytest.raises(ValueError, match="Invalid manifest"):
                    processing.process_job(db, job, settings)
                assert observed["downloads"] == 0
            else:
                processing.process_job(db, job, settings)
                assert job.state == "SUCCEEDED"
                assert observed["request"]["cadSystem"] == system
                assert observed["request"]["configuration"] == (
                    {"name": selected_model_state} if selected_model_state is not None else None
                )
                if selected_model_state is not None:
                    assert job.diagnostics_json["active_model_state"] == selected_model_state
                assert observed["downloads"] == len(payloads)
                if system == "freecad" and not package:
                    assert observed["request"]["preferredOutputs"] == list(beside)
                    names = {
                        file.original_filename for file in current_artifact_files(db, revision.id)
                    }
                    assert {"model.stl", "model.3mf", "sizes.zip"} <= names
                    family = revision.derived_metadata_json["sizeFamily"]
                    assert (family["active"], len(family["sizes"])) == ("M8", 2)
                    assert "sizeFamily" not in revision.search_text
                if system == "inventor":
                    assert observed["request"]["preferredOutputs"] == ["glb", "size-family", "pmi"]
                    # A preview of another size does not say which one the file was saved with.
                    assert revision.derived_metadata_json["sizeFamily"]["active"] is None
                    with TestClient(app) as client:
                        monkeypatch.setitem(
                            app.dependency_overrides, get_settings, lambda: settings
                        )
                        path = f"/api/v1/revisions/{revision.id}/preview/pmi"
                        shown = client.get(path, headers=AUTH)
                        assert shown.status_code == 200, shown.text
                        assert shown.json()["annotations"][0]["value"] == 20
                        assert client.get(f"{path}/model", headers=AUTH).content == glb
                if package:
                    assert revision.state == "READY_WITH_WARNINGS"
                    assert any(
                        "without managed BOM" in warning
                        for warning in job.diagnostics_json["warnings"]
                    )
        finally:
            db.rollback()
            record = db.get(ApplicationSetting, f"external_worker.{worker_id}")
            if record:
                db.delete(record)
                db.commit()


def test_inventor_model_state_generation_preserves_selection_on_retry(monkeypatch):
    capabilities = {
        **CAPABILITIES, "cadSystem": "inventor", "sourceExtensions": [".ipt"],
        "modelStateSelection": True,
    }

    class InventorWorker(CapabilityClient):
        async def get(self, url, *, headers):
            return httpx.Response(200, json=capabilities, request=httpx.Request("GET", url))

    monkeypatch.setattr(admin.httpx, "AsyncClient", lambda **_kwargs: InventorWorker())
    worker_id = f"inventor_{uuid.uuid4().hex}"
    worker_route = f"/api/v1/admin/external-workers/{worker_id}"
    registered = client.put(
        worker_route, headers=AUTH, json={"url": "https://worker.example", "enabled": True}
    )
    assert registered.status_code == 200, registered.text
    try:
        committed = commit_item(
            client, item_number=f"STATE-{uuid.uuid4().hex}", name="Inventor model state",
            files=[("part.ipt", b"native")], cad_system="inventor", native_format="IPT",
        )
        revision_id = committed["revision_id"]
        with SessionLocal() as db:
            original = db.scalar(
                select(ProcessingJob).where(ProcessingJob.revision_id == uuid.UUID(revision_id))
            )
            original.state = "SUCCEEDED"
            db.commit()
        route = f"/api/v1/revisions/{revision_id}/preview/reprocess"
        queued = client.post(route, headers=AUTH, json={"model_state": "Machined"})
        assert queued.status_code == 202, queued.text
        job_id = uuid.UUID(queued.json()["id"])
        assert queued.json()["diagnostics_json"]["requested_model_state"] == "Machined"
        conflict = client.post(route, headers=AUTH, json={"model_state": "As cast"})
        assert conflict.status_code == 409, conflict.text
        with SessionLocal() as db:
            job = db.get(ProcessingJob, job_id)
            job.state, job.attempt_count = "RUNNING", 1
            db.commit()
            processing.fail_job(
                db,
                job,
                processing.ExternalWorkerJobFailed(
                    "Inventor model state was not found", "INVALID_INPUT", False
                ),
            )
            assert job.state == "FAILED"
            # IV-13: the worker's own code is kept beside ours.
            failure = job.diagnostics_json["errors"][-1]
            assert (failure["code"], failure["worker_code"]) == (
                "MODEL_STATE_UNAVAILABLE",
                "INVALID_INPUT",
            )
        retried = client.post(f"/api/v1/processing-jobs/{job_id}/retry", headers=AUTH)
        assert retried.status_code == 202, retried.text
        assert retried.json()["diagnostics_json"]["requested_model_state"] == "Machined"
    finally:
        client.delete(worker_route, headers=AUTH)
