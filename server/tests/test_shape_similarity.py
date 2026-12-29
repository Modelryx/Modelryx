"""Shape similarity from recorded CAD geometry (L2)."""

import uuid
from datetime import UTC, datetime

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.shape_similarity import compare, find_similar_shapes, signature_for
from modelryx.assistant.suggestions import CATALOG
from modelryx.assistant.tools import EngineeringToolRegistry, ShapeSearchArguments
from modelryx.core.auth import Principal, principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import Item, MetadataExtraction, Revision, RevisionContentSnapshot, User
from sqlalchemy import select, update

client = TestClient(app)
QUESTION = "Find parts with a similar shape"
FEATURES = ("hole", "fillet", "chamfer", "pocket", "thread", "pattern", "extrusion", "revolution")


def _owner(db) -> User:
    return db.scalar(select(User).where(User.external_subject == "local-development-user"))


def _part(
    db,
    owner: User,
    dims: tuple[float, float, float],
    *,
    fill: float = 0.9,
    faces: int = 30,
    holes: int = 4,
    geometry: str = "complete",
    features: str = "complete",
    state: str = "READY",
    part_type: str = "PART",
    name: str = "Shape fixture",
) -> tuple[Item, Revision]:
    item = Item(
        part_number=f"SHAPE-{uuid.uuid4().hex[:10]}",
        name=name,
        part_type=part_type,
        created_by=owner.id,
    )
    db.add(item)
    db.flush()
    revision = Revision(
        part_id=item.id,
        revision_code="A",
        cad_system="FreeCAD",
        native_format="FCStd",
        metadata_json={},
        state=state,
        metadata_status="READY",
        created_by=owner.id,
    )
    db.add(revision)
    db.flush()
    item.current_revision_id = revision.id
    snapshot = RevisionContentSnapshot(
        revision_id=revision.id, sequence=1, commit_id=uuid.uuid4(), created_by=owner.id
    )
    db.add(snapshot)
    db.flush()
    x, y, z = dims
    shortest, middle, longest = sorted(dims)
    counts = {f"{name}_count": 0 for name in FEATURES}
    counts["hole_count"] = holes
    extraction = MetadataExtraction(
        revision_id=revision.id,
        snapshot_id=snapshot.id,
        schema_version="2.0",
        worker_type="test",
        worker_version="1",
        source_system="FreeCAD",
        status="READY",
        extracted_at=datetime.now(UTC),
        metadata_json={
            "quality": {
                "sections": {"geometry": {"status": geometry}, "features": {"status": features}}
            }
        },
        derived_json={},
        kind=part_type,
        bbox_x_mm=x,
        bbox_y_mm=y,
        bbox_z_mm=z,
        bbox_min_mm=shortest,
        bbox_mid_mm=middle,
        bbox_max_mm=longest,
        volume_mm3=x * y * z * fill,
        surface_area_mm2=2 * (x * y + y * z + x * z),
        face_count=faces,
        **counts,
    )
    db.add(extraction)
    db.flush()
    revision.current_metadata_extraction_id = extraction.id
    return item, revision


def _fixture() -> dict:
    with SessionLocal() as db:
        # Archive earlier fixtures so identical plates from other tests do not crowd the
        # top results; archived items are never candidates.
        db.execute(
            update(Item).where(Item.part_number.like("SHAPE-%")).values(status="ARCHIVED")
        )
        owner = _owner(db)
        source = _part(db, owner, (200, 100, 10), name="Mounting plate")
        scaled = _part(db, owner, (400, 200, 20), name="Large mounting plate")
        near = _part(db, owner, (210, 100, 11), fill=0.85, holes=3, name="Plate variant")
        hollow = _part(db, owner, (200, 100, 10), fill=0.35, faces=400, holes=0, name="Frame")
        cube = _part(db, owner, (50, 50, 50), name="Block")
        other = db.scalar(select(User).where(User.external_subject == "shape-other-user"))
        if other is None:
            other = User(external_subject="shape-other-user", display_name="Other Designer")
            db.add(other)
            db.flush()
        hidden = _part(db, other, (200, 100, 10), state="PROCESSING", name="Unreleased plate")
        db.commit()
        return {
            name: (str(item.id), str(revision.id))
            for name, (item, revision) in {
                "source": source,
                "scaled": scaled,
                "near": near,
                "hollow": hollow,
                "cube": cube,
                "hidden": hidden,
            }.items()
        }


def _search(ids, *, principal=None, **options):
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(ids[0]))
        revision = db.get(Revision, uuid.UUID(ids[1]))
        principal = principal or principal_for_user(_owner(db))
        search = find_similar_shapes(db, principal, item, revision, limit=20, **options)
        return search.data(), [str(match.revision.id) for match in search.matches]


def test_shape_score_is_scale_free_and_penalizes_different_form() -> None:
    with SessionLocal() as db:
        owner = _owner(db)
        signatures = {}
        for name, dims, fill in (
            ("plate", (200, 100, 10), 0.9),
            ("scaled", (400, 200, 20), 0.9),
            ("cube", (50, 50, 50), 0.9),
        ):
            _, revision = _part(db, owner, dims, fill=fill)
            extraction = db.get(MetadataExtraction, revision.current_metadata_extraction_id)
            signatures[name], reason = signature_for(extraction, revision.id)
            assert reason is None
        db.rollback()
    same, _ = compare(signatures["plate"], signatures["scaled"])
    different, parts = compare(signatures["plate"], signatures["cube"])
    assert same > 0.98
    assert different < same and parts["proportions"] < 0.6


def test_similar_shapes_rank_readable_parts_and_skip_other_forms() -> None:
    ids = _fixture()
    data, matches = _search(ids["source"])
    assert data["signature"]["longest_edge_mm"] == 200
    assert ids["scaled"][1] in matches and ids["near"][1] in matches
    assert ids["cube"][1] not in matches
    assert ids["source"][1] not in matches
    if ids["hollow"][1] in matches:
        assert matches.index(ids["scaled"][1]) < matches.index(ids["hollow"][1])
    scaled = next(row for row in data["matches"] if row["revision_id"] == ids["scaled"][1])
    assert scaled["size_ratio"] == 2.0
    assert set(scaled["components"]) == {
        "proportions",
        "fill",
        "compactness",
        "complexity",
        "features",
    }


def test_similar_size_keeps_only_parts_within_a_quarter() -> None:
    ids = _fixture()
    data, matches = _search(ids["source"], similar_size=True)
    assert data["similar_size"] is True
    assert ids["near"][1] in matches
    assert ids["scaled"][1] not in matches


def test_reader_does_not_see_unreadable_candidates() -> None:
    ids = _fixture()
    reader = Principal("local-development-user", "Local Engineer", ("reader",))
    _, matches = _search(ids["source"], principal=reader)
    assert ids["hidden"][1] not in matches


def test_parts_without_usable_geometry_explain_why() -> None:
    with SessionLocal() as db:
        owner = _owner(db)
        incomplete = _part(db, owner, (10, 10, 10), geometry="partial")
        assembly = _part(db, owner, (10, 10, 10), part_type="ASSEMBLY")
        db.commit()
        ids = {
            "incomplete": (str(incomplete[0].id), str(incomplete[1].id)),
            "assembly": (str(assembly[0].id), str(assembly[1].id)),
        }
    data, matches = _search(ids["incomplete"])
    assert matches == [] and data["unavailable_reason"] == "its recorded geometry is incomplete"
    data, _ = _search(ids["assembly"])
    assert data["unavailable_reason"] == "shape similarity compares parts, not assemblies"


def test_assistant_answers_shape_questions_without_a_provider() -> None:
    ids = _fixture()
    item_id, revision_id = ids["source"]
    context = {"item": {"item_id": item_id, "revision_id": revision_id}}
    parsed = AssistantContext.model_validate(context)
    assert classify_intent(QUESTION, parsed) == "SIMILAR_SHAPE_SEARCH"
    assert classify_intent("Which parts look like this?", parsed) == "SIMILAR_SHAPE_SEARCH"
    assert classify_intent("Find similar parts", parsed) == "SIMILAR_PART_SEARCH"
    assert any(phrasing.text == QUESTION for phrasing in CATALOG)

    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={"message": "Find parts with the same shape and similar size", "context": context},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["intent"] == "SIMILAR_SHAPE_SEARCH"
    assert "of a similar size" in body["answer"] and "Plate variant" in body["answer"]
    assert "Large mounting plate" not in body["answer"]
    assert "not mean the parts are interchangeable" in body["answer"]
    assert {ref["revision_id"] for ref in body["references"]} >= {ids["near"][1]}


def test_shape_tool_returns_structured_evidence() -> None:
    ids = _fixture()
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal_for_user(_owner(db)))
        assert "find_similar_shapes" in {tool.name for tool in registry.definitions}
        result = registry.find_similar_shapes(
            ShapeSearchArguments(item_id=ids["source"][0], revision_id=ids["source"][1], limit=5)
        )
    assert result.data["method"] == "recorded_geometry_signature"
    assert len(result.data["matches"]) <= 5
    assert result.references[0].revision_id == uuid.UUID(ids["source"][1])
    assert len(result.versions) == len(result.references)
