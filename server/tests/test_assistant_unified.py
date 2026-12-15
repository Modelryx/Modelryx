"""AI-05: one assistant answers what the Ask Modelryx page used to answer in separate modes."""

import uuid

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AiToolExecution, Item, Revision
from modelryx.services.ai import index_revision
from sqlalchemy import select
from test_assistant_phase31a import _assembly_item, _assistant_item

client = TestClient(app)


def _deterministic(monkeypatch):
    # No provider: the answers below must not need one.
    settings = get_settings().model_copy(update={"ai_tool_calling_enabled": False})
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)


def _ask(message: str, page: str = "ai") -> dict:
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={"message": message, "context": {"workspace": {"page": page}}},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _tools(message_id: str) -> list[str]:
    with SessionLocal() as db:
        return sorted(
            db.scalars(
                select(AiToolExecution.tool_name).where(
                    AiToolExecution.message_id == uuid.UUID(message_id)
                )
            )
        )


def test_assembly_impact_by_exact_part_number_with_no_part_open(monkeypatch):
    _deterministic(monkeypatch)
    _, assembly_revision, part_id, part_revision, _ = _assembly_item()
    with SessionLocal() as db:
        part_number = db.get(Item, uuid.UUID(part_id)).part_number

    body = _ask(f"Which assemblies use {part_number.lower()}?", page="library")

    assert body["intent"] == "ASSEMBLY_IMPACT"
    impact = body["assembly_impact"]
    assert impact["scope"] == "current"
    assert impact["coverage"]["status"] == "complete"
    [match] = impact["matches"]
    assert match["revision_id"] == part_revision
    assert match["usage"]["assembly_revision_count"] == 1
    assert [row["revision_id"] for row in match["usage"]["assemblies"]] == [assembly_revision]
    assert "1 assembly revision found" in body["answer"]
    assert assembly_revision in {row["revision_id"] for row in body["references"]}
    assert _tools(body["message_id"]) == ["get_where_used", "search_items"]

    # The answer replays from history like any other assistant answer.
    history = client.get(
        f"/api/v1/ai/assistant/conversations/{body['conversation_id']}", headers=AUTH
    ).json()
    answer = next(row for row in history["messages"] if row["role"] == "assistant")
    assert answer["response"]["assembly_impact"] == impact


def test_released_scope_is_read_from_the_question(monkeypatch):
    _deterministic(monkeypatch)
    _, _, part_id, _, _ = _assembly_item()
    with SessionLocal() as db:
        part_number = db.get(Item, uuid.UUID(part_id)).part_number

    body = _ask(f"Which released assemblies use {part_number}?")

    assert body["intent"] == "ASSEMBLY_IMPACT"
    assert body["assembly_impact"]["scope"] == "released"
    # The assembly fixture is not released.
    assert body["assembly_impact"]["matches"][0]["usage"]["assembly_revision_count"] == 0


def test_usage_question_without_a_part_number_or_provider_gets_guidance(monkeypatch):
    _deterministic(monkeypatch)
    body = _ask("Which assemblies use the blue bracket?")
    assert body["intent"] == "GUIDANCE"
    assert body["answer"].startswith("Name the exact part number")


def test_free_text_question_with_no_part_open_searches_indexed_text(monkeypatch):
    _deterministic(monkeypatch)
    item_id, revision_id = _assistant_item()
    marker = f"zq{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(item_id))
        item.description = f"Gearbox cover with {marker} gasket groove"
        db.flush()
        index_revision(db, db.get(Revision, uuid.UUID(revision_id)), get_settings())
        db.commit()

    body = _ask(f"Tell me which gearbox cover has the {marker} gasket")

    assert body["intent"] == "DOCUMENT_SEARCH"
    assert body["answer"].startswith("Matching indexed items:")
    assert revision_id in {row["revision_id"] for row in body["references"]}
    assert {"type": "OPEN_REVISION", "item_id": item_id, "revision_id": revision_id} in body[
        "actions"
    ]
    assert body["suggestions"]
    assert _tools(body["message_id"]) == ["search_documents"]


def test_change_requests_are_not_sent_to_indexed_search(monkeypatch):
    _deterministic(monkeypatch)
    body = _ask("Delete the gearbox cover")
    assert body["intent"] == "GUIDANCE"
    assert body["answer"].startswith("I can't make changes")


def test_unmatched_question_with_a_part_open_keeps_guidance(monkeypatch):
    _deterministic(monkeypatch)
    item_id, revision_id = _assistant_item()
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": "Gearbox cover gasket thoughts",
            "context": {"item": {"item_id": item_id, "revision_id": revision_id}},
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["intent"] == "GUIDANCE"


def test_model_can_search_indexed_text_when_tools_are_on():
    from modelryx.assistant.tools import DocumentSearchArguments, EngineeringToolRegistry
    from modelryx.core.auth import Principal

    item_id, revision_id = _assistant_item()
    marker = f"zq{uuid.uuid4().hex[:10]}"
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(item_id))
        item.description = f"Pump flange {marker}"
        db.flush()
        index_revision(db, db.get(Revision, uuid.UUID(revision_id)), get_settings())
        db.commit()
        principal = Principal("local-development-user", "Developer", ("administrator",))
        assert "search_documents" not in EngineeringToolRegistry(db, principal).tools
        registry = EngineeringToolRegistry(db, principal, get_settings())
        result = registry.search_documents(DocumentSearchArguments(query=f"{marker} flange"))
    assert revision_id in {str(ref.revision_id) for ref in result.references}
    assert result.data["returned"] >= 1
    assert result.versions


def test_conversation_list_previews_the_first_question(monkeypatch):
    _deterministic(monkeypatch)
    body = _ask("Find parts with holes")
    listed = client.get("/api/v1/ai/assistant/conversations?limit=100", headers=AUTH).json()
    row = next(row for row in listed if row["id"] == body["conversation_id"])
    assert row["preview"] == "Find parts with holes"
    assert row["title"] == "Modelryx Assistant"


def test_conversation_list_hides_previews_whose_item_is_no_longer_readable(monkeypatch):
    _deterministic(monkeypatch)
    item_id, revision_id = _assistant_item()
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": "Summarize this item",
            "context": {"item": {"item_id": item_id, "revision_id": revision_id}},
        },
    )
    assert response.status_code == 201, response.text
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(item_id)).status = "ARCHIVED"
        db.commit()
    listed = client.get("/api/v1/ai/assistant/conversations?limit=100", headers=AUTH).json()
    row = next(row for row in listed if row["id"] == response.json()["conversation_id"])
    assert row["preview"] is None


def test_material_question_with_no_part_open_is_a_library_search(monkeypatch):
    _deterministic(monkeypatch)
    body = _ask("Which parts are made of stainless steel?")
    assert body["intent"] == "ENGINEERING_SEARCH"
    assert body["answer"].startswith("Engineering search complete.")
    assert _tools(body["message_id"]) == ["search_parts"]
