"""Pairs of items that are meant to overlap in an assembly."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from modelryx.api import clash_exceptions
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    ClashException,
    Item,
    ItemProject,
    Project,
    ProjectMember,
    Revision,
    User,
)
from modelryx.services.item_purge import purge_item_records
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from test_ai_feedback import identity
from test_assembly_feature_search import _line, _node

client = TestClient(app)
API = "/api/v1"


class Assembly:
    """Two revisions of an assembly with a plate and a screw, and somebody of each role."""

    def __init__(self):
        self.designer_id, _, self.designer = identity("designer")
        self.reviewer_id, _, self.reviewer = identity("reviewer")
        self.reader_id, _, self.reader = identity("reader")
        with SessionLocal() as db:
            owner = db.get(User, self.designer_id)
            box, first = _node(db, assembly=True, owner=owner)
            _, second = _node(db, assembly=True, item=box, code="B", owner=owner)
            plate, plate_revision = _node(db, owner=owner)
            screw, screw_revision = _node(db, owner=owner)
            _line(db, first, plate_revision, 1)
            _line(db, first, screw_revision, 4)
            db.commit()
            self.box, self.plate, self.screw = box.id, plate.id, screw.id
            self.first, self.second, self.part = first.id, second.id, plate_revision.id

    def marks(self, headers=None, revision_id=None):
        response = self.read(headers or self.designer, revision_id)
        assert response.status_code == 200, response.text
        return response.json()["exceptions"]

    def read(self, headers, revision_id=None):
        return client.get(
            f"{API}/revisions/{revision_id or self.first}/clash-exceptions", headers=headers
        )

    def mark(self, headers=None, items=None, revision_id=None):
        return client.post(
            f"{API}/revisions/{revision_id or self.first}/clash-exceptions",
            headers=headers or self.designer,
            json={"item_ids": [str(item) for item in items or (self.screw, self.plate)]},
        )

    def unmark(self, mark, headers=None):
        return client.delete(
            f"{API}/clash-exceptions/{mark['id']}", headers=headers or self.designer
        )

    def restrict(self, item_id, *members):
        with SessionLocal() as db:
            owner = db.get(Revision, self.first).created_by
            project = Project(
                key=f"P-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=owner
            )
            db.add(project)
            db.flush()
            db.add(ItemProject(item_id=item_id, project_id=project.id))
            db.add_all(ProjectMember(project_id=project.id, user_id=user) for user in members)
            db.commit()


@pytest.fixture
def assembly():
    return Assembly()


def test_a_mark_is_for_everybody_and_every_revision(assembly) -> None:
    created = assembly.mark()
    assert created.status_code == 201, created.text
    mark = created.json()
    assert mark["item_ids"] == [str(item) for item in sorted((assembly.screw, assembly.plate))]
    assert mark["created_by_name"]
    for headers in (assembly.designer, assembly.reviewer, assembly.reader):
        for revision_id in (assembly.first, assembly.second):
            assert assembly.marks(headers, revision_id) == [mark]
    # Another assembly with the same screw has its own.
    assert Assembly().marks() == []
    # Somebody else can remove it.
    assert assembly.unmark(mark, assembly.reviewer).status_code == 204
    assert assembly.marks() == []
    assert assembly.unmark(mark).status_code == 404
    with SessionLocal() as db:
        rows = db.scalars(
            select(AuditLog)
            .where(AuditLog.entity_id == uuid.UUID(mark["id"]))
            .order_by(AuditLog.occurred_at)
        ).all()
        assert [(row.action, row.actor_id) for row in rows] == [
            ("clash_exception.created", assembly.designer_id),
            ("clash_exception.deleted", assembly.reviewer_id),
        ]
        assert rows[0].details_json["item_ids"] == mark["item_ids"]


def test_a_pair_is_marked_once(assembly) -> None:
    first = assembly.mark().json()
    again = assembly.mark(assembly.reviewer, (assembly.plate, assembly.screw))
    assert again.status_code == 201
    assert again.json() == first
    # Two equal screws can overlap each other.
    same = assembly.mark(items=(assembly.screw, assembly.screw))
    assert same.status_code == 201
    assert len(assembly.marks()) == 2
    with SessionLocal() as db:
        actions = db.scalars(
            select(AuditLog.action).where(AuditLog.entity_id == uuid.UUID(first["id"]))
        ).all()
    assert actions == ["clash_exception.created"]


def test_marking_at_the_same_moment(assembly) -> None:
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: assembly.mark(), range(4)))
    assert {answer.status_code for answer in answers} == {201}
    assert len({answer.json()["id"] for answer in answers}) == 1
    assert len(assembly.marks()) == 1


def test_only_designers_and_reviewers_change_marks(assembly) -> None:
    assert assembly.mark(assembly.reader).status_code == 403
    mark = assembly.mark(assembly.reviewer).json()
    assert assembly.unmark(mark, assembly.reader).status_code == 403
    assert assembly.read(assembly.reader).json()["can_edit"] is False
    assert assembly.read(assembly.reviewer).json()["can_edit"] is True
    assert assembly.marks() == [mark]


def test_wrong_requests_are_refused(assembly, monkeypatch) -> None:
    for items in ((assembly.screw,), (assembly.screw,) * 3):
        assert assembly.mark(items=items).status_code == 422
    assert assembly.mark(items=(assembly.screw, uuid.uuid4())).status_code == 404
    assert assembly.mark(revision_id=uuid.uuid4()).status_code == 404
    refused = assembly.mark(revision_id=assembly.part)
    assert refused.status_code == 409
    assert "Only an assembly" in refused.json()["detail"]
    monkeypatch.setattr(clash_exceptions, "MAX_EXCEPTIONS", 1)
    assert assembly.mark().status_code == 201
    assert assembly.mark(items=(assembly.screw, assembly.screw)).status_code == 409


def test_restricted_items_stay_unknown(assembly) -> None:
    mark = assembly.mark().json()
    assembly.restrict(assembly.screw, assembly.designer_id)
    assert assembly.marks() == [mark]
    # Not even that there is a mark.
    assert assembly.marks(assembly.reviewer) == []
    refused = assembly.mark(assembly.reviewer)
    assert (refused.status_code, refused.json()["detail"]) == (404, "Item not found")
    assert assembly.unmark(mark, assembly.reviewer).status_code == 404
    # The assembly itself.
    assembly.restrict(assembly.box, assembly.designer_id)
    assert assembly.read(assembly.reviewer).status_code == 404
    assert assembly.mark(assembly.reviewer).status_code == 404
    assert assembly.marks() == [mark]


def test_marks_go_with_their_items(assembly) -> None:
    assembly.mark()
    with SessionLocal() as db:
        # An item that nothing uses any more.
        spare, _ = _node(db, owner=db.get(User, assembly.designer_id))
        db.commit()
        spare_id = spare.id
    assert assembly.mark(items=(spare_id, assembly.plate)).status_code == 201
    with SessionLocal() as db:
        purge_item_records(db, db.get_one(Item, spare_id))
        db.commit()
    [left] = assembly.marks()
    assert str(spare_id) not in left["item_ids"]


def test_the_database_keeps_one_order(assembly) -> None:
    low, high = sorted((assembly.screw, assembly.plate))
    with SessionLocal() as db:
        db.add(
            ClashException(
                assembly_item_id=assembly.box,
                first_item_id=high,
                second_item_id=low,
                created_by=assembly.designer_id,
            )
        )
        with pytest.raises(IntegrityError, match="ck_clash_exceptions_order"):
            db.flush()
