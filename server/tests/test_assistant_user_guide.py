"""S9: every example question in the Ask Modelryx user guide is answered without a provider.

The guide (docs/ai/user-guide.md) is what users read to learn what to ask, and the panel's
Guide view offers the same questions. If an example stops routing, the guide is wrong.
"""

import re
import uuid
from pathlib import Path

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import Item, Revision
from modelryx.services.ai import index_revision
from test_assistant_phase31a import _assembly_item, _assistant_item

client = TestClient(app)

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "ai" / "user-guide.md"
PLACEHOLDER = "PF-100"

# Questions whose answer depends on data the fixture does not build (a previous revision, a
# metadata embedding, a processing job). The assistant understands them; with that data
# missing it says what is missing instead. Here they must route to a deterministic intent.
NEEDS_MORE_DATA = {
    "What changed from the previous revision?",
    "Find similar parts",
    "Why did validation fail?",
    "How do I fix this?",
}

# Guide section heading -> the context the questions in it are asked from.
SECTIONS = {
    "Anywhere": "anywhere",
    "With a part or assembly open": "part",
    "With an assembly open": "assembly",
    "In the 3D view of a part or assembly": "assembly",
    "With a component selected in the 3D viewer": "selection",
}


def guide_questions() -> list[tuple[str, str]]:
    questions: list[tuple[str, str]] = []
    section = None
    for line in GUIDE.read_text(encoding="utf-8").splitlines():
        if line.startswith("### "):
            section = SECTIONS.get(line[4:].strip())
            continue
        match = re.match(r'^\| "(?P<question>[^"]+)" \|', line)
        if section and match:
            questions.append((section, match.group("question")))
    return questions


def test_guide_lists_questions_for_every_context() -> None:
    found = {section for section, _ in guide_questions()}
    assert found == set(SECTIONS.values())
    assert len(guide_questions()) >= 20


@pytest.fixture
def deterministic(monkeypatch):
    settings = get_settings().model_copy(update={"ai_tool_calling_enabled": False})
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)


@pytest.fixture
def contexts(deterministic) -> tuple[dict[str, dict], str]:
    part_id, part_revision = _assistant_item()
    assembly_id, assembly_revision, component_id, _, occurrence_id = _assembly_item()
    with SessionLocal() as db:
        part_number = db.get(Item, uuid.UUID(component_id)).part_number
    assembly = {"item_id": assembly_id, "revision_id": assembly_revision}
    return {
        "anywhere": {"workspace": {"page": "library"}},
        "part": {
            "workspace": {"page": "item-revision"},
            "item": {"item_id": part_id, "revision_id": part_revision},
        },
        "assembly": {
            "workspace": {"page": "item-revision"},
            "item": assembly,
            "assembly": assembly,
        },
        "selection": {
            "workspace": {"page": "item-revision"},
            "item": assembly,
            "assembly": {**assembly, "selected_occurrence_id": occurrence_id},
            "selection": {"object_ids": [occurrence_id]},
        },
    }, part_number


def _index_gearbox_cover(pointer: dict) -> None:
    """Indexed revision text for the guide's free-text example."""
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(pointer["item_id"]))
        item.name = "Gearbox cover"
        item.description = "Gearbox cover with a gasket groove"
        db.flush()
        index_revision(db, db.get(Revision, uuid.UUID(pointer["revision_id"])), get_settings())
        db.commit()


@pytest.mark.parametrize(
    "section, question", guide_questions(), ids=[q for _, q in guide_questions()]
)
def test_guide_question_is_answered_without_a_provider(contexts, section, question) -> None:
    by_section, part_number = contexts
    if question in NEEDS_MORE_DATA:
        intent = classify_intent(question, AssistantContext.model_validate(by_section[section]))
        assert intent not in {"GUIDANCE", "TOOL_ASSISTED"}
        return
    if "gasket groove" in question:
        _index_gearbox_cover(by_section["part"]["item"])
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": question.replace(PLACEHOLDER, part_number),
            "context": by_section[section],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["intent"] not in {"GUIDANCE", "TOOL_ASSISTED"}, body["answer"]
    assert body["answer"].strip()


def test_panel_guide_lists_the_same_questions_as_the_user_guide() -> None:
    panel = GUIDE.parents[2] / "front" / "src" / "assistant" / "guide.ts"
    text = panel.read_text(encoding="utf-8")
    sections = text.split("export const GUIDE_FOLLOW_UPS")[0]
    panel_questions = [
        question
        for block in re.findall(r"questions: \[(.*?)\]", sections, flags=re.DOTALL)
        for question in re.findall(r"'([^']+)'", block)
    ]
    assert panel_questions == [question for _, question in guide_questions()]
