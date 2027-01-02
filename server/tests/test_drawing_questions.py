"""Drawing and PMI questions from recorded drawing data (L2)."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant import drawing_questions
from modelryx.assistant.drawing_questions import (
    _tolerance_text,
    question_focus,
    requested_values_mm,
)
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import UnsupportedQuestion, classify_intent
from modelryx.assistant.suggestions import CATALOG
from modelryx.assistant.tools import DrawingArguments, EngineeringToolRegistry
from modelryx.core.auth import principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import Item, MetadataExtraction, Revision, RevisionContentSnapshot, User
from modelryx.services.processing import merge_related_drawing_metadata
from part_metadata_samples import from_v1
from sqlalchemy import select
from test_metadata_derived import current_metadata

client = TestClient(app)

DRAWINGS = [
    {
        "stable_id": "drawing:bracket.idw",
        "filename": "bracket.idw",
        "page_count": 2,
        "sections": [
            {
                "stable_id": "s1",
                "kind": "NOTES",
                "page": 1,
                "text": "Break all sharp edges 0.5 x 45°.",
            },
            {
                "stable_id": "s2",
                "kind": "TITLE_BLOCK",
                "page": 1,
                "text": "Drawn by A. Designer, scale 1:2",
            },
        ],
        "entities": [
            {
                "stable_id": "dim-1",
                "type": "DIMENSION",
                "page": 1,
                "value": 8,
                "unit": "mm",
                "view": "Front",
                "tolerance": {"enabled": True, "upper": 0.1, "lower": -0.1},
            },
            {"stable_id": "dim-2", "type": "DIMENSION", "page": 1, "value": 120, "unit": "mm"},
            {
                "stable_id": "gdt-1",
                "type": "GDT",
                "page": 2,
                "text": "Flatness 0.05",
                "symbol_kind": "geometric_tolerance",
            },
            {"stable_id": "note-1", "type": "ANNOTATION", "page": 2, "text": "Deburr"},
        ],
    }
]
COMPLETE = {"capabilities": {"drawing_dimensions": "complete", "gdt": "complete"}}


def _owner(db) -> User:
    return db.scalar(select(User).where(User.external_subject == "local-development-user"))


def _revision(
    *,
    drawings=DRAWINGS,
    pmi=(),
    views=(),
    extraction_meta=COMPLETE,
    status="READY",
    stale=False,
    extract=True,
) -> tuple[str, str]:
    with SessionLocal() as db:
        owner = _owner(db)
        item = Item(
            part_number=f"DRAW-{uuid.uuid4().hex[:10]}",
            name="Bracket drawing",
            part_type="PART",
            created_by=owner.id,
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system="Inventor",
            native_format="IDW",
            metadata_json={},
            state="READY",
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
        if extract:
            extraction = MetadataExtraction(
                revision_id=revision.id,
                snapshot_id=snapshot.id,
                schema_version="2.0",
                worker_type="test",
                worker_version="1",
                source_system="Inventor",
                status=status,
                extracted_at=datetime.now(UTC),
                metadata_json=from_v1(
                    {
                        "extraction": extraction_meta,
                        "drawings": drawings,
                        "pmi": list(pmi),
                        "pmi_views": list(views),
                    }
                ),
                derived_json={},
                kind="PART",
            )
            db.add(extraction)
            db.flush()
            revision.current_metadata_extraction_id = extraction.id
        if stale:
            db.add(
                RevisionContentSnapshot(
                    revision_id=revision.id,
                    sequence=2,
                    commit_id=uuid.uuid4(),
                    created_by=owner.id,
                )
            )
        db.commit()
        return str(item.id), str(revision.id)


def _ask(ids: tuple[str, str], message: str) -> dict:
    context = {"item": {"item_id": ids[0], "revision_id": ids[1]}}
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={"message": message, "context": context},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _intent(message: str, context: AssistantContext | None) -> str | None:
    try:
        return classify_intent(message, context)
    except UnsupportedQuestion:
        return None


def test_drawing_questions_route_only_with_an_item() -> None:
    context = AssistantContext.model_validate(
        {"item": {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}}
    )
    for question in (
        "What tolerances are on the drawing?",
        "Show the drawing notes",
        "Is there an 8 mm dimension?",
        "What GD&T is called out?",
        "Which dimensions are on sheet 2?",
    ):
        assert classify_intent(question, context) == "DRAWING_QUESTION", question
    assert _intent("What are the overall dimensions?", context) != "DRAWING_QUESTION"
    assert _intent("Find drawings with tolerances", context) == "ENGINEERING_SEARCH"
    assert _intent("What tolerances are on the drawing?", None) != "DRAWING_QUESTION"
    texts = {phrasing.text for phrasing in CATALOG}
    assert {"What tolerances are on the drawing?", "Show the drawing notes"} <= texts


def test_focus_and_requested_values() -> None:
    assert question_focus("What tolerances are on the drawing?") == "tolerances"
    assert question_focus("Show the drawing notes") == "notes"
    assert question_focus("Who drew it? Show the title block") == "title_block"
    assert question_focus("Which dimensions are recorded?") == "dimensions"
    assert requested_values_mm("Is there an 8 mm dimension or Ø12.5?") == [8.0, 12.5]
    assert requested_values_mm("What is on sheet 2?") == []


def _report(monkeypatch, message, entities, sections=()):
    drawing = {"id": "d", "filename": "a.slddrw", "entities": entities, "sections": list(sections)}
    monkeypatch.setattr(
        drawing_questions, "current_metadata", lambda *_: ({"drawings": [drawing]}, None)
    )
    report = drawing_questions.drawing_report(
        None,
        SimpleNamespace(part_number="P-1", part_type="PART"),
        SimpleNamespace(revision_code="A"),
        message=message,
    )
    return report, drawing_questions.render_drawing_report(report)


def _note(text, **values):
    return {"id": text[:20], "type": "NOTE", "page": 1, "text": text, **values}


def test_long_notes_are_complete_and_listed_once(monkeypatch) -> None:
    long = "Heat treat " * 30 + "to 58 HRC"
    section = {"kind": "NOTES", "page": 1, "text": long}
    for sections in ((), (section,)):
        _, answer = _report(monkeypatch, "Show the drawing notes", [_note(long)], sections)
        assert answer.count(long) == answer.count("Drawing notes (sheet 1)") == 1
    # A text over the limit says that it was cut.
    report, _ = _report(monkeypatch, "Show the drawing notes", [_note("x" * 1201)])
    text = report.sections[0]["text"]
    assert len(text) == drawing_questions.MAX_SECTION_CHARS and text.endswith("(cut)")


def test_notes_say_how_many_are_left_out(monkeypatch) -> None:
    notes = [_note(f"Note {index}") for index in range(42)]
    report, answer = _report(monkeypatch, "Show the drawing notes", notes)
    assert answer.count("Drawing notes (sheet 1)") == 40
    assert "… and 2 more notes on the drawing." in answer and report.truncated
    # A worker can record each text on the drawing as a section.
    sections = [{"kind": "NOTES", "page": 1, "text": f"Text {index}"} for index in range(500)]
    report, answer = _report(monkeypatch, "Show the drawing notes", notes, sections)
    assert "Text 39" in answer and "Text 40" not in answer and "Note 0" not in answer
    assert "… and 502 more notes on the drawing." in answer and report.truncated
    # The same note again is not one that was left out.
    report, answer = _report(monkeypatch, "Show the drawing notes", [*notes[:40], notes[0]])
    assert "more note" not in answer and not report.truncated


def test_table_titles_are_not_notes(monkeypatch) -> None:
    table = _note("Revision table", subtype="table")
    _, answer = _report(monkeypatch, "Show the drawing notes", [table])
    assert "Revision table" not in answer and "No notes text is recorded." in answer


def test_symbols_are_listed_only_in_a_general_answer(monkeypatch) -> None:
    entities = [
        {"id": "b", "type": "OTHER", "subtype": "block", "page": 1},
        {"id": "d", "type": "DIMENSION", "value": 25, "unit": "mm", "page": 1},
    ]
    _, answer = _report(monkeypatch, "What is on the drawing?", entities)
    assert "Recorded drawing symbols:" in answer and "other block" in answer
    _, answer = _report(monkeypatch, "Is 25 mm on the drawing?", entities)
    assert "Dimensions matching 25 mm:" in answer and "symbols" not in answer


def test_welds_and_finishes_are_symbols_without_a_subtype(monkeypatch) -> None:
    entities = [
        {"id": "w", "type": "WELD", "page": 1, "text": "a5"},
        {"id": "f", "type": "FINISH", "page": 2, "text": "Ra 1.6"},
        {"id": "o", "type": "OTHER", "page": 1},
        {"id": "b", "type": "BALLOON", "page": 1, "text": "3"},
    ]
    _, answer = _report(monkeypatch, "What is on the drawing?", entities)
    assert '- weld "a5" (sheet 1)' in answer and '- finish "Ra 1.6" (sheet 2)' in answer
    assert "- other" not in answer and "- balloon" not in answer


@pytest.mark.parametrize("annotated", [False, True])
def test_failed_related_drawings_are_named(monkeypatch, annotated) -> None:
    metadata = merge_related_drawing_metadata(
        current_metadata(),
        {
            "drawings": [],
            "failures": [{"source": "C:\\jobs\\bracket.SLDDRW", "error": "COMException"}],
        },
    )
    if annotated:
        metadata["pmi"] = [{"id": "n", "type": "NOTE", "text": "Deburr"}]
    monkeypatch.setattr(drawing_questions, "current_metadata", lambda *_: (metadata, None))
    report = drawing_questions.drawing_report(
        None,
        SimpleNamespace(part_number="P-1", part_type="PART"),
        SimpleNamespace(revision_code="A"),
        message="What tolerances are on the drawing?",
    )
    answer = drawing_questions.render_drawing_report(report)
    assert "Not exported: bracket.SLDDRW (COMException)." in answer and "jobs" not in answer
    assert "No structured drawing data" not in answer and "Inventor" not in answer
    assert report.failed_drawings in answer


def test_assistant_lists_tolerances_and_notes() -> None:
    ids = _revision()
    body = _ask(ids, "What tolerances are on the drawing?")
    assert body["intent"] == "DRAWING_QUESTION"
    answer = body["answer"]
    assert "2 verified tolerance(s)" in answer
    assert "dimension 8 mm ±0.1" in answer and '"Flatness 0.05"' in answer
    assert "120 mm" not in answer
    assert "3D model" not in answer
    assert body["references"][0]["revision_id"] == ids[1]

    notes = _ask(ids, "Show the drawing notes")["answer"]
    assert "Break all sharp edges" in notes and "Drawn by" not in notes
    assert "Deburr" in notes


def test_assistant_checks_a_requested_dimension() -> None:
    ids = _revision()
    found = _ask(ids, "Is there an 8 mm dimension?")["answer"]
    assert "Dimensions matching 8 mm" in found and "view Front" in found
    missing = _ask(ids, "Is there a 9 mm dimension?")["answer"]
    assert "No recorded dimension equals 9 mm" in missing


@pytest.mark.parametrize(
    ("tolerance", "expected"),
    [
        ({"upper": 0.1, "lower": -0.1}, "±0.1"),
        ({"upper": 0.1, "lower": 0}, "+0.1/0"),
        ({"upper": -0.01, "lower": -0.03}, "-0.01/-0.03"),
        ({"upper": 0.1, "lower": None}, "±0.1"),
        ({"upper": "+0.05", "lower": "-0.02"}, "+0.05/-0.02"),
        ({"upper": "0.05 mm", "lower": "-0.02 mm"}, "0.05 mm/-0.02 mm"),
        ({"upper": "H7", "lower": ""}, "H7"),
        ({"upper": "+0.05", "lower": ""}, "+0.05"),
        ({"upper": None, "lower": "-0.02"}, "-0.02"),
        ({"upper": "nan", "lower": "-0.02"}, "nan/-0.02"),
        ({"upper": "", "lower": " "}, None),
        ({"enabled": False, "upper": "0.05", "lower": "0.05"}, None),
        ({"enabled": True}, "with a tolerance"),
        ("H7/g6", "H7/g6"),
    ],
)
def test_text_tolerances_are_described_without_failing(tolerance, expected) -> None:
    dimension = {"stable_id": "d", "type": "DIMENSION", "page": 1, "tolerance": tolerance}
    drawing = {"stable_id": "a", "filename": "a.pdf", "entities": [dimension]}
    [entity] = from_v1({"drawings": [drawing]})["drawings"][0]["entities"]
    assert _tolerance_text(entity) == expected


def test_assistant_answers_when_a_tolerance_is_text() -> None:
    dimension = {"type": "DIMENSION", "page": 1, "unit": "mm"}
    entities = [
        {**dimension, "stable_id": "fit", "value": 20, "tolerance": {"upper": "H7", "lower": ""}},
        {**dimension, "stable_id": "blank", "value": 30, "tolerance": {"upper": "", "lower": ""}},
    ]
    ids = _revision(drawings=[{**DRAWINGS[0], "entities": entities}])
    answer = _ask(ids, "What tolerances are on the drawing?")["answer"]
    assert "dimension 20 mm H7" in answer and "30 mm" not in answer


def test_tolerance_count_is_unknown_when_coverage_is_partial() -> None:
    ids = _revision(extraction_meta={"capabilities": {"drawing_dimensions": "partial"}})
    answer = _ask(ids, "What tolerances are on the drawing?")["answer"]
    assert "unknown (drawing coverage is incomplete)" in answer
    assert "dimension 8 mm ±0.1" in answer


def test_missing_drawing_data_explains_why() -> None:
    cases = {
        "no structured drawing data is recorded for it": _revision(drawings=[]),
        "no CAD metadata has been extracted for this revision": _revision(extract=False),
        "its CAD metadata extraction did not succeed": _revision(status="INVALID"),
        "its metadata describes older content; reprocess the revision": _revision(stale=True),
    }
    for reason, ids in cases.items():
        answer = _ask(ids, "What tolerances are on the drawing?")["answer"]
        assert reason in answer, answer
        assert "not read from a PDF alone" in answer


def test_drawing_tool_returns_structured_evidence() -> None:
    ids = _revision()
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal_for_user(_owner(db)))
        names = [tool.name for tool in registry.definitions]
        assert names.index("get_drawing_annotations") < names.index("find_similar_shapes")
        result = registry.get_drawing_annotations(
            DrawingArguments(item_id=ids[0], revision_id=ids[1], values_mm=[120])
        )
        notes = registry.get_drawing_annotations(
            DrawingArguments(item_id=ids[0], revision_id=ids[1], focus="title_block")
        )
    assert [entity["stable_id"] for entity in result.data["entities"]] == ["dim-2"]
    assert result.data["entity_counts"] == {"DIMENSION": 2, "GDT": 1, "NOTE": 1}
    assert result.data["verified_tolerance_count"] == 2
    assert result.data["model_annotations"] is None
    assert result.references[0].revision_id == uuid.UUID(ids[1])
    assert len(result.versions) == 1
    assert [section["kind"] for section in notes.data["sections"]] == ["TITLE_BLOCK"]
