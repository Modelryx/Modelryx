"""Every way to save content uses one function, so that no way forgets a rule."""

import re
import uuid
from pathlib import Path

import modelryx
import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH  # noqa: F401 - provisions the test user
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    BomLine,
    BomViewRevision,
    Item,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.release_evidence import bom_view_at_snapshot
from modelryx.services.revision_content import ReleasedRevisionError, create_content_version
from sqlalchemy import select
from test_cad_edit_solidedge import (  # noqa: F401 -- fixture
    drawing_with_models,
    run_edit,
    solidedge_editing,
    start_edit,
)
from test_saved_content_protection import save_edit, set_lifecycle

client = TestClient(app)


def relation_ids(db, revision_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(RevisionArtifactRelation.id).where(
                RevisionArtifactRelation.revision_id == revision_id
            )
        )
    )


def component() -> uuid.UUID:
    committed = commit_item(
        client,
        item_number=f"BOM-{uuid.uuid4().hex}",
        name="Component",
        files=[("part.FCStd", b"part " + uuid.uuid4().bytes)],
    )
    return uuid.UUID(committed["revision_id"])


@pytest.mark.parametrize("operation", ["NEW_VERSION", "NEW_REVISION"])
def test_saving_an_edit_keeps_the_bom(solidedge_editing, monkeypatch, operation):  # noqa: F811
    revision_id, _ = drawing_with_models()
    child_id = component()
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        db.get(Item, revision.part_id).part_type = "ASSEMBLY"
        view = BomViewRevision(
            revision_id=revision_id,
            snapshot_id=latest_content_snapshot_id(db, revision_id),
            created_by=revision.created_by,
        )
        db.add(view)
        db.flush()
        db.add(
            BomLine(
                bom_view_revision_id=view.id,
                parent_revision_id=revision_id,
                child_revision_id=child_id,
                occurrence_key="Pin:1",
                source_reference="Parts/Pin.par",
                quantity=3,
                properties_json={"note": "greased"},
            )
        )
        db.commit()

    session_id, execution_id = start_edit(revision_id)
    run_edit(monkeypatch, execution_id, b"edited")
    saved = save_edit(session_id, operation)
    assert saved.status_code == 200, saved.text
    saved_id = uuid.UUID(saved.json()["revision_id"])
    assert (saved_id == revision_id) == (operation == "NEW_VERSION")
    with SessionLocal() as db:
        snapshot = db.get(RevisionContentSnapshot, latest_content_snapshot_id(db, saved_id))
        view = bom_view_at_snapshot(db, snapshot)
        assert view is not None
        [line] = db.scalars(select(BomLine).where(BomLine.bom_view_revision_id == view.id))
        assert line.parent_revision_id == saved_id
        assert line.child_revision_id == child_id
        assert (line.occurrence_key, line.quantity) == ("Pin:1", 3)
        assert line.source_reference == "Parts/Pin.par"
        assert line.properties_json == {"note": "greased"}


def test_released_revision_gets_no_content_version():
    revision_id = component()
    set_lifecycle(revision_id, "RELEASED")
    with SessionLocal() as db:
        before = latest_content_snapshot_id(db, revision_id)
        actor_id = db.get(Revision, revision_id).created_by
        with pytest.raises(ReleasedRevisionError):
            create_content_version(
                db, revision_id, relation_ids(db, revision_id), actor_id=actor_id
            )
        db.rollback()
        assert latest_content_snapshot_id(db, revision_id) == before


def test_content_version_refuses_files_of_another_revision():
    revision_id, other_id = component(), component()
    with SessionLocal() as db:
        actor_id = db.get(Revision, revision_id).created_by
        with pytest.raises(ValueError, match="own revision"):
            create_content_version(db, revision_id, relation_ids(db, other_id), actor_id=actor_id)
        db.rollback()


def test_content_versions_are_made_in_one_place():
    root = Path(modelryx.__file__).parent
    makers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if re.search(r"(?<!class )\bRevisionContentSnapshot\(", path.read_text(encoding="utf-8"))
    }
    # The evaluation data set is not content that somebody saved.
    assert makers == {"services/revision_content.py", "assistant/evaluation.py"}
