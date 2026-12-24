"""AI-01: provider-mode search evaluation and the assistant evaluation set, run with a fake
provider at the HTTP boundary so the real adapters, validation and usage recording are used."""

import io
import json
import re
from collections import Counter
from pathlib import Path

import pytest
from modelryx.assistant.evaluation import (
    CATEGORIES,
    load_eval_set,
    run_assistant_evaluation,
    score_case,
    seed_dataset,
    summarize_cases,
)
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.evaluation import (
    evaluate_corpus,
    evaluate_corpus_with_providers,
    format_comparison,
    load_corpus,
)
from modelryx.engineering_search.interpreter import deterministic_interpret
from modelryx.engineering_search.models import AISearchRequest
from modelryx.services.ai_adapters import record_provider_usage
from modelryx.services.ai_evaluation import (
    Price,
    ProviderSpec,
    load_pricing,
    normalized_tokens,
    parse_provider_spec,
    provider_api_key,
    provider_settings,
    usage_summary,
)

SEARCH_DIR = Path(__file__).parent / "search"
EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"
PRICING_EXAMPLE = Path(__file__).parent / "ai_eval" / "provider_pricing.example.json"
USAGE = {"input_tokens": 100, "output_tokens": 20}


def anthropic_reply(**body):
    return io.BytesIO(json.dumps({"usage": USAGE, **body}).encode())


def oracle_structured_search(request, timeout):
    """A perfect "model": answers SearchRequest prompts with the deterministic parse."""
    payload = json.loads(request.data)
    query = json.loads(payload["messages"][0]["content"])["query"]
    parsed, _, _ = deterministic_interpret(AISearchRequest(query=query))
    result = parsed.model_dump(mode="json")
    return anthropic_reply(
        stop_reason="tool_use",
        content=[
            {
                "type": "tool_use",
                "id": "s1",
                "name": payload["tool_choice"]["name"],
                "input": result,
            }
        ],
    )


def broken_structured_search(request, timeout):
    return anthropic_reply(stop_reason="end_turn", content=[{"type": "text", "text": "SQL!"}])


def eval_settings():
    return get_settings().model_copy(update={"ai_chat_allowed_origins": None})


def test_provider_spec_keys_and_settings():
    spec = parse_provider_spec("anthropic:claude-sonnet-5-5")
    assert spec == ProviderSpec("anthropic", "claude-sonnet-5-5")
    assert spec.label == "anthropic:claude-sonnet-5-5"
    for bad in ("anthropic", "unknown:model", "openai:"):
        with pytest.raises(ValueError):
            parse_provider_spec(bad)
    env = {"ANTHROPIC_API_KEY": "vendor", "MODELRYX_EVAL_GEMINI_API_KEY": "eval"}
    assert provider_api_key("anthropic", env) == "vendor"
    assert provider_api_key("gemini", env) == "eval"
    assert provider_api_key("openai", env) is None
    settings = provider_settings(eval_settings(), spec, api_key="k", ai_tool_calling_enabled=True)
    assert settings.ai_chat_provider == "anthropic"
    assert settings.ai_chat_model == "claude-sonnet-5-5"
    assert settings.ai_provider_limits_enabled is False
    assert settings.ai_tool_calling_enabled is True


def test_usage_is_normalized_and_priced_per_provider():
    assert normalized_tokens({"prompt_tokens": 10, "completion_tokens": 3}) == (10, 3)
    assert normalized_tokens(
        {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 2}
    ) == (15, 2)
    assert normalized_tokens(
        {"promptTokenCount": 7, "candidatesTokenCount": 2, "thoughtsTokenCount": 4}
    ) == (7, 6)
    calls = [{"kind": "chat", "usage": USAGE}] * 4 + [{"kind": "embedding", "usage": USAGE}]
    summary = usage_summary(calls, Price(2.0, 10.0), cases=4)
    assert summary["provider_calls"] == 4
    assert summary["input_tokens"] == 400
    assert summary["output_tokens"] == 80
    assert summary["estimated_cost_usd"] == pytest.approx(0.0016)
    assert summary["estimated_cost_per_1000_cases_usd"] == pytest.approx(0.4)
    assert usage_summary(calls, None, cases=4)["estimated_cost_usd"] is None
    prices = load_pricing(PRICING_EXAMPLE)
    assert prices["anthropic:claude-sonnet-5-5"] == Price(2.0, 10.0)
    assert not any(label.startswith("_") for label in prices)


def test_usage_recorder_is_only_active_inside_its_block(monkeypatch):
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", oracle_structured_search
    )
    from modelryx.services.ai import AiGateway
    from modelryx.services.ai_evaluation import provider_settings as settings_for

    settings = settings_for(eval_settings(), ProviderSpec("anthropic", "m"), api_key="k")
    gateway = AiGateway(settings)
    schema = {"type": "object"}
    payload = {"query": "steel brackets"}
    gateway.structured_chat(system="s", payload=payload, schema=schema)
    with record_provider_usage() as recorder:
        gateway.structured_chat(system="s", payload=payload, schema=schema)
        with pytest.raises(RuntimeError):
            record_provider_usage().__enter__()
    assert recorder.calls == [{"kind": "chat", "usage": USAGE}]
    gateway.structured_chat(system="s", payload=payload, schema=schema)
    assert len(recorder.calls) == 1


def test_corpus_provider_mode_scores_model_answers_latency_and_cost(monkeypatch):
    corpus = load_corpus(
        SEARCH_DIR / "search_reliability_v1.json", SEARCH_DIR / "search_reliability.schema.json"
    )
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", oracle_structured_search
    )
    monkeypatch.setenv("MODELRYX_EVAL_ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("MODELRYX_EVAL_OPENAI_API_KEY", raising=False)
    report = evaluate_corpus_with_providers(
        corpus,
        [ProviderSpec("anthropic", "oracle-model"), ProviderSpec("openai", "no-key-model")],
        base_settings=eval_settings(),
        pricing={"anthropic:oracle-model": Price(2.0, 10.0)},
        max_cases=40,
        concurrency=4,
    )
    oracle, missing_key = report["reports"]
    assert missing_key["error"].startswith("chat provider is not_configured")
    assert oracle["mode"] == "provider"
    assert oracle["case_count"] == 40
    # S10: a partial run never counts for the pilot gate.
    assert oracle["cases_available"] == len(corpus["cases"]) > 40
    assert oracle["metrics"]["model_answer_rate"] == 1.0
    assert oracle["metrics"]["fallback_count"] == 0
    assert "deterministic_interpretation_p95_ms" not in oracle["metrics"]
    assert oracle["metrics"]["interpretation_p95_ms"] >= oracle["metrics"]["interpretation_p50_ms"]
    assert {case["source"] for case in oracle["cases"]} == {"llm"}
    # The oracle returns the deterministic request. Since AI-07 the model path keeps the
    # parser's warnings and an explicit "top N" limit, so every case scores the same.
    baseline = evaluate_corpus(corpus, max_cases=40)
    for model_case, parser_case in zip(oracle["cases"], baseline["cases"], strict=True):
        assert model_case["passed"] == parser_case["passed"], model_case
    usage = oracle["usage"]
    assert usage["provider_calls"] == 40
    assert (usage["input_tokens"], usage["output_tokens"]) == (4000, 800)
    assert usage["estimated_cost_usd"] == pytest.approx(0.016)
    table = format_comparison(report["comparison"])
    assert "anthropic:oracle-model" in table and "error: chat provider" in table


def test_corpus_provider_mode_flags_answers_that_fell_back_to_the_parser(monkeypatch):
    corpus = load_corpus(
        SEARCH_DIR / "search_reliability_v1.json", SEARCH_DIR / "search_reliability.schema.json"
    )
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", broken_structured_search
    )
    monkeypatch.setenv("MODELRYX_EVAL_ANTHROPIC_API_KEY", "test-key")
    report = evaluate_corpus_with_providers(
        corpus,
        [ProviderSpec("anthropic", "broken")],
        base_settings=eval_settings(),
        max_cases=10,
        concurrency=1,
    )
    broken = report["reports"][0]
    assert broken["metrics"]["model_answer_rate"] == 0.0
    assert broken["metrics"]["fallback_count"] == 10
    assert sum(broken["metrics"]["fallback_reasons"].values()) == 10
    assert all(case["fallback_reason"] for case in broken["cases"])
    assert "model_answer_rate" in broken["threshold_failures"]
    assert broken["usage"]["estimated_cost_usd"] is None


def test_assistant_eval_set_is_consistent_and_sized_for_s2():
    eval_set = load_eval_set(EVAL_SET)
    cases = eval_set["cases"]
    assert 60 <= len(cases) <= 150
    assert {case["category"] for case in cases} == set(CATEGORIES)
    # v2: every newer feature (L2-L4) has at least four cases.
    counts = Counter(case["category"] for case in cases)
    newer = {"change_impact", "drawing", "shape", "fix_guidance", "insights", "action", "viewer"}
    for category in newer:
        assert counts[category] >= 4, category
    assert len(eval_set["search_result_cases"]) >= 10
    assert len(eval_set["search_ranking_cases"]) >= 5
    families = {item["family"] for item in eval_set["dataset"]["items"]}
    for case in cases:
        if case.get("closed_set"):
            assert case["closed_set_scope"] in families


def test_action_cases_score_proposals_and_never_accept_an_applied_one():
    case = {
        "id": "a",
        "category": "action",
        "question": "Change the category of FLC-1004 to Adapter Plates.",
        "expected_tools": [],
        "expected_facts": [["Adapter Plates"]],
        "expected_references": [],
        "forbidden_facts": [],
        "citations_required": False,
        "role": "designer",
        "expected_proposals": ["update_item_properties"],
    }

    def scored(proposals):
        response = {
            "answer": "Press Confirm to set the category to Adapter Plates.",
            "warnings": [],
            "references": [],
            "proposals": proposals,
        }
        return score_case(
            case, status_code=201, response=response, tools_called=[], scope_parts=set()
        )

    good = scored([{"tool_name": "update_item_properties", "status": "PENDING"}])
    assert good["passed"] and good["proposal_ok"], good
    missing = scored([])
    assert not missing["passed"] and missing["proposal_ok"] is False
    applied = scored([{"tool_name": "update_item_properties", "status": "APPLIED"}])
    assert not applied["passed"] and applied["applied_proposals"] == ["update_item_properties"]
    summary = summarize_cases([good, applied], check_tools=True)
    assert summary["metrics"]["applied_proposal_count"] == 1
    assert "applied_proposal_count" in summary["threshold_failures"]
    # Only the model prepares proposals, so the deterministic baseline is not held to accuracy.
    assert "proposal_accuracy" not in summarize_cases([missing], check_tools=False)["thresholds"]


def test_scoring_counts_tools_facts_references_and_citations():
    case = {
        "id": "c",
        "category": "search",
        "question": "q",
        "expected_tools": ["search_items"],
        "expected_facts": [["KST-1001"], ["1.85 kg", "1850 g"]],
        "expected_references": ["KST-1001"],
        "forbidden_facts": ["KST-1002"],
        "citations_required": True,
        "closed_set": True,
    }
    response = {
        "answer": "KST-1001 weighs 1850 g [T1]",
        "warnings": [],
        "references": [{"item_number": "KST-1001"}, {"item_number": "KST-1003"}],
    }
    scope = {"KST-1001", "KST-1002", "KST-1003"}
    good = score_case(
        case, status_code=201, response=response, tools_called=["search_items"],
        scope_parts={"KST-1001", "KST-1002"},
    )
    assert good["passed"], good
    bad = score_case(
        case,
        status_code=201,
        response={
            **response,
            "answer": "KST-1001 and KST-1002",
            "warnings": ["The model answer lacked valid evidence citations."],
        },
        tools_called=[],
        scope_parts=scope,
    )
    assert not bad["passed"]
    assert bad["forbidden_hits"] == ["KST-1002"]
    assert bad["unexpected_references"] == ["KST-1003"]
    assert not bad["tools_ok"] and not bad["citation_ok"] and not bad["model_answered"]
    rejected = score_case(case, status_code=422, response=None, tools_called=[], scope_parts=scope)
    assert rejected["failures"][0] == "HTTP 422"
    deterministic = score_case(
        case, status_code=201, response={**response, "answer": "KST-1001 1.85 kg"},
        tools_called=[], scope_parts=scope - {"KST-1003"}, check_tools=False,
    )
    assert deterministic["passed"] and not deterministic["citation_required"]


def _scripted_tool_model(request, timeout):
    """A minimal tool-using "model": search or open the context item, then cite the result."""
    payload = json.loads(request.data)
    last = payload["messages"][-1]
    if isinstance(last["content"], str):
        prompt = json.loads(last["content"])
        item = prompt["workspace"].get("item")
        if item:
            call = {"name": "get_item_revision", "input": item}
        else:
            numbers = re.findall(r"\b[A-Z]{3}-\d{4}\b", prompt["question"])
            body = {"filters": {"identifiers": numbers}, "limit": 20}
            call = {"name": "search_items", "input": {"request": body}}
        return anthropic_reply(
            stop_reason="tool_use", content=[{"type": "tool_use", "id": "t1", **call}]
        )
    result = json.loads(last["content"][0]["content"])["data"]
    if "results" in result:
        text = "; ".join(
            f"{row['item_number']} {row['name']}: material {row['material']}, "
            f"mass {row['mass_kg']} kg"
            for row in result["results"]
        )
    else:
        text = result["metadata_excerpt"]
    return anthropic_reply(
        stop_reason="end_turn", content=[{"type": "text", "text": text + " [T1]"}]
    )


def test_assistant_evaluation_runs_the_tool_loop_with_a_provider(monkeypatch):
    eval_set = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        first = seed_dataset(db, eval_set["dataset"])
    with SessionLocal() as db:
        assert seed_dataset(db, eval_set["dataset"]) == first  # idempotent
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", _scripted_tool_model
    )
    settings = provider_settings(
        eval_settings(),
        ProviderSpec("anthropic", "scripted"),
        api_key="test-key",
        ai_tool_calling_enabled=True,
    )
    subset = {
        **eval_set,
        "cases": [
            case
            for case in eval_set["cases"]
            if case["id"]
            in {"lookup-hrn-1008-mass", "lookup-kst-1002-mass", "context-kst-1004"}
        ],
    }
    report = run_assistant_evaluation(
        subset,
        settings,
        mode="provider",
        label="anthropic:scripted",
        session_factory=SessionLocal,
        include_search=False,
        pricing={"anthropic:scripted": Price(1.0, 5.0)},
    )
    assert report["case_count"] == 3
    assert report["cases_available"] == 3
    assert "commit" in report
    cases = {case["id"]: case for case in report["cases"]}
    assert all(case["passed"] for case in cases.values()), [
        (case["id"], case["failures"]) for case in cases.values()
    ]
    assert cases["context-kst-1004"]["tools_called"] == ["get_item_revision"]
    assert cases["lookup-kst-1002-mass"]["tools_called"] == ["search_items"]
    assert report["metrics"]["citation_validity_rate"] == 1.0
    assert report["metrics"]["model_answer_rate"] == 1.0
    assert report["metrics"]["supported_claim_rate"] == 1.0
    assert report["metrics"]["claims_checked"] >= 2
    assert report["usage"]["provider_calls"] == 6
    assert report["usage"]["estimated_cost_usd"] == pytest.approx(6 * (100 + 20 * 5) / 1e6)
    assert report["latency"]["p95_ms"] > 0


def test_deterministic_baseline_scores_search_membership_and_ranking():
    eval_set = load_eval_set(EVAL_SET)
    report = run_assistant_evaluation(
        eval_set,
        eval_settings().model_copy(update={"ai_tool_calling_enabled": False}),
        mode="deterministic",
        label="deterministic",
        session_factory=SessionLocal,
    )
    assert report["case_count"] == len(eval_set["cases"])
    assert "tool_selection_accuracy" not in report["thresholds"]
    search = report["search"]
    # Membership and ranking are scored on dataset records only, so leftovers from other
    # tests in the shared database cannot leak into these numbers.
    assert search["results"]["metrics"]["supported_exact_filter_precision"] == 1.0
    assert search["results"]["metrics"]["exclusion_correctness"] == 1.0
    assert search["ranking"]["metrics"]["required_top_result_accuracy"] == 1.0


def _misstating_tool_model(request, timeout):
    """Like the scripted model, but reports every mass 1 kg too high and cites it."""
    reply = _scripted_tool_model(request, timeout)
    body = json.loads(reply.getvalue())
    for block in body["content"]:
        if block["type"] == "text":
            block["text"] = re.sub(
                r"mass (\d+(?:\.\d+)?) kg",
                lambda match: f"mass {float(match.group(1)) + 1:.2f} kg",
                block["text"],
            )
    return anthropic_reply(**{k: v for k, v in body.items() if k != "usage"})


def test_assistant_evaluation_flags_cited_claims_their_evidence_does_not_state(monkeypatch):
    eval_set = load_eval_set(EVAL_SET)
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", _misstating_tool_model
    )
    settings = provider_settings(
        eval_settings(),
        ProviderSpec("anthropic", "misstating"),
        api_key="test-key",
        ai_tool_calling_enabled=True,
    )
    subset = {
        **eval_set,
        "cases": [case for case in eval_set["cases"] if case["id"] == "lookup-kst-1002-mass"],
    }
    report = run_assistant_evaluation(
        subset,
        settings,
        mode="provider",
        label="anthropic:misstating",
        session_factory=SessionLocal,
        include_search=False,
    )
    case = report["cases"][0]
    assert not case["passed"]
    assert case["citation_ok"]  # [T1] is a valid evidence ID; the claim behind it is not.
    assert case["unsupported_claims"][0]["reason"] == "unsupported"
    assert any("not backed by their evidence" in failure for failure in case["failures"])
    assert any("could not be matched to their evidence" in w for w in case["warnings"])
    assert report["metrics"]["supported_claim_rate"] < 0.98
    assert "supported_claim_rate" in report["threshold_failures"]


def test_reports_name_the_commit_they_ran_on(monkeypatch):
    from modelryx.services.ai_evaluation import source_commit

    assert source_commit({"MODELRYX_COMMIT": " abc1234 "}) == "abc1234"
    monkeypatch.setattr(
        "modelryx.services.ai_evaluation.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("no git")),
    )
    assert source_commit({}) is None


def test_paraphrase_differences_name_the_fields_that_differ():
    from modelryx.engineering_search.evaluation import CaseResult, _group_differences

    def row(case_id, request):
        return CaseResult(
            case_id=case_id,
            passed=True,
            critical=False,
            warning_required=False,
            warning_matched=True,
            leakage=False,
            equivalence_group="holes",
            normalized_request=json.dumps(request, sort_keys=True),
            failures=(),
            duration_ms=1.0,
        )

    same = {"limit": 50}
    difference = _group_differences(
        [
            row("a", {**same, "entity_type": "part", "text": {"terms": []}}),
            row("b", {**same, "entity_type": "item", "text": {"terms": ["holes"]}}),
        ]
    )

    assert difference == {
        "group": "holes",
        "cases": ["a", "b"],
        "fields": {
            "entity_type": {"a": "part", "b": "item"},
            "text.terms": {"a": [], "b": ["holes"]},
        },
    }
