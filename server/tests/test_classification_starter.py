"""ISO/DIN starter class tree: load once, add only what is missing, admins only."""

import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, ItemClassification, PartClass, PartClassAttribute
from modelryx.services.classification_starter import STARTER_TREE
from modelryx.services.classification_suggest import name_alternatives
from sqlalchemy import delete, select
from test_classification import _item, people  # noqa: F401

client = TestClient(app)
CODES = [code for code, *_ in STARTER_TREE]


def _remove_starter_classes():
    with SessionLocal() as db:
        ids = list(db.scalars(select(PartClass.id).where(PartClass.code.in_(CODES))))
        if ids:
            db.execute(delete(ItemClassification).where(ItemClassification.class_id.in_(ids)))
        while ids:
            parents = set(db.scalars(select(PartClass.parent_id).where(PartClass.id.in_(ids))))
            leaves = [class_id for class_id in ids if class_id not in parents]
            db.execute(delete(PartClass).where(PartClass.id.in_(leaves)))
            ids = [class_id for class_id in ids if class_id not in leaves]
        db.commit()


@pytest.fixture
def clean():
    _remove_starter_classes()
    yield
    _remove_starter_classes()


def _load(headers):
    return client.post("/api/v1/classification/starter-tree", headers=headers)


def test_the_starter_tree_is_well_formed():
    codes = set()
    for code, parent, name, _, attributes in STARTER_TREE:
        assert code not in codes and (parent is None or parent in codes)
        assert len(name) <= 120
        codes.add(code)
        assert len({spec["key"] for spec in attributes}) == len(attributes)
    assert name_alternatives("Socket head cap screw (ISO 4762 / DIN 912)") == [
        "Socket head cap screw",
        "ISO 4762",
        "DIN 912",
    ]
    assert name_alternatives("Screws") == ["Screws"]


def test_only_administrators_load_it(people, clean):  # noqa: F811
    for role in ("designer", "reviewer", "reader"):
        assert _load(people[role]).status_code == 403, role


def test_loading_adds_only_what_is_missing(people, clean):  # noqa: F811
    admin = people["administrator-only"]
    # An organization's own class with a starter code is kept as it is (its five starter
    # attributes are not added, so 20 of the 25 are created).
    own = client.post(
        "/api/v1/classification/classes",
        headers=admin,
        json={"code": "BEAR", "name": "Our bearings"},
    )
    assert own.status_code == 201, own.text
    first = _load(admin)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["kept_classes"] == ["BEAR"]
    assert set(body["created_classes"]) == set(CODES) - {"BEAR"}
    assert body["created_attributes"] == 20 and body["skipped_attributes"] == []
    with SessionLocal() as db:
        bear = db.scalar(select(PartClass).where(PartClass.code == "BEAR"))
        assert bear.name == "Our bearings"
        assert not db.scalars(
            select(PartClassAttribute).where(PartClassAttribute.class_id == bear.id)
        ).all()
        ball = db.scalar(select(PartClass).where(PartClass.code == "BEAR.BALL"))
        assert ball.parent_id == bear.id
        audit = db.scalar(
            select(AuditLog)
            .where(AuditLog.action == "classification.starter_tree.loaded")
            .order_by(AuditLog.occurred_at.desc())
        )
        assert "FAST.SCREW.ISO4762" in audit.details_json["created_classes"]
    again = _load(admin).json()
    assert again["created_classes"] == [] and again["created_attributes"] == 0
    assert set(again["kept_classes"]) == set(CODES)

    rows = client.get("/api/v1/classification/classes", headers=people["reader"]).json()
    shcs = next(row for row in rows if row["code"] == "FAST.SCREW.ISO4762")
    assert [a["key"] for a in shcs["inherited_attributes"]] == [
        "material",
        "surface",
        "thread",
        "length",
        "property_class",
    ]


def test_suggestions_recognize_standard_numbers(people, clean):  # noqa: F811
    assert _load(people["administrator-only"]).status_code == 200
    token = f"T{uuid.uuid4().hex[:8].upper()}"
    item_id = _item(token)
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(item_id)).name = "ISO 4762 M6x20"
        db.commit()
    response = client.post(
        f"/api/v1/items/{item_id}/classification/suggest", headers=people["designer"]
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["class_path"][-1]["code"] == "FAST.SCREW.ISO4762"
    assert {row["key"]: row["value"] for row in body["values"]} == {"thread": "M6", "length": 20}
