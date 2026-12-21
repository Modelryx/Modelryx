"""Standard component library (C2): attribute search, facets, search class filter and the
assistant tool."""

import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.tools import EngineeringToolRegistry, StandardPartsArguments
from modelryx.core.db import SessionLocal
from modelryx.models import Item, Revision
from test_ai_feedback import identity
from test_classification import _attribute, _class, _item, _put, people, token  # noqa: F401

client = TestClient(app)


@pytest.fixture
def library(people, token):  # noqa: F811
    admin = people["administrator-only"]
    governor = people["administrator"]
    fastener = _class(admin, f"{token}.FAST", f"Fastener {token}")
    _attribute(admin, fastener["id"], "material", "TEXT")
    screw = _class(admin, f"{token}.SCREW", f"Screw {token}", fastener["id"])
    _attribute(admin, screw["id"], "thread", "ENUM", allowed_values=["M4", "M5", "M6"])
    _attribute(admin, screw["id"], "length", "NUMBER", unit="mm")
    _attribute(admin, screw["id"], "self_locking", "BOOLEAN")
    parts = {}
    for name, values, status in (
        ("m6x20", {"thread": "M6", "length": 20, "material": "Stainless steel"}, "PREFERRED"),
        ("m6x30", {"thread": "M6", "length": 30, "material": "Steel"}, "APPROVED"),
        ("m6x25-old", {"thread": "M6", "length": 25, "material": "Steel"}, "OBSOLETE"),
        ("m5x20", {"thread": "M5", "length": 20, "self_locking": True}, "PREFERRED"),
        ("m6x22-plain", {"thread": "M6", "length": 22}, None),
    ):
        item_id = _item(token)
        body = {"class_id": screw["id"], "attribute_values": values}
        if status:
            body["standard_status"] = status
        assert _put(governor, item_id, body).status_code == 200
        parts[name] = item_id
    return fastener, screw, parts


def _search(headers, **body):
    response = client.post("/api/v1/classification/library/search", headers=headers, json=body)
    return response


def _ids(response):
    assert response.status_code == 200, response.text
    return [row["item_id"] for row in response.json()["items"]]


def test_standard_parts_rank_preferred_first(people, library):  # noqa: F811
    fastener, _, parts = library
    found = _ids(_search(people["reader"], class_id=fastener["id"]))
    assert set(found) == {parts["m6x20"], parts["m6x30"], parts["m6x25-old"], parts["m5x20"]}
    assert found[-1] == parts["m6x25-old"]  # obsolete last
    assert set(found[:2]) == {parts["m6x20"], parts["m5x20"]}
    everything = _ids(_search(people["reader"], class_id=fastener["id"], standard_only=False))
    assert parts["m6x22-plain"] in everything and everything[-2] == parts["m6x22-plain"]


def test_attribute_filters(people, library):  # noqa: F811
    _, screw, parts = library
    reader = people["reader"]
    ranged = _search(
        reader,
        class_id=screw["id"],
        filters=[{"key": "thread", "equals": "m6"}, {"key": "Length", "min": 21, "max": 30}],
    )
    assert set(_ids(ranged)) == {parts["m6x30"], parts["m6x25-old"]}
    assert ranged.json()["applied"][-2:] == ["Thread in M6", "Length >= 21 and <= 30 mm"]
    assert _ids(
        _search(reader, class_id=screw["id"], filters=[{"key": "self_locking", "equals": True}])
    ) == [parts["m5x20"]]
    assert _ids(
        _search(reader, class_id=screw["id"], filters=[{"key": "material", "contains": "stain"}])
    ) == [parts["m6x20"]]
    assert set(
        _ids(_search(reader, class_id=screw["id"], standard_statuses=["APPROVED", "OBSOLETE"]))
    ) == {parts["m6x30"], parts["m6x25-old"]}


def test_facets_describe_the_class(people, library):  # noqa: F811
    _, screw, _ = library
    body = _search(
        people["reader"], class_id=screw["id"], filters=[{"key": "thread", "equals": "M5"}]
    )
    facets = body.json()["facets"]
    # Facets ignore attribute filters so other values stay selectable.
    assert facets["thread"]["counts"] == {"M6": 3, "M5": 1}
    assert facets["length"] == {"min": 20.0, "max": 30.0}
    assert facets["self_locking"]["counts"] == {"true": 1}
    assert [a["key"] for a in body.json()["attributes"]][0] == "material"


@pytest.mark.parametrize(
    "rule, message",
    [
        ({"key": "colour", "equals": "red"}, 'no attribute "colour"'),
        ({"key": "thread", "min": 4}, "not a number"),
        ({"key": "length"}, "Give a value, min or max"),
        ({"key": "thread", "equals": "M9"}, "must be one of"),
    ],
)
def test_bad_filters_are_explained(people, library, rule, message):  # noqa: F811
    _, screw, _ = library
    response = _search(people["reader"], class_id=screw["id"], filters=[rule])
    assert response.status_code == 422 and message in response.json()["detail"]


def test_filters_need_a_class(people, library):  # noqa: F811
    response = _search(people["reader"], filters=[{"key": "thread", "equals": "M6"}])
    assert response.status_code == 422


def test_library_hides_unreadable_items(people, library, token):  # noqa: F811
    _, screw, parts = library
    with SessionLocal() as db:
        item = db.get(Item, parts["m6x20"])
        revision = db.get(Revision, item.current_revision_id)
        revision.state = "PROCESSING"
        db.commit()
    reader = _ids(_search(people["reader"], class_id=screw["id"]))
    assert parts["m6x20"] not in reader
    admin = _ids(_search(people["administrator-only"], class_id=screw["id"]))
    assert parts["m6x20"] in admin


def test_engineering_search_classification_matches_classes(people, library, token):  # noqa: F811
    fastener, _, parts = library
    response = client.post(
        "/api/v1/search",
        headers=people["reader"],
        json={"filters": {"classification": f"fastener {token}".lower()}, "limit": 50},
    )
    assert response.status_code == 200, response.text
    found = {row["item_id"] for row in response.json()["results"]}
    assert set(parts.values()) <= found


def _tool(arguments):
    _, principal, _ = identity("reader")
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal)
        return registry.find_standard_parts(StandardPartsArguments(**arguments))


def test_assistant_tool_finds_standard_parts(library, token):  # noqa: F811
    _, _, parts = library
    result = _tool(
        {
            "class_name": f"screws {token}",
            "filters": [
                {"attribute": "thread", "equals": "M6"},
                {"attribute": "length", "max": 25},
            ],
        }
    )
    statuses = [row["standard_status"] for row in result.data["parts"]]
    assert statuses == ["PREFERRED", "OBSOLETE"]
    assert "Preferred" in result.summary and "Length 20 mm" in result.summary
    assert {ref.item_id for ref in result.references} == {
        uuid.UUID(parts["m6x20"]),
        uuid.UUID(parts["m6x25-old"]),
    }


def test_assistant_tool_lists_classes_when_unknown(library, token):  # noqa: F811
    result = _tool({"class_name": f"washer {token}"})
    assert result.data["found"] is False
    assert any(entry["code"] == f"{token}.SCREW" for entry in result.data["classes"])
    bad = _tool({"class_name": f"{token}.SCREW", "filters": [{"attribute": "colour", "equals": 1}]})
    assert bad.data["found"] is False and "colour" in bad.data["reason"]


def test_tool_is_registered_for_the_model(library):
    _, principal, _ = identity("reader")
    with SessionLocal() as db:
        names = {d.name for d in EngineeringToolRegistry(db, principal).definitions}
    assert "find_standard_parts" in names
