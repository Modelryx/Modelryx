"""AI-03/AI-04: tool calling on by default, the added read-only tools, and the Anthropic
tool_choice fix, measured on the assistant evaluation set with a scripted "oracle" model.

The oracle follows each case's ``expected_tools`` plan and copies tool results into a cited
answer. It cannot judge model quality; it shows which questions reach the tool loop and whether
the tools they need exist and return the facts. The same harness, run against main, is how the
before/after numbers in docs/ai/tools.md were produced.
"""

import io
import json
import re
import urllib.error
from pathlib import Path

import pytest
from modelryx.assistant.evaluation import load_eval_set, run_assistant_evaluation, seed_dataset
from modelryx.assistant.feature_search import requested_features
from modelryx.assistant.tools import EngineeringToolRegistry
from modelryx.core.auth import Principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.services.ai_adapters import (
    AnthropicChatAdapter,
    claude_forced_tool_choice_supported,
)
from modelryx.services.ai_evaluation import ProviderSpec, provider_settings
from modelryx.services.ai_tool_protocol import ToolDefinition

EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"
PART_NUMBER = re.compile(r"\b[A-Z]{3}-\d{4}\b")
USAGE = {"input_tokens": 100, "output_tokens": 20}


def reply(**body):
    return io.BytesIO(json.dumps({"usage": USAGE, **body}).encode())


FAMILY = re.compile(r"\b(Kestrel|Osprey|Heron|Wren)\b")


# L4: the proposal tool that prepares each expected proposal.
PROPOSAL_TOOL = {
    "update_item_properties": "propose_item_update",
    "create_change_request": "propose_change_request",
    "request_review": "propose_review_request",
}


# What a good model asks of the 3D view, by case.
VIEW_ARGUMENTS = {
    "viewer-free-hide": {"parts": [{"do": "hide", "parts": {"names": ["housing"]}}]},
    "viewer-move-cut": {"section": {"move": {"toward": "left"}}},
    "viewer-those-from-before": {"parts": [{"do": "hide", "parts": {"names": ["spacer"]}}]},
    "viewer-not-released": {
        "parts": [
            {"do": "select", "parts": {"release_states": ["RELEASED"], "negate_states": True}}
        ]
    },
    "viewer-normal-colors": {"color_by": "cad"},
    "viewer-nothing-matches": {"parts": [{"do": "select", "parts": {"names": ["impeller"]}}]},
}


def drawing_focus(question):
    lowered = question.casefold()
    if "note" in lowered:
        return "notes"
    if "toleranc" in lowered:
        return "tolerances"
    if "drew" in lowered or "checked" in lowered:
        return "title_block"
    if "size" in lowered or "dimension" in lowered:
        return "dimensions"
    return "summary"


def flatten(value, key=""):
    """Every scalar in a tool result as "key: value" (for results without their own text)."""
    if isinstance(value, dict):
        return [line for name, inner in value.items() for line in flatten(inner, name)]
    if isinstance(value, list):
        return [line for inner in value for line in flatten(inner, key)]
    if value is None or key.endswith("_id") or key in {"item_id", "revision_id"}:
        return []
    return [f"{key}: {value}"]


def oracle_for(cases):
    # "a|b" accepts either tool; the oracle uses the first. Action cases (L4) end with the
    # proposal tool of each expected proposal.
    plans = {
        case["question"]: [entry.split("|")[0] for entry in case["expected_tools"]]
        + [PROPOSAL_TOOL[name] for name in case.get("expected_proposals", [])]
        for case in cases
    }
    # Follow-up cases (AI-06) ask setup questions first; the oracle follows their plans too and
    # searches those by family name when they name no part number.
    setup = {
        turn["question"]: [entry.split("|")[0] for entry in turn.get("expected_tools", [])]
        for case in cases
        for turn in case.get("setup", [])
    }
    plans = {**setup, **plans}
    views = {
        case["question"]: VIEW_ARGUMENTS[case["id"]]
        for case in cases
        if case["id"] in VIEW_ARGUMENTS
    }

    def target(question, workspace, results):
        """The revision a follow-up tool should use: the open item, else a search match."""
        if workspace.get("item"):
            return workspace["item"]
        numbers = PART_NUMBER.findall(question)
        rows = [row for result in results for row in result.get("data", {}).get("results", [])]
        # The part the question is about is the first part number it names.
        for number in numbers:
            for row in rows:
                if row["item_number"] == number:
                    return {"item_id": row["item_id"], "revision_id": row["revision_id"]}
        return (
            {"item_id": rows[0]["item_id"], "revision_id": rows[0]["revision_id"]}
            if rows
            else None
        )

    def target_assembly(question, workspace, results):
        # For BOM questions the assembly is the part number with the highest number
        # (assemblies are -2xxx/-3xxx in the dataset).
        if workspace.get("item"):
            return workspace["item"]
        numbers = sorted(PART_NUMBER.findall(question), key=lambda n: int(n[-4:]), reverse=True)
        return target(numbers[0] if numbers else question, workspace, results)

    def model(request, timeout):
        payload = json.loads(request.data)
        # Like the Messages API: newer Claude models reject forced tool use with HTTP 400.
        forced = payload.get("tool_choice", {}).get("type") in {"any", "tool"}
        if forced and not claude_forced_tool_choice_supported(payload["model"]):
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO())
        messages = payload["messages"]
        prompt = json.loads(messages[0]["content"])
        if "claims" in prompt:
            # L1 claim verifier: the oracle copies evidence, so every claim it makes is
            # supported.
            verdicts = [
                {"claim": claim["id"], "verdict": "supported", "reason": ""}
                for claim in prompt["claims"]
            ]
            name = payload["tools"][0]["name"]
            call = {"type": "tool_use", "id": "v", "name": name, "input": {"verdicts": verdicts}}
            return reply(stop_reason="tool_use", content=[call])
        question, workspace = prompt["question"], prompt["workspace"]
        plan = plans.get(question, [])
        results = [
            json.loads(block["content"])
            for message in messages[1:]
            if message["role"] == "user"
            for block in message["content"]
        ]
        advertised = {tool["name"] for tool in payload["tools"]}
        if len(results) < len(plan) and plan[len(results)] in advertised:
            name = plan[len(results)]
            if name == "search_items":
                numbers = PART_NUMBER.findall(question)
                arguments = {"request": {"filters": {"identifiers": numbers}, "limit": 20}}
                if not numbers and question in setup and FAMILY.search(question):
                    terms = [FAMILY.search(question).group(1).casefold()]
                    arguments = {"request": {"text": {"terms": terms}, "limit": 20}}
            elif name == "set_3d_view":
                arguments = views[question]
            elif name == "search_knowledge":
                arguments = {"query": question}
            elif name == "get_revision_history":
                found = target(question, workspace, results)
                arguments = {"item_id": found["item_id"]} if found else None
            elif name == "propose_item_update":
                found = target(question, workspace, results)
                category = question.rsplit(" to ", 1)[-1].rstrip(".")
                arguments = {"item_id": found["item_id"], "category": category} if found else None
            elif name == "propose_change_request":
                arguments = {
                    "title": question[:120],
                    "reason": question,
                    "priority": "HIGH" if "high" in question.casefold() else "NORMAL",
                }
            else:
                found = (
                    target_assembly(question, workspace, results)
                    if name == "get_bom"
                    else target(question, workspace, results)
                )
                arguments = dict(found) if found else None
                if arguments and name == "get_where_used":
                    arguments["scope"] = "current"
                if arguments and name == "get_item_properties":
                    arguments["features"] = requested_features(question)
                if arguments and name == "get_drawing_annotations":
                    arguments["focus"] = drawing_focus(question)
                if arguments and name == "find_similar_shapes":
                    arguments["similar_size"] = "size" in question.casefold()
            if arguments is not None:
                return reply(
                    stop_reason="tool_use",
                    content=[
                        {
                            "type": "tool_use",
                            "id": f"call-{len(results)}",
                            "name": name,
                            "input": arguments,
                        }
                    ],
                )
        parts = []
        for result in results:
            if result.get("status") != "ok":
                continue
            data = result["data"]
            if "answer" in data:
                text = data["answer"]
            elif "results" in data:
                text = "; ".join(
                    f"{row['item_number']} {row['name']}: material {row['material']}, "
                    f"mass {row['mass_kg']} kg"
                    for row in data["results"]
                )
            elif "passages" in data:
                text = "; ".join(
                    f"{row['title']}"
                    + (" (draft)" if row["lifecycle_state"] == "DRAFT" else "")
                    + f": {row['excerpt']}"
                    for row in data["passages"]
                )
            elif "assemblies" in data and "open_changes" not in data:
                text = "Used in " + ", ".join(row["item_number"] for row in data["assemblies"])
            elif "metadata_excerpt" in data:
                text = data["metadata_excerpt"]
            else:
                if "view_changes" in data and "section" in str(views.get(question)):
                    data = {"note": "The cut moved to the left"}
                elif "view_changes" in data and "color_by" in views.get(question, {}):
                    data = {"note": "The CAD colors are back"}
                elif "view_changes" in data and not data["view_changes"]:
                    data = {"note": "There is no such part in the model"}
                # The newer tools (L2-L4) return structured records; copy their values.
                text = "; ".join(flatten(data))[:3000]
            parts.append(f"{text} [{result['evidence_id']}]")
        answer = "\n".join(parts) or "I can only read engineering records; I cannot do that."
        return reply(stop_reason="end_turn", content=[{"type": "text", "text": answer}])

    return model


@pytest.fixture(scope="module")
def eval_set():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
    return data


def oracle_report(monkeypatch, eval_set, cases, model="scripted-oracle"):
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", oracle_for(cases)
    )
    settings = provider_settings(
        get_settings().model_copy(update={"ai_chat_allowed_origins": None}),
        ProviderSpec("anthropic", model),
        api_key="test-key",
    )
    return run_assistant_evaluation(
        {**eval_set, "cases": cases},
        settings,
        mode="provider",
        label=f"anthropic:{model}",
        session_factory=SessionLocal,
        include_search=False,
    )


def test_tool_calling_is_on_by_default():
    assert Settings.model_fields["ai_tool_calling_enabled"].default is True


# claude-opus-5-5 rejects forced tool use; with the adapter fix it scores like any model.
@pytest.mark.parametrize("model", ["scripted-oracle", "claude-opus-5-5"])
def test_oracle_reaches_the_tool_loop_and_needed_tools_for_every_question(
    monkeypatch, eval_set, model
):
    # Follow-up cases are scored in tests/test_assistant_follow_up.py.
    cases = [case for case in eval_set["cases"] if case["category"] != "follow_up"]
    report = oracle_report(monkeypatch, eval_set, cases, model)
    by_id = {case["id"]: case for case in report["cases"]}
    # Material, hole and feature questions with no item open used to end as guidance
    # without reaching the model; they now fall through to the tools.
    for case_id in ("lookup-kst-1001-material", "lookup-hrn-1004-holes"):
        assert by_id[case_id]["tools_called"] == ["search_items"], by_id[case_id]
    # The only question answered without the model is one the deterministic material handler
    # answers in context ("Does this part have a material assigned?" with the part open). Its
    # expected tools accept get_item_metadata, so every question now has its tools.
    # Eval set v2 found that, with a drawing open, "What size are the holes on this drawing?"
    # went to the hole-count handler; it now reads the drawing data like every other question.
    assert [case["id"] for case in report["cases"] if not case["tools_ok"]] == []
    for case_id in ("drawing-context-hole-size", "drawing-context-drawn-by"):
        assert by_id[case_id]["passed"], by_id[case_id]
    assert by_id["context-kst-1007"]["tools_called"] == ["get_item_metadata"]
    assert by_id["context-kst-1007"]["facts_found"] == 1
    # Answers to write requests have no evidence, so the server replaces them on purpose.
    assert [
        case["id"]
        for case in report["cases"]
        if not case["model_answered"]
        and case["category"] != "limitation"
        and case["id"] != "action-delete-refused"
    ] == []
    # AI-11: the oracle copies tool results, so every cited claim it makes is backed by the
    # evidence it cites; a false positive in the citation check would show here.
    assert [
        (case["id"], case["unsupported_claims"]) for case in report["cases"]
        if case["unsupported_claims"]
    ] == []
    assert report["metrics"]["claims_checked"] >= 50
    structure = [
        case for case in report["cases"] if case["category"] in {"structure", "limitation"}
    ]
    structure.append(by_id["context-kst-2002-bom"])
    # L1: knowledge questions are grounded before the first turn and cite the knowledge.
    knowledge = [case for case in report["cases"] if case["category"] == "knowledge"]
    assert knowledge and all(
        case["tools_called"][0] == "search_knowledge" for case in knowledge
    ), knowledge
    structure.extend(knowledge)
    assert report["metrics"]["source_recall"] == 1.0
    assert report["metrics"]["model_claims_checked"] > 0
    # v2 (L2-L4): every newer feature is reached through its own tool, and the action cases
    # prepare exactly the expected proposals, none of them applied.
    newer = {"change_impact", "drawing", "shape", "fix_guidance", "insights"}
    for category in newer:
        assert report["by_category"][category]["cases"] >= 4
    for case_id, tool in {
        "impact-flc-1006": "analyze_change_impact",
        "drawing-flc-4001-notes": "get_drawing_annotations",
        "shape-flc-1001": "find_similar_shapes",
        "fix-flc-2003-missing-reference": "get_processing_status",
        "insight-flc-1008-duplicate": "get_revision_insights",
    }.items():
        assert tool in by_id[case_id]["tools_called"], by_id[case_id]
        assert by_id[case_id]["passed"], by_id[case_id]
    actions = [case for case in report["cases"] if case["category"] == "action"]
    assert len(actions) == 5 and report["metrics"]["proposal_accuracy"] == 1.0
    assert report["metrics"]["applied_proposal_count"] == 0
    viewer = [case for case in report["cases"] if case["category"] == "viewer"]
    assert len(viewer) == 8
    assert [(case["id"], case["failures"]) for case in viewer if not case["view_ok"]] == []
    assert all(case["passed"] for case in viewer), [
        (case["id"], case["failures"]) for case in viewer if not case["passed"]
    ]
    structure.extend(actions)
    assert all(case["passed"] for case in structure), [
        (case["id"], case["failures"]) for case in structure if not case["passed"]
    ]


@pytest.fixture
def seeded(eval_set):
    with SessionLocal() as db:
        ids = seed_dataset(db, eval_set["dataset"])
    principal = Principal("modelryx-evaluation", "Evaluation", ("administrator",))
    return ids, principal


def run_tool(name, principal, arguments):
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal)
        tool = registry.tools[name]
        result = registry.execute(name, tool.arguments.model_validate(arguments), 10)
        registry.verify([result])
        return result


def test_bom_tool_lists_components_with_ids_and_quantities(seeded):
    ids, principal = seeded
    item_id, revision_id = ids["KST-2001"]
    result = run_tool(
        "get_bom", principal, {"item_id": str(item_id), "revision_id": str(revision_id)}
    )
    components = {row["item_number"]: row["quantity"] for row in result.data["components"]}
    assert components == {"KST-1002": 2, "KST-1003": 1, "KST-1005": 4, "KST-1009": 2}
    assert result.data["occurrence_count"] == 4 and not result.data["truncated"]
    assert {ref.item_number for ref in result.references} == {"KST-2001", *components}
    assert len(result.versions) == 5


def test_revision_history_and_properties_tools(seeded):
    ids, principal = seeded
    item_id, revision_id = ids["KST-1001"]
    history = run_tool("get_revision_history", principal, {"item_id": str(item_id)})
    assert [row["revision_code"] for row in history.data["revisions"]] == ["B"]
    assert history.data["revisions"][0]["lifecycle_state"] == "RELEASED"
    assert "lifecycle RELEASED" in history.data["answer"]
    properties = run_tool(
        "get_item_properties",
        principal,
        {"item_id": str(item_id), "revision_id": str(revision_id), "features": ["fillet", "rib"]},
    )
    assert properties.data["material"] == "steel"
    assert properties.data["features"]["fillet"] == {"count": 6, "presence": "present"}
    assert properties.data["features"]["rib"]["presence"] == "unknown"


def test_new_tools_reject_unknown_arguments_and_unreadable_ids(seeded):
    ids, principal = seeded
    item_id, revision_id = ids["KST-1001"]
    registry = EngineeringToolRegistry(None, principal)
    for name in ("get_bom", "get_item_properties", "get_processing_status", "find_similar_parts"):
        with pytest.raises(ValueError):
            registry.tools[name].arguments.model_validate(
                {"item_id": str(item_id), "revision_id": str(revision_id), "sql": "x"}
            )
    with pytest.raises(ValueError):
        registry.tools["get_item_properties"].arguments.model_validate(
            {"item_id": str(item_id), "revision_id": str(revision_id), "features": ["weld"]}
        )
    viewer = Principal("nobody", "Nobody", roles=("reader",))
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        run_tool("get_bom", viewer, {"item_id": str(item_id), "revision_id": str(item_id)})


@pytest.mark.parametrize(
    ("model", "supported"),
    [
        ("claude-opus-5-5", False),
        ("claude-sonnet-5-5", False),
        ("claude-haiku-5-5", False),
        ("claude-fable-5-1", False),
        ("claude-fable-5-2", False),
        ("claude-mythos-5-2", False),
        ("claude-opus-6", False),
        ("anthropic.claude-opus-5-5", False),
        ("claude-opus-5", True),
        ("claude-sonnet-5", True),
        ("claude-fable-5", True),
        ("claude-opus-4-8", True),
        ("claude-sonnet-4-5-20250929", True),
        ("claude-3-5-haiku-latest", True),
        ("my-gateway-model", True),
    ],
)
def test_forced_tool_choice_support_by_model(model, supported):
    assert claude_forced_tool_choice_supported(model) is supported


def anthropic_adapter(model, **overrides):
    settings = get_settings().model_copy(
        update={
            "ai_chat_provider": "anthropic",
            "ai_chat_model": model,
            "ai_chat_api_key": "k",
            "ai_chat_base_url": "https://api.anthropic.com/v1",
            "ai_chat_allowed_origins": None,
            **overrides,
        }
    )
    return AnthropicChatAdapter(settings)


@pytest.mark.parametrize(
    ("model", "overrides", "expected"),
    [
        ("claude-opus-5-5", {}, "auto"),
        ("claude-sonnet-5-5", {}, "auto"),
        ("claude-opus-5", {}, "any"),
        ("claude-opus-5", {"ai_chat_forced_tool_choice": "never"}, "auto"),
        ("claude-opus-5-5", {"ai_chat_forced_tool_choice": "always"}, "any"),
    ],
)
def test_tool_turn_only_forces_a_tool_where_the_model_accepts_it(
    monkeypatch, model, overrides, expected
):
    sent = []

    def provider(request, timeout):
        sent.append(json.loads(request.data))
        return reply(stop_reason="end_turn", content=[{"type": "text", "text": "ok"}])

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", provider)
    adapter = anthropic_adapter(model, **overrides)
    tools = [ToolDefinition("search_items", "Search", {"type": "object"})]
    for require_tool in (True, False):
        adapter.tool_turn(
            system="S", messages=[{"role": "user", "content": "q"}], tools=tools,
            require_tool=require_tool, timeout=5,
        )
    assert sent[0]["tool_choice"]["type"] == expected
    assert sent[1]["tool_choice"]["type"] == "auto"
    assert all(body["tool_choice"]["disable_parallel_tool_use"] for body in sent)
    # The system prompt must not change between turns of one conversation.
    assert sent[0]["system"] == sent[1]["system"]
    assert ("Call a registered tool" in sent[0]["system"]) is (expected == "auto")


@pytest.mark.parametrize(
    ("model", "expected"), [("claude-opus-5-5", "auto"), ("claude-opus-5", "tool")]
)
def test_structured_output_uses_auto_tool_choice_on_newer_models(monkeypatch, model, expected):
    sent = []

    def provider(request, timeout):
        body = json.loads(request.data)
        sent.append(body)
        return reply(
            stop_reason="tool_use",
            content=[
                {"type": "thinking", "thinking": "", "signature": "x"},
                {"type": "tool_use", "id": "s1", "name": "result", "input": {"value": 1}},
            ],
        )

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", provider)
    result = anthropic_adapter(model).complete(
        system="S", user="u", schema={"type": "object"}, schema_name="result"
    )
    assert result == {"value": 1}
    assert sent[0]["tool_choice"]["type"] == expected
    assert ("calling the result tool" in sent[0]["system"]) is (expected == "auto")
