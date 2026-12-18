"""AI-07: the parser's critical constraints survive a model interpretation."""

import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from modelryx.assistant.evaluation import load_eval_set, run_assistant_evaluation
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.evaluation import evaluate_corpus, load_corpus
from modelryx.engineering_search.interpretation_merge import MergeOutcome
from modelryx.engineering_search.interpreter import AISearchInterpreter, deterministic_interpret
from modelryx.engineering_search.models import AISearchRequest, SearchContext, SearchRequest
from modelryx.services.ai_evaluation import ProviderSpec, provider_settings
from search_model_doubles import echo_model, lossy_model

SEARCH_DIR = Path(__file__).parent / "search"
EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"


def gateway_returning(model) -> Mock:
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.structured_chat.side_effect = lambda **kwargs: model(kwargs["payload"]["query"])
    return gateway


def model_reply(query: str, **filters) -> dict:
    """The parser's reading of ``query`` with the model's own filter values on top."""
    request = echo_model(query)
    request["filters"].update(filters)
    return request


def interpret_with(reply: dict, query: str, **payload_fields):
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.structured_chat.return_value = reply
    return AISearchInterpreter(gateway).interpret(AISearchRequest(query=query, **payload_fields))


def test_model_that_misses_no_material_gets_the_parser_constraint_without_a_warning():
    query = "find part has no material"
    reply = model_reply(query, material_presence=None)
    reply["text"]["terms"] = ["material"]

    request, warnings, confidence, parser = interpret_with(reply, query)

    assert parser == "llm"
    assert request.filters.material_presence == "missing"
    assert request.text.terms == []
    assert warnings == []
    assert confidence == 0.95


def test_flipped_feature_presence_keeps_the_parser_value_and_warns():
    query = "find brackets without holes"
    reply = model_reply(query, feature_filters=[{"feature": "hole", "presence": "present"}])

    request, warnings, confidence, parser = interpret_with(reply, query)

    assert parser == "llm"
    assert [(row.feature, row.presence) for row in request.filters.feature_filters] == [
        ("hole", "absent")
    ]
    assert warnings == [
        "AI reading of hole presence (present) conflicted with the question; kept absent"
    ]
    assert confidence == 0.75


def test_unit_slip_keeps_the_canonical_millimetres():
    query = "Find shafts longer than 12 inches long"
    reply = model_reply(query, geometry={"length_mm": {"gt": 12}})

    request, warnings, _, _ = interpret_with(reply, query)

    assert request.filters.geometry.length_mm.gt == pytest.approx(304.8)
    assert len(warnings) == 1 and "length (gt 12.0)" in warnings[0]


def test_named_material_overrides_a_missing_material_reading():
    query = "find aluminum 6061-T6 brackets"
    reply = model_reply(query, material=None, material_presence="missing")

    request, warnings, _, _ = interpret_with(reply, query)

    assert request.filters.material.family == "aluminum"
    assert request.filters.material.grade == "6061"
    assert request.filters.material_presence is None
    assert any("material presence (missing)" in warning for warning in warnings)


def test_model_only_constraints_are_kept():
    # The parser cannot read "heavier than a kilo"; the model can.
    query = "brackets heavier than a kilo that were released"
    reply = model_reply(query, mass_kg={"gt": 1.0})

    request, warnings, _, _ = interpret_with(reply, query)

    assert request.filters.mass_kg.gt == 1.0
    assert request.filters.lifecycle == "RELEASED"
    assert warnings == []


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("brackets that are not released yet", "lifecycle"),
        ("parts that aren't obsolete", "lifecycle"),
        ("non-steel brackets", "material"),
        ("brackets except aluminum", "material"),
        ("parts with no failed processing", "status"),
    ],
)
def test_negated_values_are_ambiguous_and_left_to_the_model(query, field):
    parser_request, _, _ = deterministic_interpret(AISearchRequest(query=query))
    assert getattr(parser_request.filters, field) is not None  # the parser's known weakness
    reply = model_reply(query, **{field: None})

    request, warnings, _, _ = interpret_with(reply, query)

    assert getattr(request.filters, field) is None
    assert warnings == []


def test_parser_warnings_and_contradictions_survive_the_model_path():
    query = "find parts with holes and without holes"
    reply = model_reply(query, feature_filters=[{"feature": "hole", "presence": "present"}])

    request, warnings, _, _ = interpret_with(reply, query)

    assert request.filters.feature_filters == []
    assert any("contradictory hole presence" in warning for warning in warnings)


def test_explicit_top_n_is_kept_and_page_size_applies_otherwise():
    reply = echo_model("newest 5 brackets")
    reply["limit"] = 50
    request, _, _, _ = interpret_with(reply, "newest 5 brackets", limit=20)
    assert request.limit == 5

    reply = echo_model("brackets")
    reply["limit"] = 3
    request, _, _, _ = interpret_with(reply, "brackets", limit=20)
    assert request.limit == 20


def test_follow_up_drops_are_left_to_the_model():
    previous, _, _ = deterministic_interpret(AISearchRequest(query="find aluminum brackets"))
    query = "any material is fine, only released ones"
    reply = previous.model_dump(mode="json")
    reply["filters"]["material"] = None
    reply["filters"]["lifecycle"] = None
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.structured_chat.return_value = reply

    request, _, _, _ = AISearchInterpreter(gateway).interpret(
        AISearchRequest(query=query), previous
    )

    assert request.filters.material is None
    assert request.filters.lifecycle == "RELEASED"


def test_relationship_from_context_is_kept():
    item_id = "8b0c4a3e-6f2e-4d5c-9b1a-1f2e3d4c5b6a"
    query = "where-used for this part"
    reply = echo_model(query)
    request, _, _, _ = interpret_with(
        reply, query, context=SearchContext(current_item_id=item_id)
    )
    assert [row.type for row in request.relationships] == ["where_used"]
    assert request.entity_type == "assembly"


def test_invalid_merged_request_still_falls_back_to_the_parser():
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.structured_chat.side_effect = HTTPException(status_code=502, detail="timed out")
    request, _, _, parser = AISearchInterpreter(gateway).interpret(
        AISearchRequest(query="find part has no material")
    )
    assert parser == "deterministic"
    assert request.filters.material_presence == "missing"


def _run(corpus, model, *, merged: bool):
    interpreter = AISearchInterpreter(gateway_returning(model))

    def interpret(payload):
        if merged:
            request, warnings, _, source = interpreter.interpret(payload)
            return request, warnings, source
        # The pre-AI-07 model path: the model's request as validated, page size forced.
        request = SearchRequest.model_validate(model(payload.query))
        request.limit = payload.limit
        return request, [], "llm"

    return evaluate_corpus(corpus, interpret=interpret)


def test_corpus_before_and_after_with_mocked_models():
    corpus = load_corpus(
        SEARCH_DIR / "search_reliability_v1.json", SEARCH_DIR / "search_reliability.schema.json"
    )
    scores = {}
    for name, model in (("echo", echo_model), ("lossy", lossy_model)):
        for merged in (False, True):
            report = _run(corpus, model, merged=merged)
            scores[(name, merged)] = report["metrics"]
    # Before: a model that agrees with the parser still loses warnings and "top N" limits,
    # and a model with typical slips fails most critical-filter cases.
    assert scores[("echo", False)]["required_warning_recall"] == 0.0
    assert scores[("lossy", False)]["critical_filter_exact_match"] < 0.5
    # After: both match the parser-only release gates.
    for name in ("echo", "lossy"):
        metrics = scores[(name, True)]
        assert metrics["critical_filter_exact_match"] == 1.0, name
        assert metrics["case_contract_exact_match"] == 1.0, name
        assert metrics["required_warning_recall"] == 1.0, name
        assert metrics["consumed_phrase_leakage_count"] == 0, name
        assert metrics["model_answer_rate"] == 1.0, name
    print(json.dumps({f"{k[0]}-{'after' if k[1] else 'before'}": v for k, v in scores.items()}))


def _lossy_structured_search(request, timeout):
    payload = json.loads(request.data)
    query = json.loads(payload["messages"][0]["content"])["query"]
    return io.BytesIO(
        json.dumps(
            {
                "usage": {"input_tokens": 100, "output_tokens": 20},
                "stop_reason": "tool_use",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "s1",
                        "name": payload["tool_choice"]["name"],
                        "input": lossy_model(query),
                    }
                ],
            }
        ).encode()
    )


def _pre_ai07_merge(model, parser, parser_warnings, *, query):
    """The model path before AI-07: the model's request with the page size, no warnings.

    (These queries name no "top N", so the parser's limit is the page size.)
    """
    request = model.model_copy(deep=True)
    request.limit = parser.limit
    return MergeOutcome(request=request)


def test_assistant_eval_search_cases_before_and_after_with_a_lossy_model(monkeypatch):
    """The 10 /ai/search result cases of the assistant eval set, through the real endpoint."""
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", _lossy_structured_search
    )
    eval_set = {**load_eval_set(EVAL_SET), "search_ranking_cases": []}
    settings = provider_settings(
        get_settings().model_copy(update={"ai_chat_allowed_origins": None}),
        ProviderSpec("anthropic", "lossy"),
        api_key="test-key",
    )

    def recall(**kwargs):
        report = run_assistant_evaluation(
            eval_set,
            settings,
            mode="provider",
            label="anthropic:lossy",
            session_factory=SessionLocal,
            categories={"none"},
        )
        return report["search"]["results"]["metrics"]

    after = recall()
    monkeypatch.setattr(
        "modelryx.engineering_search.interpreter.merge_interpretations", _pre_ai07_merge
    )
    before = recall()
    print(json.dumps({"before": before, "after": after}))
    assert before["supported_exact_filter_precision"] < after["supported_exact_filter_precision"]
    assert after["exclusion_correctness"] == 1.0
    assert before["exclusion_correctness"] < 1.0


def test_dates_without_an_offset_compare_with_utc_dates():
    from datetime import UTC, datetime

    from modelryx.engineering_search.interpretation_merge import _same, _same_date

    aware = datetime(2026, 1, 1, tzinfo=UTC)
    naive = datetime(2026, 1, 1)
    assert _same_date(naive, aware)
    assert _same_date(aware, naive)
    assert not _same_date(datetime(2025, 6, 1), aware)
    assert _same(naive, aware)


def test_model_date_without_an_offset_matches_the_parser_date():
    query = "parts modified after 2026-01-01"
    reply = model_reply(query, modified={"after": "2026-01-01T00:00:00"})

    request, warnings, confidence, parser = interpret_with(reply, query)

    assert parser == "llm"
    assert request.filters.modified.after.date().isoformat() == "2026-01-01"
    assert warnings == []
    assert confidence == 0.95


def test_provider_failure_names_the_reason_in_the_fallback_warning():
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.structured_chat.side_effect = HTTPException(
        502, "AI provider request failed (HTTP 429)"
    )

    request, warnings, _, parser = AISearchInterpreter(gateway).interpret(
        AISearchRequest(query="steel brackets without holes")
    )

    assert parser == "deterministic"
    assert (
        "AI interpretation unavailable: AI provider request failed (HTTP 429); "
        "deterministic parser used"
    ) in warnings


def test_feature_and_filler_words_leave_the_text_even_when_the_model_agrees():
    query = "find part has a hole"
    reply = echo_model(query)
    reply["text"]["terms"] = ["find", "part", "has", "a", "hole", "holes", "no fillets"]

    request, warnings, confidence, parser = interpret_with(reply, query)

    assert parser == "llm"
    # "holes" names the hole feature the parser filters on; "no fillets" is the model's own.
    assert request.text.terms == ["no fillets"]
    assert warnings == []
    assert confidence == 0.95


def test_only_words_from_the_question_are_dropped_and_model_synonyms_stay():
    query = "parts that have holes"
    reply = echo_model(query)
    reply["text"]["terms"] = ["holes", "bore", "parts holes"]

    request, _, _, _ = interpret_with(reply, query)

    assert request.text.terms == ["bore"]


def test_rewordings_give_the_same_search():
    readings = []
    for query, leftover in (
        ("parts that have holes", ["holes"]),
        ("find part has a hole", ["find", "part", "has", "a", "hole"]),
        ("parts with holes", []),
    ):
        reply = echo_model(query)
        reply["text"]["terms"] = leftover
        reply["entity_type"] = "item"
        request, _, _, _ = interpret_with(reply, query)
        readings.append(request.model_dump(mode="json"))
    assert readings[0] == readings[1] == readings[2]


def test_entity_word_sets_the_entity_type_without_a_warning():
    query = "find steel components"
    reply = echo_model(query)
    reply["entity_type"] = "item"

    request, warnings, confidence, _ = interpret_with(reply, query)

    assert request.entity_type == "part"
    assert warnings == []
    assert confidence == 0.95


def test_a_different_specific_entity_type_is_a_conflict():
    query = "find steel assemblies"
    reply = echo_model(query)
    reply["entity_type"] = "part"

    request, warnings, confidence, _ = interpret_with(reply, query)

    assert request.entity_type == "assembly"
    assert any("entity type (part)" in warning for warning in warnings)
    assert confidence == 0.75


def test_entity_type_is_left_to_the_model_when_the_question_names_two_kinds():
    query = "parts used in assemblies"
    reply = echo_model(query)
    reply["entity_type"] = "part"

    request, _, _, _ = interpret_with(reply, query)

    assert request.entity_type == "part"


@pytest.mark.parametrize(
    ("query", "model_format", "expected"),
    [
        ("find STEP parts", "STEP", "step"),
        ("STP components", "STP", "step"),
        ("IGES models", ".IGS", "iges"),
    ],
)
def test_file_format_spelling_is_normalized_without_a_conflict(query, model_format, expected):
    reply = model_reply(query, artifact_format=model_format)

    request, warnings, confidence, _ = interpret_with(reply, query)

    assert request.filters.artifact_format == expected
    assert warnings == []
    assert confidence == 0.95


@pytest.mark.parametrize("model_owner", ["me", "Me", None])
def test_my_parts_means_the_current_user(model_owner):
    query = "my parts"
    reply = model_reply(query, owner=model_owner)

    request, warnings, _, _ = interpret_with(reply, query)

    assert request.filters.owner == "$me"
    assert warnings == []


def test_search_interpretation_asks_for_the_configured_effort():
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.settings.ai_search_effort = "low"
    gateway.structured_chat.return_value = echo_model("steel brackets")

    AISearchInterpreter(gateway).interpret(AISearchRequest(query="steel brackets"))

    assert gateway.structured_chat.call_args.kwargs["effort"] == "low"

    gateway.settings.ai_search_effort = "default"
    AISearchInterpreter(gateway).interpret(AISearchRequest(query="steel brackets"))
    assert "effort" not in gateway.structured_chat.call_args.kwargs
