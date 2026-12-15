"""Proactive revision insights after upload (L3)."""

import uuid

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.insights import revision_insights
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.suggestions import CATALOG
from modelryx.assistant.tools import EngineeringToolRegistry, RevisionArguments
from modelryx.core.auth import Principal, principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import (
    DuplicateCandidate,
    DuplicateCheck,
    DuplicateFeedback,
    Item,
    MetadataExtraction,
    Revision,
    User,
)
from sqlalchemy import select, update
from test_shape_similarity import _owner, _part

client = TestClient(app)


def _material(db, revision: Revision, material: str | None) -> None:
    db.get(MetadataExtraction, revision.current_metadata_extraction_id).material = material


def _fixture(*, own_holes=3, own_material="Steel", peers=4, peer_material="Aluminum 6061"):
    """A plate and ``peers`` near-identical plates with 4 holes."""
    with SessionLocal() as db:
        # Earlier shape fixtures would join the similar-part peers; archive them.
        db.execute(update(Item).where(Item.part_number.like("SHAPE-%")).values(status="ARCHIVED"))
        owner = _owner(db)
        item, revision = _part(db, owner, (300, 150, 12), holes=own_holes, name="New plate")
        _material(db, revision, own_material)
        others = []
        for index in range(peers):
            peer_item, peer_revision = _part(
                db, owner, (300 + index, 150, 12), holes=4, name=f"Plate {index}"
            )
            _material(db, peer_revision, peer_material)
            others.append((str(peer_item.id), str(peer_revision.id)))
        db.commit()
        return (str(item.id), str(revision.id)), others


def _report(ids, principal=None):
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(ids[0]))
        revision = db.get(Revision, uuid.UUID(ids[1]))
        principal = principal or principal_for_user(_owner(db))
        return revision_insights(db, principal, item, revision).data()


def _codes(data):
    return [insight["code"] for insight in data["insights"]]


def test_feature_and_material_mismatch_against_similar_parts() -> None:
    ids, peers = _fixture()
    data = _report(ids)
    assert data["checks"]["similar_parts"] == "checked"
    holes = next(i for i in data["insights"] if i["code"] == "FEATURE_MISMATCH")
    assert (
        "4 of 4 parts with a similar shape and size have 4 hole(s); this one has 3"
        in (holes["message"])
    )
    assert {row["revision_id"] for row in holes["related"]} == {rid for _, rid in peers}
    material = next(i for i in data["insights"] if i["code"] == "MATERIAL_MISMATCH")
    assert "made of Aluminum 6061; this one is Steel" in material["message"]


def test_matching_parts_and_too_few_peers_raise_nothing() -> None:
    ids, _ = _fixture(own_holes=4, own_material="aluminum 6061")
    assert _codes(_report(ids)) == []
    few, _ = _fixture(peers=2)
    data = _report(few)
    assert data["checks"]["similar_parts"] == "too_few_similar_parts"
    assert "FEATURE_MISMATCH" not in _codes(data)


def test_missing_material_is_flagged_for_parts() -> None:
    ids, _ = _fixture(own_material=None, own_holes=4)
    data = _report(ids)
    assert "MISSING_MATERIAL" in _codes(data)
    assert data["insights"][0]["severity"] == "warning"


def _duplicate_check(ids, candidate_ids, classification="likely_duplicate"):
    with SessionLocal() as db:
        owner = _owner(db)
        check = DuplicateCheck(
            source_revision_id=uuid.UUID(ids[1]),
            status="COMPLETED",
            algorithm_version="test",
            created_by=owner.id,
        )
        db.add(check)
        db.flush()
        candidate = DuplicateCandidate(
            duplicate_check_id=check.id,
            candidate_revision_id=uuid.UUID(candidate_ids[1]),
            classification=classification,
            score_breakdown_json={"combined": 0.93},
            reasons_json=["same bounding box"],
            differences_json=[],
            recommended_action="review_existing",
        )
        db.add(candidate)
        db.commit()
        return check.id, candidate.id


def test_likely_duplicate_until_a_decision_is_recorded() -> None:
    ids, peers = _fixture(own_holes=4, own_material="Aluminum 6061")
    check_id, candidate_id = _duplicate_check(ids, peers[0])
    data = _report(ids)
    duplicate = data["insights"][0]
    assert duplicate["code"] == "LIKELY_DUPLICATE"
    assert "a likely duplicate, 93% similar" in duplicate["message"]
    assert duplicate["related"][0]["revision_id"] == peers[0][1]

    # A reader who cannot see the candidate is not told about it.
    with SessionLocal() as db:
        other = db.scalar(select(User).where(User.external_subject == "shape-other-user"))
        if other is None:
            other = User(external_subject="shape-other-user", display_name="Other Designer")
            db.add(other)
            db.flush()
        db.execute(
            update(Revision).where(Revision.id == uuid.UUID(peers[0][1])).values(state="PROCESSING")
        )
        db.execute(
            update(Item).where(Item.id == uuid.UUID(peers[0][0])).values(created_by=other.id)
        )
        db.commit()
    reader = Principal("local-development-user", "Local Engineer", ("reader",))
    assert "LIKELY_DUPLICATE" not in _codes(_report(ids, reader))

    with SessionLocal() as db:
        db.add(
            DuplicateFeedback(
                duplicate_check_id=check_id,
                candidate_id=candidate_id,
                user_decision="NOT_DUPLICATE",
                decided_by=_owner(db).id,
            )
        )
        db.commit()
    data = _report(ids)
    assert data["checks"]["duplicates"] == "reviewed"
    assert "LIKELY_DUPLICATE" not in _codes(data)


def test_assistant_api_and_tool_share_the_insights() -> None:
    ids, peers = _fixture()
    context = AssistantContext.model_validate({"item": {"item_id": ids[0], "revision_id": ids[1]}})
    for question in (
        "Anything unusual about this part?",
        "Any insights for this revision?",
        "Does this part look right?",
    ):
        assert classify_intent(question, context) == "REVISION_INSIGHTS", question
    assert any(phrasing.text == "Anything unusual about this part?" for phrasing in CATALOG)

    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": "Anything unusual about this part?",
            "context": {"item": {"item_id": ids[0], "revision_id": ids[1]}},
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["intent"] == "REVISION_INSIGHTS"
    assert "Hole count differs from similar parts" in body["answer"]
    assert {ref["revision_id"] for ref in body["references"]} >= {peers[0][1]}

    api = client.get(f"/api/v1/ai/items/{ids[0]}/revisions/{ids[1]}/insights", headers=AUTH)
    assert api.status_code == 200, api.text
    assert {"FEATURE_MISMATCH", "MATERIAL_MISMATCH"} <= set(_codes(api.json()))
    missing = client.get(
        f"/api/v1/ai/items/{ids[0]}/revisions/{uuid.uuid4()}/insights", headers=AUTH
    )
    assert missing.status_code == 404

    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal_for_user(_owner(db)))
        names = [tool.name for tool in registry.definitions]
        assert names.index("get_revision_insights") < names.index("find_similar_shapes")
        result = registry.get_revision_insights(
            RevisionArguments(item_id=ids[0], revision_id=ids[1])
        )
    assert result.references[0].revision_id == uuid.UUID(ids[1])
    assert len(result.versions) == len(result.references)
    assert "FEATURE_MISMATCH" in _codes(result.data)
