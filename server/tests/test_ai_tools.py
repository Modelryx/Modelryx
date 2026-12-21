import io
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi import HTTPException
from modelryx.assistant.models import AssistantContext, AssistantMessageRequest, AssistantReference
from modelryx.assistant.tool_loop import ToolRun, run_tool_loop
from modelryx.assistant.tools import (
    EngineeringToolRegistry,
    EvidenceResult,
    RegisteredTool,
    RevisionArguments,
    SearchArguments,
    WhereUsedArguments,
    WhereUsedCheck,
    where_used_checks_available,
)
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.engineering_search.models import SearchCoverage
from modelryx.services.ai_adapters import create_chat_adapter
from modelryx.services.ai_tool_protocol import ToolCall, ToolDefinition, ToolTurn
from pydantic import BaseModel, ConfigDict, ValidationError


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str


def config(provider="openai", **kwargs):
    return Settings(
        _env_file=None,
        ai_chat_provider=provider,
        ai_chat_model="test-model",
        ai_chat_api_key="key",
        **kwargs,
    )


def registry():
    result = Mock(spec=EngineeringToolRegistry)
    definition = ToolDefinition("search_items", "Search records", Arguments.model_json_schema())
    result.tools = {"search_items": RegisteredTool(definition, Arguments, Mock())}
    result.definitions = [definition]
    result.execute.return_value = EvidenceResult({"count": 1}, "One matching revision.")
    result.validate_context.return_value = {}
    return result


def call(call_id="c1", name="search_items", **arguments):
    return ToolCall(id=call_id, name=name, arguments=arguments or {"query": "housing"})


def adapter(*turns):
    result = Mock()
    result.initial_tool_messages.return_value = [{"role": "user", "content": "question"}]
    result.tool_turn.side_effect = list(turns)
    result.tool_result_messages.return_value = [{"role": "tool", "content": "result"}]
    return result


@pytest.mark.parametrize("provider", ["openai", "openai_compatible", "anthropic", "gemini"])
def test_native_round_trip_executes_tool_then_returns_grounded_answer(monkeypatch, provider):
    first = {
        "openai": {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "search_items",
                                    "arguments": '{"query":"housing"}',
                                },
                            }
                        ]
                    },
                }
            ]
        },
        "anthropic": {
            "stop_reason": "tool_use",
            "content": [
                {
                    "type": "tool_use",
                    "id": "c1",
                    "name": "search_items",
                    "input": {"query": "housing"},
                },
            ],
        },
        "gemini": {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "role": "model",
                        "parts": [
                            {
                                "functionCall": {
                                    "name": "search_items",
                                    "args": {"query": "housing"},
                                    "id": "c1",
                                },
                                "thoughtSignature": "opaque-signature",
                            }
                        ],
                    },
                }
            ]
        },
    }
    final = {
        "openai": {
            "choices": [
                {"finish_reason": "stop", "message": {"content": "One matching revision. [T1]"}}
            ]
        },
        "anthropic": {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "One matching revision. [T1]"}],
        },
        "gemini": {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": "One matching revision. [T1]"}]},
                }
            ]
        },
    }
    protocol = "openai" if provider == "openai_compatible" else provider
    responses = iter([first[protocol], final[protocol]])
    requests = []

    def urlopen(request, timeout):
        assert 0 < timeout <= 30
        requests.append(json.loads(request.data))
        return io.BytesIO(json.dumps(next(responses)).encode())

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    settings = config(provider, ai_chat_base_url="https://test.invalid/v1")
    tools = registry()
    run = run_tool_loop(create_chat_adapter(settings), tools, settings, "Find housing", {})
    assert run.answer == "One matching revision. [T1]"
    assert not run.warnings
    assert tools.execute.call_args.args[0] == "search_items"
    assert tools.execute.call_args.args[1].query == "housing"
    assert run.executions[0].status == "COMPLETED"
    if protocol == "openai":
        assert requests[0]["tool_choice"] == "required"
        assert requests[1]["messages"][-1]["tool_call_id"] == "c1"
        assert json.loads(requests[1]["messages"][-1]["content"])["evidence_id"] == "T1"
    elif protocol == "anthropic":
        assert requests[0]["tool_choice"]["type"] == "any"
        assert requests[1]["messages"][-1]["content"][0]["tool_use_id"] == "c1"
    else:
        assert requests[0]["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"
        assert requests[1]["contents"][-2]["parts"][0]["thoughtSignature"] == "opaque-signature"
        response = requests[1]["contents"][-1]["parts"][0]["functionResponse"]
        assert response["name"] == "search_items" and response["id"] == "c1"


@pytest.mark.parametrize(
    "bad_call",
    [
        call(name="delete_item"),
        call(query="housing", tenant_id="foreign"),
        call(query=123),
        call(query="x" * 17000),
        call(query=float("nan")),
    ],
)
def test_unadvertised_tools_invalid_scope_and_oversized_args_never_execute(bad_call):
    tools = registry()
    model = adapter(ToolTurn("", [bad_call]), ToolTurn("No results"))
    run = run_tool_loop(model, tools, config(), "question", {})
    tools.execute.assert_not_called()
    assert run.executions[0].status == "FAILED"
    output = model.tool_result_messages.call_args.args[1][0]
    assert output.is_error and output.result["code"] == "invalid_tool_or_arguments"
    assert "No verified" in run.answer


def test_tool_can_correct_an_invalid_call_within_budget():
    tools = registry()
    model = adapter(
        ToolTurn("", [call(name="bad")]), ToolTurn("", [call("c2")]), ToolTurn("One match [T1]")
    )
    run = run_tool_loop(model, tools, config(), "question", {})
    assert run.answer == "One match [T1]"
    assert [item.status for item in run.executions] == ["FAILED", "COMPLETED"]
    tools.execute.assert_called_once()


@pytest.mark.parametrize("answer", ["Invented result", "Invented citation [T99]"])
def test_invalid_final_citations_fall_back_to_server_summary(answer):
    run = run_tool_loop(
        adapter(ToolTurn("", [call()]), ToolTurn(answer)), registry(), config(), "question", {}
    )
    assert run.answer == "[T1] One matching revision."
    assert run.warnings


def test_provider_failure_after_tool_keeps_verified_evidence():
    model = adapter(ToolTurn("", [call()]), HTTPException(502, "provider failed"))
    run = run_tool_loop(model, registry(), config(), "question", {})
    assert run.answer == "[T1] One matching revision."
    assert "unavailable" in run.warnings[0]


def test_denied_item_is_not_sent_to_provider_or_returned():
    tools = registry()
    tools.execute.side_effect = HTTPException(404, "secret item number")
    model = adapter(ToolTurn("", [call()]), ToolTurn("Invented secret [T1]"))
    run = run_tool_loop(model, tools, config(), "question", {})
    output = model.tool_result_messages.call_args.args[1][0]
    assert output.is_error and output.result["code"] == "tool_unavailable"
    assert "secret" not in json.dumps(output.result)
    assert "secret" not in run.answer
    assert run.references == []


def test_revoked_or_changed_sources_remove_previously_retrieved_data():
    tools = registry()
    # Initial verification and first result succeed, subsequent verification fails.
    tools.verify.side_effect = [
        None,
        None,
        HTTPException(404, "revoked"),
        HTTPException(404, "revoked"),
    ]
    model = adapter(ToolTurn("", [call()]))
    run = run_tool_loop(model, tools, config(), "question", {})
    assert "no longer available" in run.answer
    assert run.references == [] and "One matching" not in run.answer
    assert model.tool_turn.call_count == 1


def test_batch_over_call_limit_executes_nothing():
    tools = registry()
    run = run_tool_loop(
        adapter(ToolTurn("", [call(), call("c2")])),
        tools,
        config(ai_tool_max_calls=1),
        "question",
        {},
    )
    tools.execute.assert_not_called()
    assert "call limit" in run.warnings[0]


def test_round_limit_stops_repeated_tool_requests():
    tools = registry()
    model = adapter(
        ToolTurn("", [call()]), ToolTurn("", [call("c2")]), ToolTurn("", [call("c3")])
    )
    run = run_tool_loop(model, tools, config(ai_tool_max_rounds=2), "question", {})
    # The extra answer turn's tool calls never run.
    assert tools.execute.call_count == 2 and "round limit" in run.warnings[0]
    assert model.tool_turn.call_count == 3


def test_round_limit_gives_the_model_one_answer_turn_without_tools():
    tools = registry()
    model = adapter(
        ToolTurn("", [call()]), ToolTurn("", [call("c2")]), ToolTurn("One match [T1].")
    )
    run = run_tool_loop(model, tools, config(ai_tool_max_rounds=2), "question", {})
    assert run.answer == "One match [T1]." and not run.warnings
    assert tools.execute.call_count == 2
    assert model.tool_turn.call_args.kwargs["require_tool"] is False


def test_round_limit_answer_turn_still_needs_valid_citations():
    model = adapter(ToolTurn("", [call()]), ToolTurn("", [call("c2")]), ToolTurn("Invented [T9]"))
    run = run_tool_loop(model, registry(), config(ai_tool_max_rounds=2), "question", {})
    assert "round limit" in run.warnings[0] and "Invented" not in run.answer


def test_round_limit_without_evidence_gets_no_answer_turn():
    model = adapter(ToolTurn("", [call(name="bad")]), ToolTurn("", [call("c2", name="bad")]))
    run = run_tool_loop(model, registry(), config(ai_tool_max_rounds=2), "question", {})
    assert model.tool_turn.call_count == 2 and "No verified" in run.answer


def test_rejected_arguments_tell_the_model_where_without_the_values():
    tools = registry()
    model = adapter(
        ToolTurn("", [call(query=123, secret_field="classified")]), ToolTurn("No results")
    )
    run = run_tool_loop(model, tools, config(), "question", {})
    output = model.tool_result_messages.call_args.args[1][0]
    problems = output.result["problems"]
    assert any(problem.startswith("query:") for problem in problems)
    assert any(problem.startswith("secret_field:") for problem in problems)
    assert "123" not in json.dumps(problems) and "classified" not in json.dumps(problems)
    assert run.executions[0].summary["problems"] == problems
    unknown = adapter(ToolTurn("", [call(name="delete_item")]), ToolTurn("No results"))
    run_tool_loop(unknown, registry(), config(), "question", {})
    assert unknown.tool_result_messages.call_args.args[1][0].result["problems"] == ["unknown tool"]


def test_tool_results_before_the_last_round_ask_for_the_answer():
    from modelryx.assistant.tool_loop import FINAL_TURN_NOTE

    tools = registry()
    model = adapter(
        ToolTurn("", [call()]), ToolTurn("", [call("c2")]), ToolTurn("Answer [T2].", [])
    )
    run = run_tool_loop(model, tools, config(ai_tool_max_rounds=3), "question", {})

    first, second = (args.args[1] for args in model.tool_result_messages.call_args_list)
    assert "note" not in first[0].result
    assert second[0].result["note"] == FINAL_TURN_NOTE
    assert run.answer == "Answer [T2]." and not run.warnings


def test_replayed_call_id_is_rejected():
    tools = registry()
    run = run_tool_loop(
        adapter(ToolTurn("", [call()]), ToolTurn("", [call()])), tools, config(), "question", {}
    )
    tools.execute.assert_called_once()
    assert "Duplicate" in run.warnings[0]


def test_deadline_prevents_tool_execution_after_slow_provider(monkeypatch):
    current = [100.0]
    monkeypatch.setattr("modelryx.assistant.tool_loop.time.monotonic", lambda: current[0])
    model = adapter()

    def slow_turn(**kwargs):
        current[0] += 31
        return ToolTurn("", [call()])

    model.tool_turn.side_effect = slow_turn
    tools = registry()
    run = run_tool_loop(model, tools, config(), "question", {})
    tools.execute.assert_not_called()
    assert "deadline" in run.warnings[0]


@pytest.mark.parametrize(
    "search_request",
    [
        {"limit": 21},
        {"offset": 1001},
        {"similarity": {"source_revision_id": str(uuid.uuid4())}},
        {"include_facets": True},
        {"tenant_id": "foreign"},
    ],
)
def test_domain_search_rejects_unsupported_or_unbounded_options(search_request):
    with pytest.raises(ValidationError):
        SearchArguments(request=search_request)


def test_search_defaults_are_bounded_and_expose_limits_in_schema():
    assert SearchArguments(request={}).request.limit == 20
    schema = SearchArguments.model_json_schema()["$defs"]["ToolSearchRequest"]
    assert schema["properties"]["limit"]["maximum"] == 20


@pytest.mark.parametrize(
    "changes", [{"scope": "all"}, {"depth": 6}, {"depth": True}, {"actor": "admin"}]
)
def test_where_used_requires_a_valid_scope_and_bounded_depth(changes):
    with pytest.raises(ValidationError):
        WhereUsedArguments.model_validate(
            {"item_id": uuid.uuid4(), "revision_id": uuid.uuid4(), "scope": "current", **changes}
        )


def test_where_used_limits_results_and_rechecks_assembly_paths(monkeypatch):
    import modelryx.assistant.tools as domain
    from modelryx.models.schemas import WhereUsedPathSegmentResponse

    db, principal = MagicMock(), Principal("reader", "Reader", ("reader",))
    args = WhereUsedArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4(), scope="released")
    item = SimpleNamespace(id=args.item_id, part_number="BEARING")
    revision = SimpleNamespace(id=args.revision_id, revision_code="A")
    db.get.return_value = item
    authorize = Mock(return_value=revision)
    monkeypatch.setattr(domain, "readable_item_revision", authorize)
    monkeypatch.setattr(domain, "latest_content_snapshot_id", lambda *_: None)
    rows = []
    for index in range(13):
        parent = SimpleNamespace(id=uuid.uuid4(), part_number=f"ASSY-{index:02}")
        parent_revision = SimpleNamespace(id=uuid.uuid4(), revision_code="B")
        segment = WhereUsedPathSegmentResponse(
            occurrence_id=uuid.uuid4(),
            occurrence_key="bearing:1",
            quantity=2,
            parent_item_id=parent.id,
            parent_revision_id=parent_revision.id,
            child_item_id=item.id,
            child_revision_id=revision.id,
        )
        rows.append(
            SimpleNamespace(
                parent_part=parent,
                parent_revision=parent_revision,
                direct=True,
                depth=1,
                occurrence_count=1,
                total_quantity=2,
                paths=[[segment]],
            )
        )
    traversal = Mock(return_value=(rows, ["Legacy baseline warning"]))
    monkeypatch.setattr(domain, "find_where_used", traversal)

    tools = EngineeringToolRegistry(db, principal)
    result = tools.get_where_used(args)
    authorize.assert_called_once_with(db, item.id, revision.id, principal)
    traversal.assert_called_once_with(db, principal, [revision], 5, "released")
    assert result.data["matched_assembly_revisions"] == 13
    assert len(result.data["assemblies"]) == 12
    assert result.data["assemblies"][0]["total_quantity"] == 2
    assert result.data["truncated"] and result.data["warnings"] == ["Legacy baseline warning"]
    assert result.references[0].item_id == item.id
    assert result.actions[1].revision_id == rows[0].parent_revision.id
    stored = [result.where_used_check.stored()]
    assert where_used_checks_available(db, principal, stored)
    # A replaced occurrence invalidates the evidence even if the aggregate is unchanged.
    rows[0].paths[0][0].occurrence_id = uuid.uuid4()
    assert not where_used_checks_available(db, principal, stored)
    with pytest.raises(HTTPException, match="Assembly usage changed"):
        tools.verify([result])


@pytest.mark.parametrize("final_citation", ["T1", "T2"])
def test_compound_tool_answer_requires_where_used_citation(final_citation):
    tools = registry()
    args = WhereUsedArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4(), scope="current")
    tools.tools["get_where_used"] = EngineeringToolRegistry(Mock(), Mock()).tools["get_where_used"]
    tools.execute.side_effect = [
        EvidenceResult({}, "Found one bearing."),
        EvidenceResult(
            {}, "The bearing is used in MOTOR-1.", where_used_check=WhereUsedCheck(args, "test")
        ),
    ]
    model = adapter(
        ToolTurn("", [call()]),
        ToolTurn("", [call("c2", "get_where_used", **args.model_dump(mode="json"))]),
        ToolTurn(f"Verified assembly usage. [{final_citation}]"),
    )
    run = run_tool_loop(
        model,
        tools,
        config(),
        "Find bearings and where they are used.",
        {},
        require_where_used=True,
    )
    assert len(run.where_used_checks) == 1 and len(run.executions) == 2
    if final_citation == "T2":
        assert run.answer == "Verified assembly usage. [T2]"
    else:
        assert "[T2] The bearing is used in MOTOR-1." in run.answer
        assert run.warnings == ["The model answer lacked a citation for assembly usage."]


@pytest.mark.parametrize("invalid", [None, "scope", "revision", "same_batch", "unlisted_tool"])
def test_assembly_impact_only_checks_prior_search_matches_in_selected_scope(invalid):
    tools = registry()
    domain = EngineeringToolRegistry(Mock(), Mock())
    tools.tools.update(
        {name: tool for name, tool in domain.tools.items() if name != "search_items"}
    )
    tools.definitions = [tool.definition for tool in tools.tools.values()]
    args = WhereUsedArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4(), scope="released")
    calls = args.model_dump(mode="json")
    if invalid == "scope":
        calls["scope"] = "current"
    elif invalid == "revision":
        calls["revision_id"] = str(uuid.uuid4())
    lookup = (
        call("c2", "get_item_revision", item_id=calls["item_id"], revision_id=calls["revision_id"])
        if invalid == "unlisted_tool"
        else call("c2", "get_where_used", **calls)
    )
    search = EvidenceResult(
        {},
        "Two matching revisions.",
        versions=[(args.item_id, args.revision_id, None), (uuid.uuid4(), uuid.uuid4(), None)],
    )
    usage = EvidenceResult({}, "Usage confirmed.", where_used_check=WhereUsedCheck(args, "test"))
    tools.execute.side_effect = [search, usage]
    turns = (
        [ToolTurn("", [call(), lookup])]
        if invalid == "same_batch"
        else [ToolTurn("", [call()]), ToolTurn("", [lookup])]
    )
    model = adapter(*turns, ToolTurn("The revision is used. [T2]"))
    result = run_tool_loop(model, tools, config(), "Find bearings", {}, assembly_scope="released")

    assert json.loads(model.initial_tool_messages.call_args.args[0])["assembly_scope"] == "released"
    advertised = model.tool_turn.call_args_list[0].kwargs["tools"]
    assert {tool.name for tool in advertised} == {"search_items", "get_where_used"}
    if invalid is None:
        assert tools.execute.call_count == 2
        assert result.evidence == [("T1", search), ("T2", usage)]
        assert result.answer == "The revision is used. [T2]"
        checked_count = 1
    else:
        assert tools.execute.call_count == 1
        assert result.evidence == [("T1", search)]
        assert result.executions[-1].status == "FAILED"
        assert "Assembly usage could not be verified." in result.answer
        checked_count = 0
    assert (
        f"Assembly usage was checked for {checked_count} of 2 retrieved revisions."
        in result.warnings
    )


def test_completed_assembly_impact_needs_only_search_and_where_used_model_turns():
    tools = registry()
    tools.tools["get_where_used"] = EngineeringToolRegistry(Mock(), Mock()).tools["get_where_used"]
    tools.definitions = [tool.definition for tool in tools.tools.values()]
    args = WhereUsedArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4(), scope="current")
    tools.execute.side_effect = [
        EvidenceResult({}, "Matching revision", versions=[(args.item_id, args.revision_id, None)]),
        EvidenceResult({}, "Verified usage", where_used_check=WhereUsedCheck(args, "verified")),
    ]
    model = adapter(
        ToolTurn("", [call()]),
        ToolTurn("", [call("usage", "get_where_used", **args.model_dump(mode="json"))]),
    )
    result = run_tool_loop(model, tools, config(), "Find bearing", {}, assembly_scope="current")
    assert model.tool_turn.call_count == 2
    assert result.answer == "[T1] Matching revision\n[T2] Verified usage"
    assert result.warnings == []


@pytest.mark.parametrize("retain", [False, True])
def test_global_assembly_query_returns_linked_tool_sources_and_respects_save_opt_in(
    monkeypatch, retain
):
    import modelryx.api.ai as api

    part = AssistantReference(
        type="REVISION",
        item_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        item_number="BRG-23",
        revision_code="A",
        label="BRG-23 revision A",
    )
    assembly = AssistantReference(
        type="ASSEMBLY",
        item_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        item_number="MOTOR",
        revision_code="B",
        label="MOTOR revision B",
    )
    search = EvidenceResult(
        {},
        "Part search",
        [part.model_copy(update={"type": "SEARCH_RESULT"})],
        versions=[(part.item_id, part.revision_id, None)],
    )
    check = WhereUsedCheck(
        WhereUsedArguments(item_id=part.item_id, revision_id=part.revision_id, scope="current"),
        "verified",
    )
    result = EvidenceResult(
        {
            "assemblies": [
                {
                    **assembly.model_dump(mode="json"),
                    "direct": True,
                    "total_quantity": 2,
                }
            ],
            "item_number": part.item_number,
            "revision_code": part.revision_code,
            "matched_assembly_revisions": 1,
            "truncated": False,
            "warnings": [],
        },
        "Assembly usage",
        [part, assembly],
        where_used_check=check,
    )
    run = ToolRun(
        "There are 999 parent assemblies. [T2]",
        where_used_checks=[check],
        evidence=[("T1", search), ("T2", result)],
    )
    db, principal = Mock(), Principal("reader", "Reader", ("reader",))
    loop = Mock(return_value=run)
    capture = Mock()
    save = Mock(side_effect=lambda *args, **kwargs: args[5])
    monkeypatch.setattr(
        api, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True, chat_adapter=Mock())
    )
    monkeypatch.setattr(api, "run_tool_loop", loop)
    monkeypatch.setattr(api, "capture_assembly_impact", capture)
    monkeypatch.setattr(api, "retain_query", save)
    response = api.query_modelryx(
        api.AiQueryRequest(
            question="Find bearings", assembly_scope="current", retain_for_feedback=retain
        ),
        Mock(),
        db,
        principal,
        config(ai_tool_calling_enabled=True),
    )
    assert response.assembly_scope == "current" and response.answer.endswith("[T2]")
    assert "1 assembly revision found" in response.answer
    assert "999" not in response.answer
    assert [(source.label, source.revision_id) for source in response.sources] == [
        ("T1", part.revision_id),
        ("T2", part.revision_id),
        ("T2", assembly.revision_id),
    ]
    assert "Recorded quantity 2" in response.sources[2].excerpt
    assert response.assembly_impact_matches[0].usage.assemblies[0].total_quantity == 2
    assert loop.call_args.kwargs["assembly_scope"] == "current"
    assert capture.called is retain and save.called is retain
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_assembly_impact_groups_exact_checked_and_unchecked_revisions():
    from modelryx.assistant.assembly_impact import describe_assembly_impact, group_assembly_impact

    item_id = uuid.uuid4()
    references = [
        AssistantReference(
            type="SEARCH_RESULT",
            item_id=item_id,
            revision_id=uuid.uuid4(),
            item_number="BEARING",
            revision_code=code,
            label=f"BEARING revision {code}",
        )
        for code in ("A", "B", "C")
    ]
    run = ToolRun(
        "That part is in production.",
        evidence=[
            ("T1", EvidenceResult({}, "Search", references)),
        ],
    )
    for ref, evidence_id, depth, partial in (
        (references[0], "T2", 1, True),
        (references[0], "T3", 5, False),
        (references[1], "T4", 1, True),
    ):
        check = WhereUsedCheck(
            WhereUsedArguments(
                item_id=item_id, revision_id=ref.revision_id, scope="released", depth=depth
            ),
            "verified",
        )
        run.evidence.append(
            (
                evidence_id,
                EvidenceResult(
                    {
                        "truncated": partial,
                        "warnings": [],
                        "matched_assembly_revisions": 0,
                        "assemblies": [],
                    },
                    "Usage",
                    where_used_check=check,
                ),
            )
        )
    run.evidence.append(("T5", EvidenceResult({}, "Repeated search", references)))

    first, second, third = matches = group_assembly_impact(run)
    assert first.revision_id == references[0].revision_id
    assert first.usage.evidence_id == "T3" and not first.usage.partial
    assert second.revision_id == references[1].revision_id and second.usage.partial
    assert third.revision_id == references[2].revision_id and third.usage is None
    assert all(match.search_evidence_id == "T1" for match in matches)
    answer = describe_assembly_impact(matches, "released", unverified=False)
    assert "Checked 2 of 3" in answer
    assert "no recorded use found. [T3]" in answer
    assert "no use verified within the available coverage. [T4]" in answer
    assert "production" not in answer


@pytest.mark.parametrize("limits", [{"ai_tool_max_calls": 1}, {"ai_tool_max_rounds": 1}])
def test_global_assembly_query_rejects_limits_that_prevent_dependent_tools(monkeypatch, limits):
    import modelryx.api.ai as api

    loop = Mock()
    monkeypatch.setattr(api, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True))
    monkeypatch.setattr(api, "run_tool_loop", loop)
    with pytest.raises(HTTPException, match="Assembly impact search is unavailable"):
        api.query_modelryx(
            api.AiQueryRequest(question="Find bearings", assembly_scope="released"),
            Mock(),
            Mock(),
            Principal("reader", "Reader", ("reader",)),
            config(ai_tool_calling_enabled=True, **limits),
        )
    loop.assert_not_called()


@pytest.mark.parametrize("scope", ["current", "released"])
def test_exact_assembly_lookup_uses_number_and_scope_without_a_provider(monkeypatch, scope):
    import modelryx.api.ai as api

    match = AssistantReference(
        type="SEARCH_RESULT",
        item_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        item_number="A",
        revision_code="B",
        label="A revision B",
    )
    search = EvidenceResult(
        {"total": 1, "warnings": [], "truncated": False},
        "Search",
        [match],
        versions=[(match.item_id, match.revision_id, None)],
    )
    check = WhereUsedCheck(
        WhereUsedArguments(item_id=match.item_id, revision_id=match.revision_id, scope=scope),
        "verified",
    )
    usage = EvidenceResult(
        {"warnings": [], "truncated": False, "matched_assembly_revisions": 0, "assemblies": []},
        "Usage",
        where_used_check=check,
    )
    tools = Mock()
    tools.execute.side_effect = [search, usage]
    gateway = Mock(side_effect=AssertionError("An exact lookup must not contact the provider"))
    monkeypatch.setattr(api, "AiGateway", gateway)
    monkeypatch.setattr(api, "EngineeringToolRegistry", lambda *_: tools)
    db = Mock()
    response = api.query_modelryx(
        api.AiQueryRequest(question="  a  ", assembly_scope=scope, assembly_lookup="part_number"),
        Mock(),
        db,
        Principal("reader", "Reader", ("reader",)),
        config(ai_tool_calling_enabled=False, ai_tool_max_calls=1, ai_tool_max_rounds=1),
    )
    search_call, usage_call = tools.execute.call_args_list
    assert search_call.args[0] == "search_items"
    assert search_call.args[1].request.filters.identifiers == ["a"]
    assert search_call.args[1].request.text.terms == []
    assert usage_call.args[:2] == ("get_where_used", check.arguments)
    assert tools.verify.call_args.args == ([search, usage],)
    assert response.conversation_id is None and response.assembly_scope == scope
    assert response.assembly_impact_coverage.status == "complete"
    assert response.assembly_impact_matches[0].usage.assemblies == []
    assert "no recorded use found" in response.answer
    gateway.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize("total", [0, 2])
def test_exact_lookup_avoids_a_guessed_revision_when_search_is_empty_or_ambiguous(total):
    from modelryx.assistant.assembly_impact import lookup_assembly_impact_by_part_number

    tools = Mock()
    search = EvidenceResult(
        {"total": total, "warnings": [], "truncated": False},
        "Search",
        versions=[(uuid.uuid4(), uuid.uuid4(), None) for _ in range(total)],
    )
    tools.execute.return_value = search
    run = lookup_assembly_impact_by_part_number(tools, "ABC-100", "current", 30)
    assert [call.name for call in run.executions] == ["search_items"]
    assert bool(run.warnings) is (total == 2)
    tools.execute.assert_called_once()


def test_exact_lookup_returns_search_only_on_usage_error_and_discards_stale_evidence():
    from modelryx.assistant.assembly_impact import lookup_assembly_impact_by_part_number

    tools = Mock()
    search = EvidenceResult(
        {"total": 1, "warnings": [], "truncated": False},
        "Search",
        versions=[(uuid.uuid4(), uuid.uuid4(), None)],
    )
    tools.execute.side_effect = [search, HTTPException(404)] * 2
    run = lookup_assembly_impact_by_part_number(tools, "ABC-100", "released", 30)
    assert run.evidence == [("T1", search)] and run.where_used_checks == []
    assert [execution.status for execution in run.executions] == ["COMPLETED", "FAILED"]

    tools.verify.side_effect = HTTPException(409, "Source changed")
    stale = lookup_assembly_impact_by_part_number(tools, "ABC-100", "released", 30)
    assert stale.evidence == [] and stale.where_used_checks == []
    assert stale.warnings == ["Engineering sources changed. Retry the lookup."]


@pytest.mark.parametrize(
    "question, options",
    [
        ("ABC-100", {"assembly_lookup": "part_number"}),
        ("   ", {"assembly_scope": "current", "assembly_lookup": "part_number"}),
        ("A" * 101, {"assembly_scope": "current", "assembly_lookup": "part_number"}),
        ("A", {"assembly_scope": "current"}),
    ],
)
def test_exact_lookup_validates_scope_and_distinct_prompt_limits(question, options):
    from modelryx.api.ai import AiQueryRequest

    with pytest.raises(ValidationError):
        AiQueryRequest(question=question, **options)


@pytest.mark.parametrize(
    "state, status, counts",
    [
        ("no_evidence", "unverified", (0, 0)),
        ("no_matches", "complete", (0, 0)),
        ("all_checked", "complete", (1, 1)),
        ("unchecked", "partial", (2, 1)),
        ("limited_traversal", "partial", (1, 1)),
    ],
)
def test_assembly_impact_coverage_comes_from_verified_search_and_usage(state, status, counts):
    from modelryx.assistant.assembly_impact import assembly_impact_coverage

    args = WhereUsedArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4(), scope="current")
    run = ToolRun("Provider answer")
    if state != "no_evidence":
        matches = [] if state == "no_matches" else [(args.item_id, args.revision_id, None)]
        if state == "unchecked":
            matches.append((uuid.uuid4(), uuid.uuid4(), None))
        run.evidence.append(("T1", EvidenceResult({}, "Search", versions=matches)))
    if state in {"all_checked", "unchecked", "limited_traversal"}:
        check = WhereUsedCheck(args, "test")
        run.where_used_checks.append(check)
        run.evidence.append(
            (
                "T2",
                EvidenceResult(
                    {"truncated": state == "limited_traversal"},
                    "Usage",
                    where_used_check=check,
                ),
            )
        )
    coverage = assembly_impact_coverage(run)
    assert coverage.status == status
    assert (coverage.retrieved_revisions, coverage.checked_revisions) == counts


def test_assembly_impact_manifest_rechecks_the_saved_where_used_paths(monkeypatch):
    from modelryx.assistant import query_feedback

    db, principal = Mock(), Principal("reader", "Reader", ("reader",))
    args = WhereUsedArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4(), scope="released")
    check = WhereUsedCheck(args, "fingerprint")
    source = {
        "item_id": str(args.item_id),
        "revision_id": str(args.revision_id),
        "snapshot_id": None,
    }
    run = ToolRun(
        "Assembly usage",
        where_used_checks=[check],
        evidence=[
            ("T1", EvidenceResult({}, "Usage", versions=[(args.item_id, args.revision_id, None)]))
        ],
    )
    monkeypatch.setattr(query_feedback, "batch_sources", lambda *args, **kwargs: [source])
    monkeypatch.setattr(query_feedback, "versions_available", lambda *_: True)
    verify = Mock(return_value=True)
    monkeypatch.setattr(query_feedback, "where_used_checks_available", verify)
    manifest = query_feedback.capture_assembly_impact(db, principal, run)
    assert manifest["mode"] == "assembly_impact" and manifest["where_used_checks"] == [
        check.stored()
    ]
    assert query_feedback.evidence_available(db, principal, manifest)
    verify.assert_called_once_with(db, principal, [check.stored()])
    verify.return_value = False
    assert not query_feedback.evidence_available(db, principal, manifest)


def test_revision_handler_uses_existing_authorization_boundary(monkeypatch):
    import modelryx.assistant.tools as domain

    db = Mock()
    principal = Principal("reader", "Reader", ("reader",))
    args = RevisionArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4())
    authorize = Mock(side_effect=HTTPException(404, "Item revision not found"))
    monkeypatch.setattr(domain, "readable_item_revision", authorize)
    build = Mock()
    monkeypatch.setattr(domain, "build_revision_documents", build)
    with pytest.raises(HTTPException):
        EngineeringToolRegistry(db, principal).get_item_revision(args)
    authorize.assert_called_once_with(db, args.item_id, args.revision_id, principal)
    build.assert_not_called()


def test_search_handler_passes_principal_and_validated_request(monkeypatch):
    import modelryx.assistant.tools as domain

    db, principal = Mock(), Principal("reader", "Reader", ("reader",))
    args = SearchArguments(request={"filters": {"material_presence": "missing"}})
    execute = Mock(
        return_value=SimpleNamespace(
            interpretation=args.request,
            results=[],
            total=0,
            warnings=[],
            coverage=SearchCoverage(matched=0, excluded_unknown=2),
        )
    )
    monkeypatch.setattr(domain, "execute_search", execute)
    result = EngineeringToolRegistry(db, principal).search_items(args)
    execute.assert_called_once_with(db, principal, args.request)
    assert result.data["results"] == [] and result.data["total"] == 0
    assert result.data["warnings"] == [
        "Search omitted revisions with unknown values for a requested filter."
    ]


def test_context_ids_are_authorized_before_provider_use(monkeypatch):
    import modelryx.assistant.tools as domain

    authorize = Mock(side_effect=HTTPException(404, "Not found"))
    monkeypatch.setattr(domain, "readable_item_revision", authorize)
    context = AssistantContext.model_validate(
        {
            "item": {
                "item_id": str(uuid.uuid4()),
                "revision_id": str(uuid.uuid4()),
            }
        }
    )
    with pytest.raises(HTTPException):
        EngineeringToolRegistry(Mock(), Mock()).validate_context(context)
    authorize.assert_called_once()


@pytest.mark.parametrize(
    "question, requires_usage",
    [
        ("Find housing", False),
        ("Find housing and list released assemblies that use it", True),
    ],
)
def test_assistant_endpoint_persists_each_tool_execution(monkeypatch, question, requires_usage):
    import modelryx.api.assistant as api
    from modelryx.models import AiToolExecution

    db = Mock()
    db.scalars.return_value = []
    saved = []

    def add(row):
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()
        saved.append(row)

    db.add.side_effect = add
    model = adapter(ToolTurn("", [call()]), ToolTurn("One matching revision. [T1]"))
    monkeypatch.setattr(
        api, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True, chat_adapter=model)
    )
    monkeypatch.setattr(api, "EngineeringToolRegistry", lambda *args: registry())
    monkeypatch.setattr(api, "user_for_principal", lambda *args: SimpleNamespace(id=uuid.uuid4()))
    monkeypatch.setattr(api, "record_audit", Mock())
    response = api.create_assistant_message(
        AssistantMessageRequest(message=question, context=AssistantContext()),
        SimpleNamespace(state=SimpleNamespace(request_id="trace")),
        db,
        Principal("reader", "Reader", ("reader",)),
        config(ai_tool_calling_enabled=True),
    )
    assert response.trace_id == "trace"
    if requires_usage:
        # AI-05: with no part open, usage questions run as an assembly impact check.
        assert response.intent == "ASSEMBLY_IMPACT"
        assert response.assembly_impact.scope == "released"
        assert response.assembly_impact.matches == []
    else:
        assert response.intent == "TOOL_ASSISTED"
    executions = [row for row in saved if isinstance(row, AiToolExecution)]
    assert len(executions) == 1 and executions[0].tool_name == "search_items"
    assert executions[0].arguments_json == {"query": "housing"}
    assert executions[0].status == "COMPLETED"
    db.commit.assert_called_once()


@pytest.mark.parametrize(
    "question, expected_intent",
    [
        ("Show the BOM", "BOM_QUERY"),
        ("Which current assemblies use this revision?", "WHERE_USED"),
        ("Which released assemblies use this revision?", "WHERE_USED"),
    ],
)
def test_tool_mode_preserves_specialized_deterministic_handlers(
    monkeypatch, question, expected_intent
):
    import modelryx.api.assistant as api

    db = Mock()
    db.scalars.return_value = []
    db.add.side_effect = lambda row: setattr(row, "id", getattr(row, "id", None) or uuid.uuid4())
    monkeypatch.setattr(api, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True))
    monkeypatch.setattr(api, "user_for_principal", lambda *args: SimpleNamespace(id=uuid.uuid4()))
    monkeypatch.setattr(api, "record_audit", Mock())
    loop = Mock()
    monkeypatch.setattr(api, "run_tool_loop", loop)
    handler = Mock()
    handler.execute.return_value = (
        "get_bom",
        SimpleNamespace(
            answer="Recorded BOM",
            references=[],
            actions=[],
            summary={},
        ),
        1.0,
    )
    monkeypatch.setattr(api, "AssistantToolGateway", lambda *args: handler)
    response = api.create_assistant_message(
        AssistantMessageRequest(
            message=question, context=AssistantContext(item={"item_id": uuid.uuid4()})
        ),
        SimpleNamespace(state=SimpleNamespace(request_id="trace")),
        db,
        Principal("reader", "Reader", ("reader",)),
        config(ai_tool_calling_enabled=True),
    )
    assert response.intent == expected_intent and response.answer == "Recorded BOM"
    loop.assert_not_called()


def test_failed_tool_statement_rolls_back_savepoint(monkeypatch):
    db = Mock()
    transaction = Mock()
    db.begin_nested.return_value = transaction
    transaction.__enter__ = Mock(return_value=transaction)
    transaction.__exit__ = Mock(return_value=False)
    db.scalar.return_value = "0"
    tools = EngineeringToolRegistry(db, Mock())
    handler = Mock(side_effect=HTTPException(404, "not found"))
    tool = tools.tools["get_item_revision"]
    tools.tools["get_item_revision"] = RegisteredTool(tool.definition, tool.arguments, handler)
    args = RevisionArguments(item_id=uuid.uuid4(), revision_id=uuid.uuid4())
    with pytest.raises(HTTPException):
        tools.execute("get_item_revision", args, 2.5)
    assert db.execute.call_args.args[1]["timeout"] == "2500ms"
    assert transaction.__exit__.call_args.args[0] is HTTPException


@pytest.mark.parametrize(
    ("provider", "body"),
    [
        ("openai", {"choices": [{"finish_reason": "length", "message": {"tool_calls": []}}]}),
        (
            "openai",
            {
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "function": {"name": "search_items", "arguments": "not JSON"},
                                },
                            ]
                        },
                    }
                ]
            },
        ),
        ("anthropic", {"stop_reason": "max_tokens", "content": []}),
        (
            "anthropic",
            {
                "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "id": "c1", "name": "search_items", "input": []}],
            },
        ),
        ("gemini", {"candidates": [{"finishReason": "SAFETY"}]}),
        (
            "gemini",
            {
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {"functionCall": {"name": "search_items", "args": []}},
                            ]
                        },
                    }
                ]
            },
        ),
    ],
)
def test_malformed_tool_turn_never_executes_handler(monkeypatch, provider, body):
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
        lambda *args, **kwargs: io.BytesIO(
            json.dumps(body).encode(),
        ),
    )
    settings = config(provider)
    tools = registry()
    run = run_tool_loop(create_chat_adapter(settings), tools, settings, "question", {})
    tools.execute.assert_not_called()
    assert "No verified" in run.answer and run.warnings


def test_assembly_impact_answer_names_the_assemblies() -> None:
    from modelryx.assistant.assembly_impact import describe_assembly_impact
    from modelryx.assistant.models import AssemblyImpactMatch, AssemblyUsage, AssemblyUsageCheck

    def usage_row(number: str, direct: bool) -> AssemblyUsage:
        return AssemblyUsage(
            item_id=uuid.uuid4(),
            revision_id=uuid.uuid4(),
            item_number=number,
            revision_code="A",
            direct=direct,
            total_quantity=1,
        )

    match = AssemblyImpactMatch(
        item_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        item_number="KST-1005",
        revision_code="B",
        search_evidence_id="T1",
        usage=AssemblyUsageCheck(
            evidence_id="T2",
            depth=5,
            partial=False,
            assembly_revision_count=12,
            assemblies=[usage_row("KST-2001", True)]
            + [usage_row(f"KST-30{n:02d}", False) for n in range(11)],
        ),
    )

    answer = describe_assembly_impact([match], "current", unverified=False)

    assert (
        "KST-1005, revision B: 12 assembly revisions found: KST-2001 revision A (direct), "
        "KST-3000 revision A (indirect)"
    ) in answer
    assert "KST-3009 revision A (indirect)" not in answer
    assert "and 2 more. [T2]" in answer


def test_model_answer_keeps_only_the_references_it_names():
    def ref(number: str) -> AssistantReference:
        return AssistantReference(
            type="SEARCH_RESULT",
            item_id=uuid.uuid4(),
            revision_id=uuid.uuid4(),
            item_number=number,
            revision_code="A",
            label=f"{number} revision A",
        )

    tools = registry()
    tools.execute.return_value = EvidenceResult(
        {"count": 3},
        "Three matching revisions.",
        [ref("KST-1001"), ref("KST-1002"), ref("KST-1003")],
    )
    run = run_tool_loop(
        adapter(ToolTurn("", [call()]), ToolTurn("Only KST-1002 is steel [T1].", [])),
        tools,
        config(ai_claim_verifier_enabled=False),
        "question",
        {},
    )
    assert [reference.item_number for reference in run.references] == ["KST-1002"]

    # An answer that names none of them keeps every reference.
    tools.execute.return_value = EvidenceResult({"count": 1}, "One.", [ref("KST-1001")])
    run = run_tool_loop(
        adapter(ToolTurn("", [call()]), ToolTurn("One part matches [T1].", [])),
        tools,
        config(ai_claim_verifier_enabled=False),
        "question",
        {},
    )
    assert [reference.item_number for reference in run.references] == ["KST-1001"]
