"""Part classification (C1): class tree, inherited attributes, item classes and standard status."""

import uuid

import pytest
from auth_helpers import AUTH  # noqa: F401 -- provisions the integration-test identity
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, ItemClassification, PartClass, Revision
from sqlalchemy import delete, select
from test_ai_feedback import identity

client = TestClient(app)


@pytest.fixture(scope="module")
def people():
    return {
        role: identity(role)[2]
        for role in ("administrator-only", "designer", "reviewer", "reader", "administrator")
    }


@pytest.fixture
def token():
    """A unique prefix so tests on the shared database do not collide; cleaned up after."""
    value = f"T{uuid.uuid4().hex[:8].upper()}"
    yield value
    with SessionLocal() as db:
        ids = list(db.scalars(select(PartClass.id).where(PartClass.code.like(f"{value}%"))))
        if ids:
            db.execute(delete(ItemClassification).where(ItemClassification.class_id.in_(ids)))
            # Children first: delete deepest classes until none remain.
            while ids:
                parents = set(db.scalars(select(PartClass.parent_id).where(PartClass.id.in_(ids))))
                leaves = [class_id for class_id in ids if class_id not in parents]
                db.execute(delete(PartClass).where(PartClass.id.in_(leaves)))
                ids = [class_id for class_id in ids if class_id not in leaves]
            db.commit()


def _class(headers, code, name, parent=None, **extra):
    response = client.post(
        "/api/v1/classification/classes",
        headers=headers,
        json={"code": code, "name": name, "parent_id": parent, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _attribute(headers, class_id, key, data_type, **extra):
    response = client.post(
        f"/api/v1/classification/classes/{class_id}/attributes",
        headers=headers,
        json={"key": key, "label": key.replace("_", " ").title(), "data_type": data_type, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _item(token):
    """A READY item every signed-in user can read."""
    with SessionLocal() as db:
        owner = db.scalar(select(Item.created_by).limit(1))
        if owner is None:
            from modelryx.models import User

            owner = db.scalar(select(User.id).limit(1))
        item = Item(
            part_number=f"{token}-{uuid.uuid4().hex[:6]}", name="Socket screw", created_by=owner
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system="STEP",
            native_format="STEP",
            metadata_json={},
            search_text="socket screw",
            state="READY",
            created_by=owner,
        )
        db.add(revision)
        db.flush()
        item.current_revision_id = revision.id
        db.commit()
        return str(item.id)


@pytest.fixture
def screws(people, token):
    admin = people["administrator-only"]
    fastener = _class(admin, f"{token}.FAST", "Fastener")
    _attribute(admin, fastener["id"], "material", "TEXT", required=True)
    screw = _class(admin, f"{token}.SCREW", "Screw", fastener["id"])
    _attribute(
        admin,
        screw["id"],
        "thread",
        "ENUM",
        allowed_values=["M4", "M5", "M6"],
        required=True,
    )
    _attribute(admin, screw["id"], "length", "NUMBER", unit="mm", required=True)
    _attribute(admin, screw["id"], "self_locking", "BOOLEAN")
    return fastener, screw


def _put(headers, item_id, body):
    return client.put(f"/api/v1/items/{item_id}/classification", headers=headers, json=body)


def test_tree_lists_inherited_attributes_in_order(people, screws, token):
    fastener, screw = screws
    rows = client.get("/api/v1/classification/classes", headers=people["reader"]).json()
    ours = [row for row in rows if row["code"].startswith(token)]
    assert [row["code"] for row in ours] == [f"{token}.FAST", f"{token}.SCREW"]
    child = ours[1]
    assert [ref["name"] for ref in child["path"]] == ["Fastener", "Screw"]
    assert [a["key"] for a in child["inherited_attributes"]] == ["material"]
    assert {a["key"] for a in child["attributes"]} == {"thread", "length", "self_locking"}
    assert child["effectively_active"] is True


def test_only_administrators_change_the_tree(people, token):
    for role in ("designer", "reviewer", "reader"):
        response = client.post(
            "/api/v1/classification/classes",
            headers=people[role],
            json={"code": f"{token}.X", "name": "X"},
        )
        assert response.status_code == 403, role


def test_codes_are_unique_and_normalized(people, token):
    admin = people["administrator-only"]
    created = _class(admin, f"{token.lower()}.bearing", "Bearing")
    assert created["code"] == f"{token}.BEARING"
    again = client.post(
        "/api/v1/classification/classes",
        headers=admin,
        json={"code": f"{token}.BEARING", "name": "Other"},
    )
    assert again.status_code == 409
    bad = client.post(
        "/api/v1/classification/classes", headers=admin, json={"code": "-x y", "name": "Bad"}
    )
    assert bad.status_code == 422


def test_attribute_keys_cannot_repeat_along_a_path(people, screws):
    fastener, screw = screws
    admin = people["administrator-only"]
    # Inherited from the parent.
    response = client.post(
        f"/api/v1/classification/classes/{screw['id']}/attributes",
        headers=admin,
        json={"key": "material", "label": "Material", "data_type": "TEXT"},
    )
    assert response.status_code == 409
    # Already defined on a subclass.
    response = client.post(
        f"/api/v1/classification/classes/{fastener['id']}/attributes",
        headers=admin,
        json={"key": "thread", "label": "Thread", "data_type": "TEXT"},
    )
    assert response.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"key": "grade", "label": "Grade", "data_type": "ENUM"},
        {"key": "grade", "label": "Grade", "data_type": "ENUM", "allowed_values": ["8.8", "8.8"]},
        {"key": "grade", "label": "Grade", "data_type": "TEXT", "allowed_values": ["a"]},
        {"key": "grade", "label": "Grade", "data_type": "TEXT", "unit": "mm"},
        {"key": "Grade!", "label": "Grade", "data_type": "TEXT"},
    ],
)
def test_attribute_definitions_are_checked(people, screws, body):
    _, screw = screws
    response = client.post(
        f"/api/v1/classification/classes/{screw['id']}/attributes",
        headers=people["administrator-only"],
        json=body,
    )
    assert response.status_code == 422, response.text


def test_designer_classifies_with_checked_values(people, screws, token):
    _, screw = screws
    item_id = _item(token)
    response = _put(
        people["designer"],
        item_id,
        {
            "class_id": screw["id"],
            "attribute_values": {"material": " Stainless  steel ", "thread": "m6", "length": "20"},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["attribute_values"] == {"material": "Stainless steel", "thread": "M6", "length": 20}
    assert body["missing_required"] == []
    assert body["standard_status"] is None
    assert [a["key"] for a in body["attributes"]][0] == "material"
    assert body["can_edit"] is True and body["can_set_status"] is False

    read = client.get(f"/api/v1/items/{item_id}/classification", headers=people["reader"])
    assert read.status_code == 200
    assert read.json()["class_path"][-1]["name"] == "Screw"
    assert read.json()["can_edit"] is False

    item = client.get(f"/api/v1/items/{item_id}", headers=people["reader"]).json()
    assert item["class_name"] == "Screw" and item["class_id"] == screw["id"]

    with SessionLocal() as db:
        audit = db.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == uuid.UUID(item_id),
                AuditLog.action == "classification.item.updated",
            )
        )
        assert audit is not None
        assert audit.details_json["after"]["attribute_values"]["thread"] == "M6"


@pytest.mark.parametrize(
    "values, message",
    [
        ({"thread": "M8"}, "Thread must be one of"),
        ({"length": "long"}, "Length must be a number"),
        ({"self_locking": "yes"}, "Self Locking must be true or false"),
        ({"colour": "red"}, 'no attribute "colour"'),
    ],
)
def test_bad_values_are_rejected(people, screws, token, values, message):
    _, screw = screws
    response = _put(
        people["designer"], _item(token), {"class_id": screw["id"], "attribute_values": values}
    )
    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_partial_values_report_missing_required(people, screws, token):
    _, screw = screws
    response = _put(
        people["designer"],
        _item(token),
        {"class_id": screw["id"], "attribute_values": {"thread": "M5", "length": None}},
    )
    assert response.status_code == 200
    assert response.json()["missing_required"] == ["material", "length"]


def test_standard_status_is_governed(people, screws, token):
    _, screw = screws
    item_id = _item(token)
    complete = {"material": "Steel", "thread": "M4", "length": 12}
    denied = _put(
        people["designer"],
        item_id,
        {"class_id": screw["id"], "attribute_values": complete, "standard_status": "PREFERRED"},
    )
    assert denied.status_code == 403

    assert (
        _put(
            people["designer"], item_id, {"class_id": screw["id"], "attribute_values": complete}
        ).status_code
        == 200
    )
    # A reviewer sets the status without being a designer; values are resent unchanged.
    reviewed = _put(
        people["reviewer"],
        item_id,
        {"class_id": screw["id"], "attribute_values": complete, "standard_status": "PREFERRED"},
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["standard_status"] == "PREFERRED"

    # Omitting the status keeps it; once standard, designers cannot change the part.
    changed = _put(
        people["designer"],
        item_id,
        {"class_id": screw["id"], "attribute_values": {**complete, "length": 16}},
    )
    assert changed.status_code == 403
    assert "standard part" in changed.json()["detail"]
    removed = client.delete(f"/api/v1/items/{item_id}/classification", headers=people["designer"])
    assert removed.status_code == 403

    # A legacy administrator holds all three roles and may change it.
    allowed = _put(
        people["administrator"],
        item_id,
        {"class_id": screw["id"], "attribute_values": {**complete, "length": 16}},
    )
    assert allowed.status_code == 200
    assert allowed.json()["standard_status"] == "PREFERRED"


def test_recommended_parts_need_required_values(people, screws, token):
    _, screw = screws
    response = _put(
        people["administrator"],
        _item(token),
        {
            "class_id": screw["id"],
            "attribute_values": {"thread": "M4"},
            "standard_status": "APPROVED",
        },
    )
    assert response.status_code == 422
    assert "Material, Length" in response.json()["detail"]
    restricted = _put(
        people["administrator"],
        _item(token),
        {
            "class_id": screw["id"],
            "attribute_values": {"thread": "M4"},
            "standard_status": "RESTRICTED",
        },
    )
    assert restricted.status_code == 200


def test_retired_class_takes_no_new_items(people, screws, token):
    fastener, screw = screws
    admin = people["administrator-only"]
    item_id = _item(token)
    assert _put(people["designer"], item_id, {"class_id": screw["id"]}).status_code == 200
    retired = client.patch(
        f"/api/v1/classification/classes/{fastener['id']}",
        headers=admin,
        json={"is_active": False},
    )
    assert retired.status_code == 200
    child = client.get(f"/api/v1/classification/classes/{screw['id']}", headers=admin).json()
    assert child["is_active"] is True and child["effectively_active"] is False
    # Existing items keep their class and can still be edited.
    assert (
        _put(
            people["designer"],
            item_id,
            {"class_id": screw["id"], "attribute_values": {"length": 5}},
        ).status_code
        == 200
    )
    new = _put(people["designer"], _item(token), {"class_id": screw["id"]})
    assert new.status_code == 422 and "retired" in new.json()["detail"]


def test_classes_in_use_cannot_be_deleted(people, screws, token):
    fastener, screw = screws
    admin = people["administrator-only"]
    assert (
        client.delete(f"/api/v1/classification/classes/{fastener['id']}", headers=admin).status_code
        == 409
    )
    item_id = _item(token)
    _put(people["designer"], item_id, {"class_id": screw["id"]})
    in_use = client.delete(f"/api/v1/classification/classes/{screw['id']}", headers=admin)
    assert in_use.status_code == 409
    assert (
        client.delete(
            f"/api/v1/items/{item_id}/classification", headers=people["designer"]
        ).status_code
        == 204
    )
    assert (
        client.delete(f"/api/v1/classification/classes/{screw['id']}", headers=admin).status_code
        == 204
    )


def test_attributes_in_use_are_protected(people, screws, token):
    fastener, screw = screws
    admin = people["administrator-only"]
    classes = client.get(f"/api/v1/classification/classes/{screw['id']}", headers=admin).json()
    by_key = {a["key"]: a for a in classes["attributes"] + classes["inherited_attributes"]}
    _put(
        people["designer"],
        _item(token),
        {"class_id": screw["id"], "attribute_values": {"thread": "M5", "material": "Brass"}},
    )
    # Inherited attribute used by an item of a subclass.
    material = by_key["material"]
    assert (
        client.delete(
            f"/api/v1/classification/attributes/{material['id']}", headers=admin
        ).status_code
        == 409
    )
    thread = by_key["thread"]
    dropped = client.patch(
        f"/api/v1/classification/attributes/{thread['id']}",
        headers=admin,
        json={"allowed_values": ["M4", "M6"]},
    )
    assert dropped.status_code == 409 and "M5" in dropped.json()["detail"]
    added = client.patch(
        f"/api/v1/classification/attributes/{thread['id']}",
        headers=admin,
        json={"allowed_values": ["M4", "M5", "M6", "M8"], "label": "Thread size"},
    )
    assert added.status_code == 200 and added.json()["allowed_values"][-1] == "M8"
    retyped = client.patch(
        f"/api/v1/classification/attributes/{thread['id']}",
        headers=admin,
        json={"data_type": "TEXT"},
    )
    assert retyped.status_code == 409
    unused = by_key["self_locking"]
    assert (
        client.patch(
            f"/api/v1/classification/attributes/{unused['id']}",
            headers=admin,
            json={"data_type": "INTEGER", "unit": "pcs"},
        ).json()["unit"]
        == "pcs"
    )
    assert (
        client.delete(
            f"/api/v1/classification/attributes/{unused['id']}", headers=admin
        ).status_code
        == 204
    )


def test_item_list_filters_by_class_subtree_and_status(people, screws, token):
    fastener, screw = screws
    plain, standard, other = _item(token), _item(token), _item(token)
    _put(people["designer"], plain, {"class_id": screw["id"]})
    _put(
        people["administrator"],
        standard,
        {
            "class_id": screw["id"],
            "attribute_values": {"material": "Steel", "thread": "M6", "length": 30},
            "standard_status": "PREFERRED",
        },
    )

    def ids(**params):
        response = client.get(
            "/api/v1/items", headers=people["reader"], params={"limit": 100, **params}
        )
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()["items"]}

    assert ids(class_id=fastener["id"]) == {plain, standard}
    assert ids(class_id=fastener["id"], standard_statuses=["PREFERRED"]) == {standard}
    assert ids(class_id=fastener["id"], standard_statuses=["NONE"]) == {plain}
    found = ids(standard_statuses=["NONE"], item_number_regex=f"^{token}")
    assert other in found and standard not in found
    rows = client.get(
        "/api/v1/items",
        headers=people["reader"],
        params={"class_id": fastener["id"], "standard_statuses": ["PREFERRED"]},
    ).json()["items"]
    assert rows[0]["standard_status"] == "PREFERRED" and rows[0]["class_name"] == "Screw"
    bad = client.get(
        "/api/v1/items", headers=people["reader"], params={"standard_statuses": ["GOLD"]}
    )
    assert bad.status_code == 422


def test_unclassified_item_reads_empty(people, token):
    item_id = _item(token)
    body = client.get(f"/api/v1/items/{item_id}/classification", headers=people["designer"]).json()
    assert body["class_id"] is None and body["attributes"] == [] and body["can_edit"] is True
