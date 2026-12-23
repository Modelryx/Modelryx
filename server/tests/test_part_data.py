"""Data about the parts of a 3D preview."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    Artifact,
    ArtifactFile,
    BomViewRevision,
    Item,
    ItemClassification,
    ItemProject,
    MetadataExtraction,
    PartClass,
    Project,
    ProjectMember,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
)
from modelryx.services.storage import get_storage
from sqlalchemy import select
from test_ai_feedback import identity
from test_assembly_feature_search import _line, _node

client = TestClient(app)


def _preview(db, revision, snapshot, items):
    """The structure file of a 3D preview."""
    key = f"test/{uuid.uuid4().hex}/model-preview.json"
    data = json.dumps({"items": items}).encode()
    with get_storage(get_settings()).open_write(key) as stream:
        stream.write(data)
    artifact = Artifact(
        artifact_type="METADATA",
        name="3D preview",
        classification="AUTHORITATIVE",
        created_by=revision.created_by,
    )
    db.add(artifact)
    db.flush()
    relation = RevisionArtifactRelation(
        revision_id=revision.id,
        artifact_id=artifact.id,
        relation_type="REPRESENTATION",
        created_by=revision.created_by,
    )
    db.add_all(
        [
            relation,
            ArtifactFile(
                revision_id=revision.id,
                artifact_id=artifact.id,
                reference_name="METADATA",
                role="PRIMARY",
                kind="METADATA",
                storage_key=key,
                original_filename="model-preview.json",
                mime_type="application/json",
                byte_size=len(data),
                sha256=uuid.uuid4().hex * 2,
                state="VERIFIED",
            ),
        ]
    )
    db.flush()
    db.add(RevisionContentSnapshotArtifact(snapshot_id=snapshot, relation_id=relation.id))
    db.flush()


def _item(preview_id, name, parent=None, node_type="part"):
    return {
        "occurrenceId": preview_id,
        "name": name,
        "nodeType": node_type,
        **({"parentOccurrenceId": parent} if parent else {}),
    }


class Assembly:
    """A gearbox with a housing, two equal bolts, and a shaft unit with one more bolt."""

    def __init__(self):
        with SessionLocal() as db:
            box, box_revision = _node(db, assembly=True)
            unit, unit_revision = _node(db, assembly=True)
            housing, housing_revision = _node(db)
            bolt, bolt_revision = _node(db)

            def line(parent, child, key, name):
                row = _line(db, parent, child, 1)
                row.occurrence_key, row.reference_designator = key, name

            line(box_revision, housing_revision, "gearbox.sldasm::occ-1", "Housing-1")
            line(box_revision, bolt_revision, "gearbox.sldasm::a", "Bolt-1")
            line(box_revision, bolt_revision, "gearbox.sldasm::b", "Bolt-2")
            line(box_revision, unit_revision, "gearbox.sldasm::c", "Shaft unit")
            line(box_revision, housing_revision, "gearbox.sldasm::d", "Not in the preview")
            line(unit_revision, bolt_revision, "unit.sldasm::e", "Bolt-1")
            fastener = PartClass(code=f"F-{uuid.uuid4().hex[:12]}", name="Fastener")
            db.add(fastener)
            db.flush()
            screw = PartClass(
                code=f"S-{uuid.uuid4().hex[:12]}", name="Screw", parent_id=fastener.id
            )
            db.add(screw)
            db.flush()
            db.add(
                ItemClassification(
                    item_id=bolt.id, class_id=screw.id, standard_status="OBSOLETE"
                )
            )
            housing_revision.lifecycle_state = "RELEASED"
            self.snapshot = db.scalar(
                select(RevisionContentSnapshot.id).where(
                    RevisionContentSnapshot.revision_id == box_revision.id
                )
            )
            _preview(
                db,
                box_revision,
                self.snapshot,
                [
                    _item("root", "Gearbox", node_type="assembly"),
                    _item("occ-1", "Housing", "root"),
                    _item("p2", "Bolt-1", "root"),
                    _item("p3", "Bolt-2", "root"),
                    _item("p4", "Shaft unit", "root", "assembly"),
                    _item("p5", "Bolt-1", "p4"),
                ],
            )
            self.classes = [
                {"code": fastener.code, "name": "Fastener"},
                {"code": screw.code, "name": "Screw"},
            ]
            self.box, self.housing, self.bolt, self.unit = (
                row.id for row in (box_revision, housing_revision, bolt_revision, unit_revision)
            )
            self.items = {row.id: row.part_id for row in (box_revision, bolt_revision)}
            self.numbers = {
                housing_revision.id: housing.part_number,
                bolt_revision.id: bolt.part_number,
            }
            self.box_item, self.unit_item = box.id, unit.id
            db.commit()

    def read(self, revision_id=None, headers=AUTH, **params):
        return client.get(
            f"/api/v1/revisions/{revision_id or self.box}/preview/part-data",
            headers=headers,
            params=params,
        )

    def data(self, *args, **params):
        response = self.read(*args, **params)
        assert response.status_code == 200, response.text
        return response.json()

    def part(self, revision_id, **params):
        parts = {row["revision_id"]: row for row in self.data(**params)["parts"]}
        return parts[str(revision_id)]


@pytest.fixture
def assembly():
    return Assembly()


def test_the_parts_of_an_assembly_are_described_once_each(assembly) -> None:
    data = assembly.data()
    links = {row["preview_id"]: (row["revision_id"], row["by_name"]) for row in data["links"]}
    assert links == {
        "occ-1": (str(assembly.housing), False),
        "p2": (str(assembly.bolt), True),
        "p3": (str(assembly.bolt), True),
        "p4": (str(assembly.unit), True),
        "p5": (str(assembly.bolt), True),
    }
    assert (data["unlinked"], data["whole"]) == (1, None)
    assert len(data["parts"]) == 3
    bolt = assembly.part(assembly.bolt)
    assert bolt["item_number"] == assembly.numbers[assembly.bolt]
    assert bolt["material"] == "feature-test-material"
    assert (bolt["class_path"], bolt["standard_status"]) == (assembly.classes, "OBSOLETE")
    assert bolt["release_state"] == "WORKING"
    housing = assembly.part(assembly.housing)
    assert (housing["class_path"], housing["standard_status"]) == ([], None)
    assert housing["release_state"] == "RELEASED"
    # What the metadata of an assembly calls its material belongs to one of its parts.
    unit = assembly.part(assembly.unit)
    assert (unit["item_type"], unit["material"]) == ("ASSEMBLY", None)


def test_the_newest_usable_metadata_gives_the_material(assembly) -> None:
    def extraction(db, material, status, age):
        old = db.scalar(
            select(MetadataExtraction).where(MetadataExtraction.revision_id == assembly.bolt)
        )
        values = {
            column.key: getattr(old, column.key)
            for column in MetadataExtraction.__table__.columns
            if column.key not in {"id", "created_at"}
        }
        db.add(
            MetadataExtraction(
                **{**values, "material": material, "status": status},
                created_at=datetime.now(UTC) + timedelta(minutes=age),
            )
        )
        db.commit()

    with SessionLocal() as db:
        extraction(db, " Steel 8.8 ", "PARTIAL", 5)
        extraction(db, "Broken", "INVALID", 9)
    assert assembly.part(assembly.bolt)["material"] == "Steel 8.8"
    with SessionLocal() as db:
        extraction(db, "  ", "READY", 10)
    assert assembly.part(assembly.bolt)["material"] is None


def test_the_release_state_follows_the_approval(assembly) -> None:
    owner_id, _, owner = identity("designer")
    reviewer = identity("reviewer")[2]
    with SessionLocal() as db:
        db.get(Revision, assembly.bolt).created_by = owner_id
        db.commit()
    url = f"/api/v1/items/{assembly.items[assembly.bolt]}/revisions/{assembly.bolt}"

    def state():
        return assembly.part(assembly.bolt)["release_state"]

    requested = client.post(f"{url}/approval-requests", headers=owner, json={})
    assert requested.status_code == 201, requested.text
    assert state() == "IN_APPROVAL"
    decision = f"/api/v1/approval-requests/{requested.json()['id']}/decision"
    approved = client.post(
        decision, headers=reviewer, json={"decision": "APPROVED", "comment": "Fine"}
    )
    assert approved.status_code == 200, approved.text
    assert state() == "APPROVED"
    with SessionLocal() as db:
        # New content makes the approval outdated.
        db.add(
            RevisionContentSnapshot(
                revision_id=assembly.bolt,
                sequence=2,
                commit_id=uuid.uuid4(),
                created_by=owner_id,
            )
        )
        db.commit()
    assert state() == "WORKING"
    with SessionLocal() as db:
        db.get(Revision, assembly.bolt).lifecycle_state = "SUPERSEDED"
        db.commit()
    assert state() == "SUPERSEDED"


def test_a_single_part_is_described_as_a_whole(assembly) -> None:
    data = assembly.data(assembly.bolt)
    assert (data["whole"], data["links"], data["unlinked"]) == (str(assembly.bolt), [], 0)
    assert [row["material"] for row in data["parts"]] == ["feature-test-material"]


def test_an_assembly_without_a_parts_list_has_no_data() -> None:
    with SessionLocal() as db:
        _, revision = _node(db, assembly=True)
        db.delete(
            db.scalar(select(BomViewRevision).where(BomViewRevision.revision_id == revision.id))
        )
        db.commit()
        revision_id = revision.id
    response = client.get(f"/api/v1/revisions/{revision_id}/preview/part-data", headers=AUTH)
    assert response.json() == {"parts": [], "links": [], "unlinked": 0, "whole": None}


def test_an_older_version_only_has_its_direct_lines(assembly) -> None:
    with SessionLocal() as db:
        owner = db.get(Revision, assembly.box).created_by
        db.add(
            RevisionContentSnapshot(
                revision_id=assembly.box, sequence=2, commit_id=uuid.uuid4(), created_by=owner
            )
        )
        db.commit()
    data = assembly.data(snapshot_id=str(assembly.snapshot))
    assert {row["preview_id"] for row in data["links"]} == {"occ-1", "p2", "p3", "p4"}


def test_missing_previews_and_versions_are_explained(assembly) -> None:
    assert assembly.read(uuid.uuid4()).status_code == 404
    assert assembly.read(snapshot_id=str(uuid.uuid4())).status_code == 404
    with SessionLocal() as db:
        _, parent = _node(db, assembly=True)
        _, child = _node(db)
        _line(db, parent, child, 1)
        db.commit()
        parent_id = parent.id
    without = assembly.read(parent_id)
    assert without.status_code == 409
    assert "unavailable" in without.json()["detail"]


def test_read_access_is_that_of_the_parts_list(assembly) -> None:
    member_id, _, member = identity("reader")
    outsider = identity("reader")[2]
    assert assembly.read(headers=outsider).status_code == 200
    with SessionLocal() as db:
        admin = db.get(Revision, assembly.box).created_by
        project = Project(
            key=f"P-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=admin
        )
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=member_id))
        db.add(ItemProject(item_id=db.get(Item, assembly.unit_item).id, project_id=project.id))
        db.commit()
        project_id = project.id
    # One restricted component hides the list, as everywhere else.
    refused = assembly.read(headers=outsider)
    assert refused.status_code == 403
    assert "Shaft" not in refused.text
    assert assembly.read(headers=member).status_code == 200
    with SessionLocal() as db:
        db.add(ItemProject(item_id=assembly.box_item, project_id=project_id))
        db.commit()
    assert assembly.read(headers=outsider).status_code == 404
