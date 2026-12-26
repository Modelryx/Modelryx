"""A drawing attached to a component must never be processed in place of the component."""

import hashlib
import uuid

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import Item, ProcessingJob
from modelryx.services.artifact_content import current_artifact_files
from sqlalchemy import select

client = TestClient(app)


def test_component_with_a_drawing_listed_first_is_processed_as_a_part(example_worker) -> None:
    number = f"DRAWN-{uuid.uuid4().hex}"
    files = {
        "Top.assembly": uuid.uuid4().bytes,
        "Base.part": uuid.uuid4().bytes,
        "Top.drawing": uuid.uuid4().bytes,
    }
    created = client.post(
        "/api/v1/staging",
        headers=AUTH,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "files": [
                {
                    "logical_path": path,
                    "filename": path,
                    "mime_type": "application/octet-stream",
                    "byte_size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
                for path, content in files.items()
            ],
        },
    )
    assert created.status_code == 201, created.text
    staging = created.json()
    staged = {row["logical_path"]: row for row in staging["files"]}
    for path, content in files.items():
        uploaded = client.put(
            staged[path]["upload_url"],
            headers={**AUTH, "Content-Type": "application/octet-stream"},
            content=content,
        )
        assert uploaded.status_code == 200, uploaded.text
        staging = uploaded.json()

    def artifact(path: str, artifact_type: str, owner: str | None, primary: bool) -> dict:
        return {
            "client_artifact_id": str(uuid.uuid4()),
            "owner_staged_file_id": staged[owner]["id"] if owner else None,
            "artifact_type": artifact_type,
            "name": path,
            "classification": "AUTHORITATIVE",
            "relation_type": "DRAWING" if artifact_type == "DRAWING" else "SPECIFICATION",
            "is_primary": primary,
            "files": [
                {
                    "staged_file_id": staged[path]["id"],
                    "reference_name": path,
                    "role": "PRIMARY",
                }
            ],
        }

    revision = {"revision_code": "A", "cad_system": "Example CAD", "native_format": "PART"}
    proposed = client.put(
        f"/api/v1/staging/{staging['id']}/proposal",
        headers=AUTH,
        json={
            "expected_snapshot_version": staging["snapshot_version"],
            "operation": "CREATE_ITEM",
            "item": {"item_number": number, "name": "Top", "item_type": "ASSEMBLY"},
            "revision": revision,
            "artifacts": [
                artifact("Top.assembly", "CAD_ASSEMBLY", None, True),
                artifact("Top.drawing", "DRAWING", "Base.part", False),
                artifact("Base.part", "CAD_MODEL", "Base.part", True),
            ],
            "identity_decisions": [
                {"staged_file_id": staged["Top.assembly"]["id"], "decision": "CREATE_NEW"},
                {
                    "staged_file_id": staged["Base.part"]["id"],
                    "decision": "CREATE_NEW",
                    "item": {"item_number": f"{number}-C", "name": "Base", "item_type": "PART"},
                    "revision": revision,
                },
            ],
            "bom": [
                {
                    "parent_staged_file_id": staged["Top.assembly"]["id"],
                    "child_staged_file_id": staged["Base.part"]["id"],
                    "instance_name": "Base:1",
                }
            ],
        },
    )
    assert proposed.status_code == 200, proposed.text
    version = proposed.json()["snapshot_version"]
    validated = client.post(f"/api/v1/staging/{staging['id']}/validate", headers=AUTH)
    assert validated.status_code == 200, validated.text
    ready = client.post(
        f"/api/v1/staging/{staging['id']}/ready",
        headers=AUTH,
        json={"expected_snapshot_version": version},
    )
    assert ready.status_code == 200, ready.text
    committed = client.post(
        f"/api/v1/uploads/{staging['id']}/commit",
        headers=AUTH,
        json={"snapshot_version": version, "commit_id": str(uuid.uuid4())},
    )
    assert committed.status_code == 200, committed.text

    with SessionLocal() as db:
        component = db.scalar(select(Item).where(Item.part_number == f"{number}-C"))
        assert component is not None
        native = current_artifact_files(db, component.current_revision_id)
        assert [file.original_filename for file in native] == ["Base.part", "Top.drawing"]
        assert db.scalar(
            select(ProcessingJob.id).where(
                ProcessingJob.revision_id == component.current_revision_id
            )
        )
