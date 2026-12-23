"""Notes that are pinned to a part of the 3D preview."""

import copy
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from modelryx.api import model_notes
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    ArtifactFile,
    AuditLog,
    Item,
    ModelNote,
    ModelNoteReply,
    ProjectMember,
    Revision,
    User,
    UserNotification,
)
from modelryx.services.item_purge import purge_item_records
from modelryx.services.revision_purge import purge_revision_records
from sqlalchemy import select
from test_ai_feedback import identity
from test_approval_access import Restricted
from test_model_views import STATE, Setup, _version

client = TestClient(app)
API = "/api/v1"
PLACE = {"position": [0.5, 0, 1], "size": [0.08, 0.04, 0.01]}


class Notes(Setup):
    def __init__(self):
        super().__init__()
        self.notes = f"{API}/revisions/{self.revision_id}/model-notes"
        self.other_id, _, self.other = identity("designer")

    def body(self, text="Wall too thin", **changes):
        return {
            "body": text,
            "snapshot_id": str(self.version_1),
            "occurrence_id": "model/Bracket:2",
            "part_name": "Bracket",
            "place": copy.deepcopy(PLACE),
            "state": copy.deepcopy(STATE),
            **changes,
        }

    def write(self, headers, text="Wall too thin", **changes):
        response = client.post(self.notes, headers=headers, json=self.body(text, **changes))
        assert response.status_code == 201, response.text
        return response.json()

    def list(self, headers):
        response = client.get(self.notes, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture
def setup():
    return Notes()


def _call(method, path, headers, body=None):
    return client.request(method, f"{API}/{path}", headers=headers, json=body)


def _reply(note, headers, text="Fixed"):
    return _call("POST", f"model-notes/{note['id']}/replies", headers, {"body": text})


def _close(note, headers):
    return _call("POST", f"model-notes/{note['id']}/close", headers)


def _reopen(note, headers):
    return _call("POST", f"model-notes/{note['id']}/reopen", headers)


def _delete(note, headers):
    return _call("DELETE", f"model-notes/{note['id']}", headers)


def _messages(user_id, note, unread=True):
    with SessionLocal() as db:
        rows = db.scalars(
            select(UserNotification)
            .where(
                UserNotification.user_id == user_id,
                UserNotification.entity_id == uuid.UUID(note["id"]),
            )
            .order_by(UserNotification.created_at)
        )
        return [row.message for row in rows if not unread or row.read_at is None]


def _audit(note):
    with SessionLocal() as db:
        return list(
            db.scalars(
                select(AuditLog.action)
                .where(AuditLog.entity_id == uuid.UUID(note["id"]))
                .order_by(AuditLog.occurred_at)
            )
        )


def test_a_note_comes_back_as_it_was_written(setup) -> None:
    note = setup.write(setup.reviewer, "  Wall too thin\n", occurrence_id=" model/Odd ")
    assert (note["number"], note["version_number"]) == (1, 1)
    assert note["body"] == "Wall too thin"
    assert note["occurrence_id"] == " model/Odd "
    assert (note["place"], note["state"], note["same_preview"]) == (PLACE, STATE, True)
    assert (note["closed"], note["edited_at"], note["replies"]) == (None, None, [])
    assert _call("GET", f"model-notes/{note['id']}", setup.reviewer).json() == note
    listed = setup.list(setup.reviewer)["notes"][0]
    assert "state" not in listed and "replies" not in listed
    assert {key: note[key] for key in listed} == listed


def test_designers_and_reviewers_write_and_everyone_reads(setup) -> None:
    refused = client.post(setup.notes, headers=setup.reader, json=setup.body())
    assert refused.status_code == 403
    note = setup.write(setup.reviewer)
    setup.write(setup.other)
    for headers, writes in (
        (setup.owner, True),
        (setup.reviewer, True),
        (setup.reader, False),
        (setup.admin, False),
    ):
        listed = setup.list(headers)
        assert [entry["number"] for entry in listed["notes"]] == [1, 2]
        assert listed["can_write"] is writes
        shown = _call("GET", f"model-notes/{note['id']}", headers).json()
        assert shown["can_reply"] is writes
        assert _reply(note, headers).status_code == (201 if writes else 403)


def test_who_can_close_and_reopen(setup) -> None:
    # The note is written by another designer on the revision of the owner.
    note = setup.write(setup.other)
    stranger = identity("designer")[2]
    for headers in (stranger, setup.reader):
        assert _call("GET", f"model-notes/{note['id']}", headers).json()["can_close"] is False
        assert _close(note, headers).status_code == 403
    for headers in (setup.other, setup.owner, setup.reviewer, setup.admin):
        assert _call("GET", f"model-notes/{note['id']}", headers).json()["can_close"] is True
        closed = _close(note, headers).json()
        # Closed on the newest version, although the note was written on the first.
        assert closed["closed"]["version_number"] == 2
        assert (closed["can_close"], closed["version_number"]) == (False, 1)
        assert _reopen(note, setup.reader).status_code == 403
        opened = _reopen(note, stranger)
        assert opened.status_code == 200, opened.text
        assert opened.json()["closed"] is None
    first = _close(note, setup.owner).json()["closed"]
    assert _close(note, setup.reviewer).json()["closed"] == first
    assert _reply(note, setup.other, "Thanks").status_code == 201
    assert _audit(note).count("model_note.closed") == 5
    assert _audit(note).count("model_note.reopened") == 4


def test_only_the_writer_changes_a_text(setup) -> None:
    note = setup.write(setup.reviewer)
    path = f"model-notes/{note['id']}"
    for headers in (setup.owner, setup.admin):
        assert _call("PATCH", path, headers, {"body": "x"}).status_code == 403
    same = _call("PATCH", path, setup.reviewer, {"body": "Wall too thin "}).json()
    assert same["edited_at"] is None
    changed = _call("PATCH", path, setup.reviewer, {"body": "Wall is 1 mm"}).json()
    assert changed["body"] == "Wall is 1 mm" and changed["edited_at"]
    reply = _reply(note, setup.owner).json()["replies"][0]
    path = f"model-note-replies/{reply['id']}"
    assert (reply["author_name"], reply["can_edit"]) != (None, False)
    assert _call("PATCH", path, setup.reviewer, {"body": "x"}).status_code == 403
    edited = _call("PATCH", path, setup.owner, {"body": "Fixed in version 3"}).json()
    assert edited["replies"][0]["body"] == "Fixed in version 3"
    assert edited["replies"][0]["edited_at"]


def test_deleting_notes_and_replies(setup) -> None:
    note = setup.write(setup.reviewer)
    assert note["can_delete"] is True
    assert _delete(note, setup.owner).status_code == 403
    answered = _reply(note, setup.owner).json()
    assert _call("GET", f"model-notes/{note['id']}", setup.reviewer).json()["can_delete"] is False
    refused = _delete(note, setup.reviewer)
    assert refused.status_code == 409 and "Close it instead" in refused.json()["detail"]
    path = f"model-note-replies/{answered['replies'][0]['id']}"
    assert _call("DELETE", path, setup.reviewer).status_code == 403
    left = _call("DELETE", path, setup.owner)
    assert left.status_code == 200 and left.json()["replies"] == []
    assert _call("DELETE", path, setup.owner).status_code == 404
    assert _delete(note, setup.reviewer).status_code == 204
    assert _call("GET", f"model-notes/{note['id']}", setup.reviewer).status_code == 404
    # The message about it goes too, and its number is not used again.
    assert _messages(setup.owner_id, note, unread=False) == []
    second = setup.write(setup.reviewer)
    assert second["number"] == 2
    _reply(second, setup.owner)
    assert _delete(second, setup.admin).status_code == 204
    with SessionLocal() as db:
        assert not db.scalar(
            select(ModelNoteReply.id).where(ModelNoteReply.note_id == uuid.UUID(second["id"]))
        )
    assert _audit(note) == [
        "model_note.created",
        "model_note.reply_deleted",
        "model_note.deleted",
    ]


def test_notifications_reach_the_people_involved_once(setup) -> None:
    note = setup.write(setup.reviewer)
    assert len(_messages(setup.owner_id, note)) == 1
    assert "wrote a note. It is on Bracket." in _messages(setup.owner_id, note)[0]
    assert _messages(setup.reviewer_id, note) == []
    _reply(note, setup.owner)
    _reply(note, setup.other)
    # Two replies are one unread message for the writer, about the last one.
    with SessionLocal() as db:
        name = db.get(User, setup.other_id).display_name
    assert _messages(setup.reviewer_id, note) == [f"{name} replied to a note. It is on Bracket."]
    # The owner replied, so the second reply concerns them.
    assert _messages(setup.owner_id, note) == _messages(setup.reviewer_id, note)
    assert _messages(setup.other_id, note) == []
    read = client.post(f"{API}/me/notifications/read-all", headers=setup.reviewer)
    assert read.status_code == 204, read.text
    _close(note, setup.owner)
    assert "closed your note" in _messages(setup.reviewer_id, note)[0]
    assert len(_messages(setup.reviewer_id, note, unread=False)) == 2
    shown = client.get(f"{API}/me/notifications", headers=setup.reviewer).json()[0]
    assert shown["kind"] == "MODEL_NOTE"
    assert shown["details"]["revision_id"] == str(setup.revision_id)
    assert shown["details"]["note_id"] == note["id"]
    assert "Wall too thin" not in str(shown)


def test_notes_keep_their_version_and_notice_a_new_preview(setup) -> None:
    note = setup.write(setup.reviewer)
    current = setup.write(setup.reviewer, snapshot_id=str(setup.version_2))
    with SessionLocal() as db:
        db.get(ArtifactFile, setup.file_1).sha256 = "f" * 64
        db.commit()
    listed = {entry["id"]: entry for entry in setup.list(setup.owner)["notes"]}
    assert (listed[note["id"]]["version_number"], listed[note["id"]]["same_preview"]) == (1, False)
    assert listed[current["id"]]["same_preview"] is True


def test_a_note_needs_a_version_of_this_revision_with_a_preview(setup) -> None:
    elsewhere = Notes()
    for snapshot_id in (elsewhere.version_1, uuid.uuid4()):
        response = client.post(
            setup.notes, headers=setup.owner, json=setup.body(snapshot_id=str(snapshot_id))
        )
        assert response.status_code in {404, 409}, response.text
    assert setup.list(setup.owner)["notes"] == []


def test_another_revision_points_at_open_notes(setup) -> None:
    setup.write(setup.reviewer)
    _close(setup.write(setup.reviewer), setup.reviewer)
    with SessionLocal() as db:
        # Notes are taken on a released revision too.
        db.get(Revision, setup.revision_id).lifecycle_state = "RELEASED"
        newer = Revision(
            part_id=setup.item_id,
            revision_code="B",
            cad_system="STEP",
            native_format="STEP",
            metadata_json={},
            state="READY",
            lifecycle_state="WORKING",
            created_by=setup.owner_id,
        )
        draft = Revision(
            part_id=setup.item_id,
            revision_code="C",
            cad_system="STEP",
            native_format="STEP",
            metadata_json={},
            state="DRAFT",
            lifecycle_state="WORKING",
            created_by=setup.owner_id,
        )
        db.add_all([newer, draft])
        db.flush()
        version, _ = _version(db, draft, setup.owner_id, 1)
        newer_id, draft_id = newer.id, draft.id
        db.commit()
    setup.write(setup.reviewer)
    url = f"{API}/revisions/{newer_id}/model-notes"
    listed = client.get(url, headers=setup.reader).json()
    assert listed["notes"] == []
    assert listed["other_revisions"] == [
        {"revision_id": str(setup.revision_id), "revision_code": "A", "open_count": 2}
    ]
    # A note on a draft is only counted for people who can read the draft.
    created = client.post(
        f"{API}/revisions/{draft_id}/model-notes",
        headers=setup.owner,
        json=setup.body(snapshot_id=str(version)),
    )
    assert created.status_code == 201, created.text
    codes = lambda headers: [  # noqa: E731
        entry["revision_code"]
        for entry in client.get(url, headers=headers).json()["other_revisions"]
    ]
    assert codes(setup.owner) == ["A", "C"]
    assert codes(setup.reader) == ["A"]


def test_restricted_items_do_not_disclose_their_notes() -> None:
    item = Restricted()
    notes = Notes.__new__(Notes)
    notes.__dict__.update(item.__dict__)
    notes.notes = f"{API}/revisions/{item.revision_id}/model-notes"
    note = notes.write(item.reviewer)
    reply = _reply(note, item.owner).json()["replies"][0]
    assert client.get(notes.notes, headers=item.outsider).status_code == 404
    created = client.post(notes.notes, headers=item.outsider, json=notes.body())
    assert created.status_code == 404
    for method, path, body in (
        ("GET", "model-notes/{}", None),
        ("PATCH", "model-notes/{}", {"body": "x"}),
        ("DELETE", "model-notes/{}", None),
        ("POST", "model-notes/{}/close", None),
        ("POST", "model-notes/{}/reopen", None),
        ("POST", "model-notes/{}/replies", {"body": "x"}),
        ("PATCH", "model-note-replies/{}", {"body": "x"}),
        ("DELETE", "model-note-replies/{}", None),
    ):
        known = reply["id"] if "replies/" in path else note["id"]
        hidden = _call(method, path.format(known), item.outsider, body)
        unknown = _call(method, path.format(uuid.uuid4()), item.outsider, body)
        assert hidden.status_code == unknown.status_code == 404, (method, path)
        assert hidden.json() == unknown.json()
    # Someone who has left the project is not told about new replies.
    before = _messages(item.reviewer_id, note)
    item.leave(item.reviewer_id)
    third = identity("designer")
    with SessionLocal() as db:
        db.add(ProjectMember(project_id=item.project_id, user_id=third[0]))
        db.commit()
    assert _reply(note, third[2]).status_code == 201
    assert _messages(item.reviewer_id, note) == before
    assert len(_messages(item.owner_id, note)) == 1


def test_signing_in_is_required(setup) -> None:
    assert client.get(setup.notes).status_code == 401
    assert client.post(setup.notes, json=setup.body()).status_code == 401


@pytest.mark.parametrize(
    "changes",
    [
        {"body": "   "},
        {"body": "x" * 2001},
        {"body": "a\x00b"},
        {"occurrence_id": ""},
        {"part_name": " "},
        {"part_name": "x" * 501},
        {"place": {**PLACE, "position": [0.5, 0, 1.1]}},
        {"place": {**PLACE, "position": [0.5, 0]}},
        {"place": {**PLACE, "size": [-1, 0, 0]}},
        {"place": {"position": [0, 0, 0]}},
        {"place": {**PLACE, "extra": 1}},
        {"state": {}},
        {"state": {**STATE, "version": 2}},
        {"number": 7},
        {"snapshot_id": "x"},
    ],
)
def test_malformed_notes_are_refused(setup, changes) -> None:
    response = client.post(setup.notes, headers=setup.owner, json=setup.body(**changes))
    assert response.status_code == 422, response.text


def test_the_number_of_notes_and_replies_is_limited(setup, monkeypatch) -> None:
    monkeypatch.setattr(model_notes, "MAX_NOTES", 2)
    monkeypatch.setattr(model_notes, "MAX_REPLIES", 1)
    note = setup.write(setup.owner)
    setup.write(setup.owner)
    assert client.post(setup.notes, headers=setup.owner, json=setup.body()).status_code == 409
    assert _reply(note, setup.owner).status_code == 201
    assert _reply(note, setup.owner).status_code == 409


def test_notes_written_at_the_same_moment_get_different_numbers(setup) -> None:
    with ThreadPoolExecutor(6) as pool:
        notes = list(pool.map(lambda n: setup.write(setup.owner, f"Note {n}"), range(6)))
    assert sorted(note["number"] for note in notes) == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("whole_item", [True, False])
def test_permanent_deletion_removes_the_notes(setup, whole_item) -> None:
    note = setup.write(setup.reviewer)
    _reply(note, setup.owner)
    _close(note, setup.owner)
    with SessionLocal() as db:
        item = db.get(Item, setup.item_id)
        if whole_item:
            purge_item_records(db, item)
        else:
            purge_revision_records(db, item, db.get(Revision, setup.revision_id))
        db.commit()
        assert db.get(ModelNote, uuid.UUID(note["id"])) is None
