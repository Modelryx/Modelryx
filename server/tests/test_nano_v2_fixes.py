"""Fixes from the second gpt-5.4-nano run of assistant eval set v2 (2026-12-21)."""

from pathlib import Path
from unittest.mock import Mock

from fastapi import HTTPException
from modelryx.assistant.evaluation import load_eval_set, seed_dataset
from modelryx.assistant.tool_loop import NO_EVIDENCE_ANSWER, run_tool_loop
from modelryx.assistant.tools import EngineeringToolRegistry, EvidenceResult, RegisteredTool
from modelryx.core.auth import Principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import MetadataExtraction, Revision
from modelryx.services.ai_tool_protocol import ToolCall, ToolDefinition, ToolTurn
from pydantic import BaseModel, ConfigDict

EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"
ADMIN = Principal("modelryx-evaluation", "Modelryx Evaluation", ("administrator",))


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str


def config() -> Settings:
    return Settings(
        _env_file=None, ai_chat_provider="openai", ai_chat_model="test-model", ai_chat_api_key="key"
    )


def registry():
    result = Mock(spec=EngineeringToolRegistry)
    definition = ToolDefinition("search_items", "Search records", _Arguments.model_json_schema())
    result.tools = {"search_items": RegisteredTool(definition, _Arguments, Mock())}
    result.definitions = [definition]
    result.execute.return_value = EvidenceResult({"count": 1}, "One matching revision.")
    result.validate_context.return_value = {}
    result.resolve_part_numbers.return_value = []
    return result


def call(call_id="c1"):
    return ToolCall(id=call_id, name="search_items", arguments={"query": "housing"})


def adapter(*turns):
    result = Mock()
    result.initial_tool_messages.return_value = [{"role": "user", "content": "question"}]
    result.tool_turn.side_effect = list(turns)
    result.tool_result_messages.return_value = [{"role": "tool", "content": "result"}]
    return result


def test_part_numbers_in_the_question_are_resolved_for_the_model():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        ids = seed_dataset(db, data["dataset"])
        tools = EngineeringToolRegistry(db, ADMIN, get_settings())
        question = "Why did FLC-2003 fail, unlike NOPE-9999 and OSP-1001?"
        resolved = tools.resolve_part_numbers(question)
    assert [row["item_number"] for row in resolved] == ["FLC-2003", "OSP-1001"]
    assert resolved[0]["item_id"] == str(ids["FLC-2003"][0])
    assert resolved[0]["revision_id"] == str(ids["FLC-2003"][1])

    fake = registry()
    fake.resolve_part_numbers.return_value = resolved[:1]
    model = adapter(ToolTurn("", [call()]), ToolTurn("It failed [T1]."))
    run_tool_loop(model, fake, config(), "Why did FLC-2003 fail?", {})
    prompt = model.initial_tool_messages.call_args.args[0]
    assert '"resolved_parts"' in prompt and str(ids["FLC-2003"][0]) in prompt


def test_item_properties_report_mass_and_size_and_never_zero_mass():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        ids = seed_dataset(db, data["dataset"])
        tools = EngineeringToolRegistry(db, ADMIN, get_settings())
        item_id, revision_id = ids["OSP-1002"]
        arguments = tools.tools["get_item_properties"].arguments.model_validate(
            {"item_id": str(item_id), "revision_id": str(revision_id)}
        )
        extraction = db.get(
            MetadataExtraction, db.get(Revision, revision_id).current_metadata_extraction_id
        )
        recorded = tools.execute("get_item_properties", arguments, 10)
        extraction.mass_kg = 0.0
        db.flush()
        zero = tools.execute("get_item_properties", arguments, 10)
        db.rollback()
    assert recorded.data["mass_kg"] == 1.15
    assert len(recorded.data["dimensions_mm"]) == 3
    assert "Recorded mass: 1.15 kg" in recorded.summary
    # A zero mass is the column default for "not measured".
    assert zero.data["mass_kg"] is None
    assert "No mass is recorded" in zero.summary and "0 kg" not in zero.summary


def test_empty_search_tells_the_model_to_check_its_filters():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
        tools = EngineeringToolRegistry(db, ADMIN, get_settings())
        tool = tools.tools["search_items"]
        empty = tool.handler(
            tool.arguments.model_validate(
                {"request": {"text": {"terms": ["OS", "P-1003"]}, "limit": 5}}
            )
        )
        found = tool.handler(
            tool.arguments.model_validate(
                {"request": {"filters": {"identifiers": ["OSP-1003"]}, "limit": 5}}
            )
        )
    assert empty.data["results"] == [] and "resolved_parts" in empty.data["hint"]
    assert "hint" not in found.data


def test_a_rejected_request_is_a_fixable_argument_error_not_missing_data():
    tools = registry()
    tools.execute.side_effect = HTTPException(422, "length_mm needs a value, min or max")
    model = adapter(ToolTurn("", [call()]), ToolTurn("No results"))
    run = run_tool_loop(model, tools, config(), "question", {})
    output = model.tool_result_messages.call_args.args[1][0]
    assert output.result["code"] == "invalid_tool_or_arguments"
    assert output.result["problems"] == ["length_mm needs a value, min or max"]
    assert run.executions[0].summary["problems"] == output.result["problems"]


def test_a_change_request_fallback_still_says_it_cannot_be_done():
    model = adapter(ToolTurn("", [call()]), ToolTurn("I can't add fillets."))
    run = run_tool_loop(
        model, registry(), config(), "Add a 5 mm fillet to every edge of HRN-1001.", {}
    )
    assert run.answer.startswith(NO_EVIDENCE_ANSWER)
    assert "[T1] One matching revision." in run.answer
    # A question that is not a change request keeps the plain evidence summary.
    question = adapter(ToolTurn("", [call()]), ToolTurn("Uncited answer."))
    plain = run_tool_loop(question, registry(), config(), "Which parts have fillets?", {})
    assert plain.answer == "[T1] One matching revision."
