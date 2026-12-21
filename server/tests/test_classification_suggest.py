"""Classification suggestions (C3): rule-based class and values, model refinement, review queue."""

import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, PartClass, PartClassAttribute
from modelryx.services.classification import ClassTree
from modelryx.services.classification_suggest import (
    ClassCandidate,
    ItemFacts,
    Suggestion,
    confidence_of,
    refine_with_model,
    suggest_values,
    words_of,
)
from sqlalchemy import select
from test_classification import _attribute, _class, _item, _put, people, token  # noqa: F401

client = TestClient(app)


# --- rules without a database -----------------------------------------------------------


def _tree():
    fastener = PartClass(id=uuid.uuid4(), code="FAST", name="Fastener", is_active=True)
    screw = PartClass(
        id=uuid.uuid4(), code="SCREW", name="Screw", parent_id=fastener.id, is_active=True
    )

    def attribute(owner, key, data_type, **extra):
        return PartClassAttribute(
            id=uuid.uuid4(),
            class_id=owner.id,
            key=key,
            label=key.replace("_", " ").title(),
            data_type=data_type,
            **extra,
        )

    attributes = {
        fastener.id: [
            attribute(fastener, "material", "ENUM", allowed_values=["Steel", "Stainless steel"]),
            attribute(fastener, "mass", "NUMBER", unit="g"),
        ],
        screw.id: [
            attribute(screw, "thread", "ENUM", allowed_values=["M4", "M5", "M6"]),
            attribute(screw, "length", "NUMBER", unit="mm"),
            attribute(screw, "self_locking", "BOOLEAN"),
        ],
    }
    return ClassTree({fastener.id: fastener, screw.id: screw}, attributes), fastener, screw


def _facts(name, **extra):
    item = Item(id=uuid.uuid4(), part_number="P-1", name=name, part_type="PART")
    return ItemFacts(item=item, text=name, words=set(words_of(name)), **extra)


def test_words_split_metric_sizes_and_fold_plurals():
    assert words_of("Socket Screws M6x20") == ["socket", "screw", "m6", "20"]
    assert words_of("Washers, 2 boxes") == ["washer", "2", "box"]


def test_values_come_from_the_name_and_cad_metadata():
    tree, _, screw = _tree()
    facts = _facts("Hex screw M6x20", material="Stainless Steel 304", mass_kg=0.0045)
    values = {row.key: row for row in suggest_values(tree, screw.id, facts)}
    assert values["thread"].value == "M6"
    assert values["length"].value == 20
    assert values["mass"].value == 4.5  # kg converted to the attribute's grams
    # Both list values appear in the CAD material; the longer, more specific one wins.
    assert values["material"].value == "Stainless steel"
    assert "self_locking" not in values
    plain = {
        row.key: row.value
        for row in suggest_values(tree, screw.id, _facts("Screw", material="Steel"))
    }
    assert plain == {"material": "Steel"}


def test_labelled_numbers_and_unknown_list_values():
    tree, _, screw = _tree()
    values = {
        row.key: row.value for row in suggest_values(tree, screw.id, _facts("Screw M12 length 35"))
    }
    assert values == {"length": 35}  # M12 is not an allowed thread value


def test_confidence_needs_a_clear_winner():
    tree, fastener, screw = _tree()
    assert confidence_of([]) is None
    assert confidence_of([ClassCandidate(screw, 0.9), ClassCandidate(fastener, 0.4)]) == "high"
    assert confidence_of([ClassCandidate(screw, 0.9), ClassCandidate(fastener, 0.85)]) == "low"
    assert confidence_of([ClassCandidate(screw, 0.55)]) == "medium"


class FakeGateway:
    chat_enabled = True

    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.payload = None

    def structured_chat(self, *, system, payload, schema, schema_name):
        self.payload = payload
        if self.error:
            raise self.error
        return self.answer


def _rule_suggestion(tree, fastener, screw, facts):
    return Suggestion(
        item=facts.item,
        candidates=[ClassCandidate(fastener, 0.6), ClassCandidate(screw, 0.5)],
        class_id=fastener.id,
        confidence="low",
        values=[],
    )


def test_model_picks_among_candidates_and_its_values_are_validated():
    tree, fastener, screw = _tree()
    facts = _facts("Cap screw M5, 16 long, nylon patch", material="Steel")
    gateway = FakeGateway(
        {
            "class_code": "screw",
            "confidence": "high",
            "reason": "A cap screw is a screw",
            "values": [
                {"key": "length", "value": "16", "reason": "16 long"},
                {"key": "self_locking", "value": "true", "reason": "nylon patch"},
                {"key": "thread", "value": "M9", "reason": "made up"},
                {"key": "material", "value": "Stainless steel", "reason": "guess"},
                {"key": "unknown", "value": "x", "reason": "not an attribute"},
            ],
        }
    )
    result = refine_with_model(gateway, tree, facts, _rule_suggestion(tree, fastener, screw, facts))
    assert result.method == "model" and result.model_status == "used"
    assert result.class_id == screw.id and result.confidence == "high"
    values = {row.key: (row.value, row.source) for row in result.values}
    # Rules found M5 in the name and the CAD material; the model's values do not replace them.
    assert values["thread"][0] == "M5"
    assert values["material"] == ("Steel", 'CAD material "Steel"')
    assert values["length"] == (16, "16 long")
    assert values["self_locking"] == (True, "nylon patch")
    assert "unknown" not in values
    assert [row["code"] for row in gateway.payload["candidate_classes"]] == ["FAST", "SCREW"]


def test_model_failures_keep_the_rule_suggestion():
    tree, fastener, screw = _tree()
    facts = _facts("Screw")
    for gateway in (
        FakeGateway(error=RuntimeError("provider down")),
        FakeGateway({"class_code": "BOLT", "confidence": "high", "reason": "", "values": []}),
    ):
        result = refine_with_model(
            gateway, tree, facts, _rule_suggestion(tree, fastener, screw, facts)
        )
        assert result.model_status == "unavailable"
        assert result.method == "rules" and result.class_id == fastener.id


def test_model_may_say_no_class_fits():
    tree, fastener, screw = _tree()
    facts = _facts("Hydraulic hose")
    answer = {"class_code": None, "confidence": "low", "reason": "Not a fastener", "values": []}
    result = refine_with_model(
        FakeGateway(answer), tree, facts, _rule_suggestion(tree, fastener, screw, facts)
    )
    assert result.model_status == "used" and result.class_id is None and result.values == []


# --- API -------------------------------------------------------------------------------


def _named(token, name, description=None):  # noqa: F811
    item_id = _item(token)
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(item_id))
        item.name = name
        item.description = description
        db.commit()
    return item_id


@pytest.fixture
def tree(people, token):  # noqa: F811
    admin = people["administrator-only"]
    fastener = _class(admin, f"{token}.FAST", f"Fastener {token}")
    screw = _class(admin, f"{token}.SCREW", f"Screw {token}", fastener["id"])
    _attribute(admin, screw["id"], "thread", "ENUM", allowed_values=["M4", "M5", "M6"])
    _attribute(admin, screw["id"], "length", "NUMBER", unit="mm")
    plate = _class(admin, f"{token}.PLATE", f"Plate {token}")
    return fastener, screw, plate


def _suggest(headers, item_id, **body):
    return client.post(
        f"/api/v1/items/{item_id}/classification/suggest", headers=headers, json=body or None
    )


def test_suggests_the_named_class_and_values(people, tree, token):  # noqa: F811
    fastener, screw, _ = tree
    item_id = _named(token, f"Hex screw {token} M6x20")
    response = _suggest(people["designer"], item_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["class_id"] == screw["id"]
    assert [ref["name"] for ref in body["class_path"]] == [f"Fastener {token}", f"Screw {token}"]
    assert body["method"] == "rules"
    assert body["model_status"] in {"not_configured", "disabled"}
    assert {row["key"]: row["value"] for row in body["values"]} == {"thread": "M6", "length": 20}
    assert body["candidates"][0]["reasons"]
    assert _suggest(people["designer"], item_id, use_model=False).json()["model_status"] in {
        "not_configured",
        "disabled",
    }


def test_only_designers_ask_for_suggestions(people, tree, token):  # noqa: F811
    item_id = _named(token, f"Screw {token}")
    for role in ("reader", "reviewer", "administrator-only"):
        assert _suggest(people[role], item_id).status_code == 403, role
        response = client.get(
            "/api/v1/classification/suggestions", headers=people[role], params={"text": token}
        )
        assert response.status_code == 403, role
    assert _suggest(people["designer"], uuid.uuid4()).status_code == 404


def test_similarly_named_classified_items_vote(people, tree, token):  # noqa: F811
    _, _, plate = tree
    classified = _named(token, f"Mounting bracket {token} left")
    assert _put(people["designer"], classified, {"class_id": plate["id"]}).status_code == 200
    item_id = _named(token, f"Mounting bracket {token} right")
    body = _suggest(people["designer"], item_id).json()
    assert body["class_id"] == plate["id"]
    assert any("similarly named" in reason for reason in body["candidates"][0]["reasons"])


def test_unmatched_items_get_no_class(people, tree, token):  # noqa: F811
    item_id = _named(token, f"Zz{uuid.uuid4().hex[:6]} widget")
    body = _suggest(people["designer"], item_id).json()
    assert body["class_id"] is None and body["values"] == [] and body["confidence"] is None


def test_review_queue_lists_unclassified_items_and_accepting_is_audited(
    people,  # noqa: F811
    tree,
    token,  # noqa: F811
):
    _, screw, plate = tree
    designer = people["designer"]
    first = _named(token, f"Screw {token} M5x12")
    second = _named(token, f"Plate {token} 10 thick")
    done = _named(token, f"Plate {token} 12 thick")
    assert _put(designer, done, {"class_id": plate["id"]}).status_code == 200
    response = client.get(
        "/api/v1/classification/suggestions", headers=designer, params={"text": token}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    rows = {row["item_id"]: row for row in body["items"]}
    assert set(rows) == {first, second} and body["total"] == 2
    assert rows[first]["class_id"] == screw["id"]
    assert rows[first]["model_status"] == "not_configured"  # the queue never calls a model
    values = {row["key"]: row["value"] for row in rows[first]["values"]}
    assert values == {"thread": "M5", "length": 12}

    accepted = _put(
        designer,
        first,
        {"class_id": screw["id"], "attribute_values": values, "accepted_suggestion": "rules"},
    )
    assert accepted.status_code == 200, accepted.text
    with SessionLocal() as db:
        audit = db.scalar(
            select(AuditLog)
            .where(AuditLog.entity_id == uuid.UUID(first))
            .where(AuditLog.action == "classification.item.updated")
        )
        assert audit.details_json["accepted_suggestion"] == "rules"
    after = client.get(
        "/api/v1/classification/suggestions", headers=designer, params={"text": token}
    ).json()
    assert [row["item_id"] for row in after["items"]] == [second]
