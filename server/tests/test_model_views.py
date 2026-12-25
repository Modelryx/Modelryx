"""Saved 3D views of a revision's preview."""

import copy
import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api import model_views
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    Artifact,
    ArtifactFile,
    AuditLog,
    Item,
    ItemProject,
    ModelView,
    Project,
    ProjectMember,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
)
from modelryx.services.item_purge import purge_item_records
from modelryx.services.model_view_state import ModelViewStateV1
from modelryx.services.revision_purge import purge_revision_records
from pydantic import ValidationError
from sqlalchemy import select
from test_ai_feedback import identity

client = TestClient(app)

STATE = {
    "version": 1,
    "camera": {
        "direction": [0.58, -0.58, 0.58],
        "target": [0, 0, 0.1],
        "size": 1.2,
        "projection": "perspective",
        "up": "z",
    },
    "section": {"axis": "x", "position": 0.62, "flipped": False},
    "explosion": 0,
    "parts": {"hidden": ["model/Housing:1"]},
    "display": {"mode": "shaded-edges", "transparency": 0},
    "selected": ["model/Bracket:2"],
    "measurements": [
        {"type": "distance", "points": [[0.01, 0, 0], [0.04, 0, 0]]},
        {
            "type": "diameter",
            "points": [[0.02, 0, 0]],
            "circle": {"center": [0.01, 0, 0], "normal": [0, 0, 1], "sweep": 6.283185307},
        },
        {"type": "edge", "points": [[0, 0, 0], [0.1, 0, 0], [0.2, 0.1, 0]], "length": 0.25},
    ],
}


def _version(db, revision, owner_id, sequence):
    """A content version with a preview of its own."""
    token = uuid.uuid4().hex
    snapshot = RevisionContentSnapshot(
        revision_id=revision.id, sequence=sequence, commit_id=uuid.uuid4(), created_by=owner_id
    )
    artifact = Artifact(
        artifact_type="GLB", name="3D preview", classification="AUTHORITATIVE", created_by=owner_id
    )
    db.add_all([snapshot, artifact])
    db.flush()
    relation = RevisionArtifactRelation(
        revision_id=revision.id,
        artifact_id=artifact.id,
        relation_type="REPRESENTATION",
        created_by=owner_id,
    )
    file = ArtifactFile(
        revision_id=revision.id,
        artifact_id=artifact.id,
        reference_name="MODEL",
        role="PRIMARY",
        kind="GLB",
        storage_key=f"test/{token}/model.glb",
        original_filename="model.glb",
        mime_type="model/gltf-binary",
        byte_size=10,
        sha256=token * 2,
        state="VERIFIED",
    )
    db.add_all([relation, file])
    db.flush()
    db.add(RevisionContentSnapshotArtifact(snapshot_id=snapshot.id, relation_id=relation.id))
    db.flush()
    return snapshot.id, file.id


class Setup:
    def __init__(self):
        self.owner_id, _, self.owner = identity("designer")
        self.reviewer_id, _, self.reviewer = identity("reviewer")
        self.reader_id, _, self.reader = identity("reader")
        self.admin_id, _, self.admin = identity("administrator-only")
        with SessionLocal() as db:
            token = uuid.uuid4().hex[:10]
            item = Item(
                part_number=f"VIEW-{token}",
                name="Viewed bracket",
                part_type="PART",
                created_by=self.owner_id,
            )
            db.add(item)
            db.flush()
            revision = Revision(
                part_id=item.id,
                revision_code="A",
                cad_system="STEP",
                native_format="STEP",
                metadata_json={},
                state="READY",
                lifecycle_state="WORKING",
                created_by=self.owner_id,
            )
            db.add(revision)
            db.flush()
            item.current_revision_id = revision.id
            self.item_id, self.revision_id = item.id, revision.id
            self.version_1, self.file_1 = _version(db, revision, self.owner_id, 1)
            self.version_2, _ = _version(db, revision, self.owner_id, 2)
            db.commit()
        self.url = f"/api/v1/revisions/{self.revision_id}/model-views"

    def body(self, name="Crack", **changes):
        return {
            "name": name,
            "snapshot_id": str(self.version_1),
            "state": copy.deepcopy(STATE),
            **changes,
        }

    def create(self, headers, name="Crack", **changes):
        return client.post(self.url, headers=headers, json=self.body(name, **changes))

    def saved(self, headers, name="Crack", **changes):
        response = self.create(headers, name, **changes)
        assert response.status_code == 201, response.text
        return response.json()

    def names(self, headers):
        response = client.get(self.url, headers=headers)
        assert response.status_code == 200, response.text
        return [view["name"] for view in response.json()["views"]]


@pytest.fixture
def setup():
    return Setup()


def _view(view_id, headers):
    return client.get(f"/api/v1/model-views/{view_id}", headers=headers)


def _patch(view_id, headers, **body):
    return client.patch(f"/api/v1/model-views/{view_id}", headers=headers, json=body)


def _delete(view_id, headers):
    return client.delete(f"/api/v1/model-views/{view_id}", headers=headers)


def _audit(view_id):
    with SessionLocal() as db:
        return list(
            db.scalars(
                select(AuditLog.action)
                .where(AuditLog.entity_id == uuid.UUID(view_id))
                .order_by(AuditLog.occurred_at)
            )
        )


def test_a_view_comes_back_as_it_was_saved(setup) -> None:
    view = setup.saved(setup.owner, "  Crack at the bracket  ", description=" See here. ")
    assert view["name"] == "Crack at the bracket" and view["description"] == "See here."
    assert view["scope"] == "PERSONAL" and view["version_number"] == 1
    read = _view(view["id"], setup.owner).json()
    assert read["state"] == STATE
    assert read["same_preview"] and read["can_edit"] and read["can_delete"]
    assert "state" not in client.get(setup.url, headers=setup.owner).json()["views"][0]


def test_personal_views_are_seen_only_by_their_owner(setup) -> None:
    view = setup.saved(setup.reader)
    assert setup.names(setup.reader) == ["Crack"]
    for headers in (setup.owner, setup.admin, setup.reviewer):
        assert setup.names(headers) == []
        assert _view(view["id"], headers).status_code == 404
        assert _patch(view["id"], headers, name="Mine").status_code == 404
        assert _delete(view["id"], headers).status_code == 404
    assert _audit(view["id"]) == []


def test_designers_and_reviewers_share_and_everyone_sees_it(setup) -> None:
    shared = setup.saved(setup.owner, "Shared", scope="SHARED")
    setup.saved(setup.reviewer, "Second", scope="SHARED")
    for headers in (setup.reader, setup.admin):
        assert setup.create(headers, "No", scope="SHARED").status_code == 403
        assert client.get(setup.url, headers=headers).json()["can_share"] is False
    setup.saved(setup.reader, "A private one")
    # Shared views first, then by name.
    assert setup.names(setup.reader) == ["Second", "Shared", "A private one"]
    assert client.get(setup.url, headers=setup.owner).json()["can_share"] is True
    read = _view(shared["id"], setup.reader).json()
    assert read["state"] == STATE and not read["can_edit"] and not read["can_delete"]


def test_only_the_owner_changes_a_shared_view_and_admins_can_delete_it(setup) -> None:
    view = setup.saved(setup.owner, "Shared", scope="SHARED")
    for headers in (setup.reviewer, setup.reader, setup.admin):
        assert _patch(view["id"], headers, name="Other").status_code == 403
    for headers in (setup.reviewer, setup.reader):
        assert _delete(view["id"], headers).status_code == 403
    assert _view(view["id"], setup.admin).json()["can_delete"]
    assert _delete(view["id"], setup.admin).status_code == 204
    assert _view(view["id"], setup.owner).status_code == 404
    assert _audit(view["id"]) == ["model_view.shared", "model_view.deleted"]


def test_sharing_later_needs_the_permission_and_is_audited(setup) -> None:
    private = setup.saved(setup.reader)
    assert _patch(private["id"], setup.reader, scope="SHARED").status_code == 403
    assert _view(private["id"], setup.reader).json()["scope"] == "PERSONAL"
    view = setup.saved(setup.owner)
    assert _patch(view["id"], setup.owner, name="Renamed").json()["name"] == "Renamed"
    assert _patch(view["id"], setup.owner, scope="SHARED").json()["scope"] == "SHARED"
    assert _patch(view["id"], setup.owner, description="More").status_code == 200
    assert _patch(view["id"], setup.owner, scope="PERSONAL").status_code == 200
    assert _view(view["id"], setup.reader).status_code == 404
    assert _delete(view["id"], setup.owner).status_code == 204
    assert _audit(view["id"]) == [
        "model_view.shared",
        "model_view.updated",
        "model_view.unshared",
    ]


def test_names_are_unique_among_shared_and_among_ones_own(setup) -> None:
    setup.saved(setup.owner, "Same", scope="SHARED")
    setup.saved(setup.owner, "Same")
    setup.saved(setup.reviewer, "Same")
    assert setup.create(setup.owner, "Same").status_code == 409
    assert setup.create(setup.reviewer, "Same", scope="SHARED").status_code == 409
    other = setup.saved(setup.owner, "Other")
    # Also when the state changes with the name, which looks up the preview.
    response = _patch(
        other["id"], setup.owner, name="Same", state=STATE, snapshot_id=str(setup.version_2)
    )
    assert response.status_code == 409 and "already exists" in response.json()["detail"]
    assert _patch(other["id"], setup.owner, scope="SHARED", name="Same").status_code == 409
    assert _view(other["id"], setup.owner).json()["name"] == "Other"


def test_views_keep_their_version_and_notice_a_new_preview(setup) -> None:
    view = setup.saved(setup.owner)
    with SessionLocal() as db:
        db.get(ArtifactFile, setup.file_1).sha256 = "f" * 64
        db.commit()
    assert _view(view["id"], setup.owner).json()["same_preview"] is False
    assert client.get(setup.url, headers=setup.owner).json()["views"][0]["same_preview"] is False
    changed = {**STATE, "explosion": 0.5}
    assert _patch(view["id"], setup.owner, state=changed).status_code == 422
    assert _patch(view["id"], setup.owner, snapshot_id=str(setup.version_2)).status_code == 422
    updated = _patch(
        view["id"], setup.owner, state=changed, snapshot_id=str(setup.version_2)
    ).json()
    assert updated["version_number"] == 2 and updated["same_preview"]
    assert updated["state"]["explosion"] == 0.5


def test_a_view_needs_a_version_of_this_revision_with_a_preview(setup) -> None:
    other = Setup()
    assert setup.create(setup.owner, snapshot_id=str(other.version_1)).status_code == 404
    with SessionLocal() as db:
        db.get(ArtifactFile, setup.file_1).state = "PENDING"
        db.commit()
    assert setup.create(setup.owner).status_code == 409


def test_released_revisions_take_views(setup) -> None:
    with SessionLocal() as db:
        db.get(Revision, setup.revision_id).lifecycle_state = "RELEASED"
        db.commit()
    setup.saved(setup.reviewer, "Approved here", scope="SHARED")


def test_restricted_items_do_not_disclose_their_views(setup) -> None:
    view = setup.saved(setup.reviewer, "Secret", scope="SHARED")
    own = setup.saved(setup.reader, "Own")
    with SessionLocal() as db:
        project = Project(
            key=f"V-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=setup.owner_id
        )
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=setup.reviewer_id))
        db.add(ItemProject(item_id=setup.item_id, project_id=project.id))
        db.commit()
    assert setup.names(setup.reviewer) == ["Secret"]
    assert client.get(setup.url, headers=setup.reader).status_code == 404
    assert setup.create(setup.reader, "New").status_code == 404
    for view_id in (view["id"], own["id"], str(uuid.uuid4())):
        for response in (
            _view(view_id, setup.reader),
            _patch(view_id, setup.reader, name="x"),
            _delete(view_id, setup.reader),
        ):
            assert response.status_code == 404
            assert response.json()["detail"] == "View not found"


def test_signing_in_is_required(setup) -> None:
    view = setup.saved(setup.owner, scope="SHARED")
    assert client.get(setup.url).status_code == 401
    assert client.get(f"/api/v1/model-views/{view['id']}").status_code == 401


def _changed(path, value):
    state = copy.deepcopy(STATE)
    target = state
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return state


@pytest.mark.parametrize(
    "state",
    [
        _changed(["version"], 2),
        _changed(["note"], "extra"),
        _changed(["camera", "fov"], 30),
        _changed(["camera", "direction"], [0, 0, 0]),
        _changed(["camera", "direction"], [1, 0]),
        _changed(["camera", "size"], 0),
        _changed(["camera", "size"], "1.2"),
        _changed(["camera", "target"], [1e300, 0, 0]),
        _changed(["section", "axis"], "w"),
        _changed(["section", "position"], 1.1),
        _changed(["section", "flipped"], 1),
        _changed(["explosion"], -0.1),
        _changed(["parts"], {"hidden": [], "visible": []}),
        _changed(["parts"], {}),
        _changed(["parts"], {"hidden": [""]}),
        _changed(["parts"], {"hidden": ["a\x00b"]}),
        _changed(["parts"], {"hidden": ["x"] * 2001}),
        _changed(["parts"], {"hidden": [f"{i:04}" + "x" * 1_500 for i in range(400)]}),
        _changed(["display", "mode"], "xray"),
        _changed(["display", "transparency"], 101),
        _changed(["measurements"], [{"type": "distance", "points": [[0, 0, 0]]}]),
        _changed(["measurements"], [{"type": "point", "points": [[0, 0, 0]], "length": 1}]),
        _changed(["measurements"], [{"type": "edge", "points": [[0, 0, 0]] * 3}]),
        _changed(["measurements"], [{"type": "edge", "points": [[0, 0, 0]] * 61, "length": 1}]),
        _changed(["measurements"], [{"type": "point", "points": [[0, 0, 0]]}] * 51),
    ],
)
def test_malformed_states_are_refused(setup, state) -> None:
    assert setup.create(setup.owner, state=state).status_code == 422
    assert setup.names(setup.owner) == []


@pytest.mark.parametrize("name", ["", "   ", "x" * 101, "a\x00b"])
def test_malformed_names_are_refused(setup, name) -> None:
    assert setup.create(setup.owner, name).status_code == 422


@pytest.mark.parametrize("text", ["\ud800", "a\x00"])
def test_text_that_cannot_be_stored_is_refused(text) -> None:
    # Python's JSON reader accepts half of a surrogate pair; PostgreSQL does not.
    with pytest.raises(ValidationError):
        ModelViewStateV1.model_validate(_changed(["selected"], [text]))


def test_a_view_keeps_what_the_parts_are_colored_by(setup) -> None:
    state = {**STATE, "colorBy": "release"}
    view = setup.saved(setup.owner, state=state)
    assert _view(view["id"], setup.owner).json()["state"] == state
    for wrong in ("supplier", "", 1):
        refused = setup.create(setup.owner, "x", state={**STATE, "colorBy": wrong})
        assert refused.status_code == 422, refused.text


def test_a_view_keeps_whether_dimensions_are_shown(setup) -> None:
    for shown in ("shown", "all"):
        view = setup.saved(setup.owner, shown, state={**STATE, "pmi": shown})
        assert _view(view["id"], setup.owner).json()["state"]["pmi"] == shown
    refused = setup.create(setup.owner, "x", state={**STATE, "pmi": True})
    assert refused.status_code == 422, refused.text


def test_a_view_remembers_the_view_of_the_cad_file(setup) -> None:
    state = {**STATE, "pmi": "shown", "cadView": "Bore & seat \u2300"}
    view = setup.saved(setup.owner, state=state)
    assert _view(view["id"], setup.owner).json()["state"] == state
    for wrong in ("", "x" * 256, "a\x00", 1):
        refused = setup.create(setup.owner, "x", state={**state, "cadView": wrong})
        assert refused.status_code == 422, refused.text
    # It names annotations, so they have to be shown.
    refused = setup.create(setup.owner, "x", state={**STATE, "cadView": "MBD_B"})
    assert refused.status_code == 422, refused.text


def test_a_view_can_turn_the_model_over(setup) -> None:
    for up in ("x", "-x", "y", "-y", "-z"):
        view = setup.saved(
            setup.owner, up, state={**STATE, "camera": {**STATE["camera"], "up": up}}
        )
        assert _view(view["id"], setup.owner).json()["state"]["camera"]["up"] == up
    wrong = {**STATE, "camera": {**STATE["camera"], "up": "+z"}}
    assert setup.create(setup.owner, "x", state=wrong).status_code == 422


def test_a_view_can_be_tilted(setup) -> None:
    top = [0.7, 0.7, -0.1]
    view = setup.saved(setup.owner, "x", state=_changed(["camera", "top"], top))
    assert _view(view["id"], setup.owner).json()["state"]["camera"]["top"] == top
    # Along the direction of the camera, nothing is up.
    for wrong in ([0, 0, 0], STATE["camera"]["direction"], [1, 0]):
        refused = setup.create(setup.owner, "x", state=_changed(["camera", "top"], wrong))
        assert refused.status_code == 422, refused.text


def test_unusual_part_ids_and_a_visible_list_are_kept(setup) -> None:
    ids = ["Gehäuse/Schraube:1", "零件/螺栓:2", "a b\\c\"d'e", "🙂"]
    state = _changed(["parts"], {"visible": ids})
    del state["section"]
    view = setup.saved(setup.owner, "ビュー", state=state)
    assert _view(view["id"], setup.owner).json()["state"] == state


def test_the_number_of_views_is_limited(setup, monkeypatch) -> None:
    monkeypatch.setattr(model_views, "MAX_PERSONAL", 2)
    monkeypatch.setattr(model_views, "MAX_SHARED", 1)
    first = setup.saved(setup.owner, "1")
    setup.saved(setup.owner, "2")
    assert setup.create(setup.owner, "3").status_code == 409
    # Other people and shared views have their own limit.
    setup.saved(setup.reader, "3")
    setup.saved(setup.reviewer, "S", scope="SHARED")
    assert _patch(first["id"], setup.owner, scope="SHARED").status_code == 409
    assert _patch(first["id"], setup.owner, name="still editable").status_code == 200


@pytest.mark.parametrize("whole_item", [True, False])
def test_permanent_deletion_removes_the_views(setup, whole_item) -> None:
    view = setup.saved(setup.owner, "Shared", scope="SHARED")
    own = setup.saved(setup.reader)
    with SessionLocal() as db:
        item = db.get(Item, setup.item_id)
        if whole_item:
            purge_item_records(db, item)
        else:
            purge_revision_records(db, item, db.get(Revision, setup.revision_id))
        db.commit()
        for view_id in (view["id"], own["id"]):
            assert db.get(ModelView, uuid.UUID(view_id)) is None
