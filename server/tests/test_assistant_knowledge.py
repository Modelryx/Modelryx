"""L1: answers grounded in the knowledge layer, and the model check of cited claims."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from modelryx.assistant.citation_check import CitationCheck, UnsupportedClaim
from modelryx.assistant.claim_verifier import SCHEMA_NAME, VERIFIER_SYSTEM, verify_claims
from modelryx.assistant.evaluation import load_eval_set, seed_dataset
from modelryx.assistant.knowledge import shares_question_terms
from modelryx.assistant.models import AssistantReference
from modelryx.assistant.tool_loop import NO_EVIDENCE_ANSWER, run_tool_loop
from modelryx.assistant.tools import EngineeringToolRegistry, EvidenceResult, RegisteredTool
from modelryx.core.auth import Principal
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import KnowledgeSource
from modelryx.services.ai_tool_protocol import ToolCall, ToolDefinition, ToolTurn
from pydantic import BaseModel, ConfigDict

EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"
TORQUE = "What torque should the Kestrel gearbox bracket fasteners get?"
TORQUE_TITLE = "Fastener torque procedure for Kestrel gearbox brackets"


@pytest.fixture(scope="module")
def principal():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
    return Principal("modelryx-evaluation", "Evaluation", ("administrator",))


def settings(**overrides):
    return get_settings().model_copy(update=overrides)


def scripted(*turns, verdicts=None):
    """A chat adapter that plays ``turns`` and answers the claim verifier with ``verdicts``."""
    adapter = Mock()
    adapter.initial_tool_messages.side_effect = lambda user: [{"role": "user", "content": user}]
    adapter.tool_turn.side_effect = list(turns)
    adapter.tool_result_messages.return_value = [{"role": "tool", "content": "result"}]
    adapter.complete.side_effect = lambda **kwargs: {
        "verdicts": [
            {"claim": claim["id"], "verdict": (verdicts or {}).get(claim["id"], "supported"),
             "reason": "not in the evidence"}
            for claim in json.loads(kwargs["user"])["claims"]
        ]
    }  # fmt: skip
    return adapter


def answer(text):
    return ToolTurn(text=text)


def tool(name, **arguments):
    return ToolTurn(text="", calls=[ToolCall(id=f"c-{name}", name=name, arguments=arguments)])


def first_prompt(adapter):
    return json.loads(adapter.initial_tool_messages.call_args.args[0])


# --------------------------------------------------------------------------- knowledge tool


def test_search_knowledge_returns_authorized_passages_as_sources(principal):
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        arguments = registry.tools["search_knowledge"].arguments.model_validate(
            {"query": "torque Kestrel bracket fasteners", "source_types": ["PROCEDURE"]}
        )
        result = registry.execute("search_knowledge", arguments, 10)
        registry.verify([result])
        titles = [row["title"] for row in result.data["passages"]]
        assert titles[0] == TORQUE_TITLE
        passage = result.data["passages"][0]
        assert passage["source_type"] == "PROCEDURE" and passage["section"] == "Torque values"
        assert "9.5 Nm" in passage["excerpt"]
        assert result.sources[0].title == TORQUE_TITLE
        assert result.knowledge_versions and not result.references
        with pytest.raises(ValueError):
            registry.tools["search_knowledge"].arguments.model_validate(
                {"query": "torque", "source_types": ["SECRET"]}
            )


def test_item_linked_knowledge_links_the_revision(principal):
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        arguments = registry.tools["search_knowledge"].arguments.model_validate(
            {"query": "Heron support bracket material change", "source_types": ["CHANGE_NOTICE"]}
        )
        result = registry.execute("search_knowledge", arguments, 10)
        assert result.sources[0].title.startswith("CN-0417")
        assert [ref.item_number for ref in result.references] == ["HRN-1010"]


@pytest.mark.parametrize("change", ["content", "withdrawn", "stale"])
def test_changed_knowledge_fails_verification(principal, change):
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        arguments = registry.tools["search_knowledge"].arguments.model_validate(
            {"query": "Wren valve O-rings storage", "source_types": ["BEST_PRACTICE"]}
        )
        result = registry.execute("search_knowledge", arguments, 10)
        source = db.get(KnowledgeSource, result.sources[0].source_id)
        if change == "content":
            source.content_hash = "0" * 64
        elif change == "withdrawn":
            source.status = "WITHDRAWN"
        else:
            source.is_stale = True
        db.flush()
        with pytest.raises(HTTPException) as raised:
            registry.verify([result])
        assert raised.value.status_code == 409
        db.rollback()


@pytest.mark.parametrize(
    ("question", "passage", "expected"),
    [
        (TORQUE, "Torque the M6 fasteners on Kestrel gearbox brackets", True),
        ("What material is KST-1001 made of?", "CN-0417 bracket material change", False),
        ("Why?", "Why the bracket changed", False),
        ("porosity", "Porosity near the bosses", True),
    ],
)
def test_grounding_needs_shared_question_terms(question, passage, expected):
    assert shares_question_terms(question, passage) is expected


# --------------------------------------------------------------------------- grounding


def test_matching_knowledge_is_grounded_before_the_first_turn(principal):
    adapter = scripted(
        tool("search_knowledge", query="Kestrel bracket fastener torque"),
        answer("Torque the M6 fasteners on Kestrel gearbox brackets to 9.5 Nm [T1]."),
    )
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        run = run_tool_loop(adapter, registry, get_settings(), TORQUE, {})
    prompt = first_prompt(adapter)
    assert prompt["knowledge"]["evidence_id"] == "T1"
    assert prompt["knowledge"]["data"]["passages"][0]["title"] == TORQUE_TITLE
    # Grounded knowledge does not replace the first tool call.
    assert adapter.tool_turn.call_args_list[0].kwargs["require_tool"] is True
    assert [(row.name, row.arguments.get("automatic")) for row in run.executions] == [
        ("search_knowledge", True),
        ("search_knowledge", None),
    ]
    # Only passages of evidence the answer cites are listed, with the evidence ID.
    assert {source.evidence_id for source in run.sources} == {"T1"}
    assert TORQUE_TITLE in {source.title for source in run.sources}
    assert run.citation_check["model_check"]["status"] == "checked"
    assert not run.warnings


@pytest.mark.parametrize(
    ("question", "overrides"),
    [
        ("What material is KST-1001 made of?", {}),
        # A change request gets the read-only explanation, not related knowledge.
        ("Change the material of the Heron conveyor support bracket", {}),
        (TORQUE, {"ai_knowledge_grounding_enabled": False}),
    ],
)
def test_no_grounding_without_matching_knowledge_or_when_disabled(principal, question, overrides):
    adapter = scripted(answer("Nothing to report."))
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        run = run_tool_loop(adapter, registry, settings(**overrides), question, {})
    assert "knowledge" not in first_prompt(adapter)
    assert run.executions == [] and run.answer == NO_EVIDENCE_ANSWER


def test_grounded_knowledge_alone_is_not_presented_as_an_answer(principal):
    # The model skips the tools and answers without a citation.
    adapter = scripted(answer("Use 9.5 Nm."))
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        run = run_tool_loop(adapter, registry, get_settings(), TORQUE, {})
    assert run.answer == NO_EVIDENCE_ANSWER and run.sources == []
    assert run.warnings == ["The model answer lacked valid evidence citations."]


def test_assembly_impact_questions_are_not_grounded(principal):
    adapter = scripted(answer("None."))
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal, get_settings())
        run_tool_loop(adapter, registry, get_settings(), TORQUE, {}, assembly_scope="current")
    assert "knowledge" not in first_prompt(adapter)


# --------------------------------------------------------------------------- claim verifier


def evidence(data, summary="Search found 2 revisions."):
    ref = AssistantReference(
        type="SEARCH_RESULT",
        item_id="00000000-0000-0000-0000-000000000001",
        item_number="KST-1001",
        label="KST-1001 revision A",
    )
    return EvidenceResult(data=data, summary=summary, references=[ref])


def test_verifier_sends_only_cited_claims_the_rules_did_not_flag():
    adapter = scripted(verdicts={"C2": "unsupported"})
    rule_check = CitationCheck(
        unsupported=[
            UnsupportedClaim("KST-1001 weighs 9 kg [T1].", ["T1"], ["9 kg"], "unsupported")
        ]
    )
    text = (
        "KST-1001 weighs 9 kg [T1]. The search found two brackets [T1]. "
        "Both are steel [T1]. Ask again later.\nThanks!"
    )
    record = verify_claims(
        adapter, text, [("T1", evidence({"results": ["a", "b"]}))], rule_check, lambda: 20
    )
    kwargs = adapter.complete.call_args.kwargs
    assert kwargs["system"] == VERIFIER_SYSTEM and kwargs["schema_name"] == SCHEMA_NAME
    sent = json.loads(kwargs["user"])
    # The flagged claim and the uncited sentences are not sent; "Ask again later." takes the
    # next citation on its line, so it is sent.
    assert [claim["text"] for claim in sent["claims"]] == [
        "The search found two brackets [T1].",
        "Both are steel [T1].",
    ]
    assert set(sent["evidence"]) == {"T1"}
    assert record["status"] == "checked"
    assert record["checked_claims"] == 2 and record["supported_claims"] == 1
    assert record["unsupported"] == [
        {"text": "Both are steel [T1].", "cited": ["T1"], "reason": "not in the evidence"}
    ]


def test_verifier_reads_json_text_from_providers_that_return_it():
    adapter = Mock()
    adapter.complete.return_value = json.dumps(
        {"verdicts": [{"claim": "C1", "verdict": "unsupported", "reason": "count is 3"}]}
    )
    record = verify_claims(
        adapter, "The BOM has four components [T1].", [("T1", evidence({}))], CitationCheck(),
        lambda: 20,
    )  # fmt: skip
    assert record["unsupported"][0]["reason"] == "count is 3"


@pytest.mark.parametrize(
    "failure",
    [HTTPException(502, "provider"), ValueError("bad"), KeyError("verdicts")],
)
def test_verifier_failure_leaves_the_answer_unflagged(failure):
    adapter = Mock()
    adapter.complete.side_effect = failure
    record = verify_claims(
        adapter, "Both parts are steel [T1].", [("T1", evidence({}))], CitationCheck(), lambda: 20
    )
    assert record == {"status": "unavailable", "claims_sent": 1}


def test_verifier_is_skipped_near_the_deadline_or_with_nothing_to_check():
    adapter = Mock()
    pairs = [("T1", evidence({}))]
    assert verify_claims(adapter, "Both are steel [T1].", pairs, CitationCheck(), lambda: 1)[
        "reason"
    ] == "deadline"
    assert verify_claims(adapter, "OK [T1].", pairs, CitationCheck(), lambda: 20)[
        "reason"
    ] == "no claims to check"
    adapter.complete.assert_not_called()


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


def stub_registry(result):
    registry = Mock(spec=EngineeringToolRegistry)
    definition = ToolDefinition("get_bom", "Read a BOM", NoArguments.model_json_schema())
    registry.tools = {"get_bom": RegisteredTool(definition, NoArguments, Mock())}
    registry.definitions = [definition]
    registry.execute.return_value = result
    return registry


def test_model_check_adds_to_the_unsupported_warning_and_can_be_turned_off():
    bom = evidence({"occurrence_count": 3}, "KST-2001 revision A contains 3 occurrence(s).")
    for enabled, expected in ((True, ["1 cited statement(s) could not be matched"]), (False, [])):
        adapter = scripted(
            tool("get_bom"), answer("The assembly has four components [T1]."),
            verdicts={"C1": "unsupported"},
        )  # fmt: skip
        run = run_tool_loop(
            adapter,
            stub_registry(bom),
            settings(ai_claim_verifier_enabled=enabled),
            "How many components?",
            {},
        )
        assert [warning[:41] for warning in run.warnings] == expected
        assert ("model_check" in run.citation_check) is enabled
        assert adapter.complete.called is enabled


def test_an_uncited_answer_that_adds_no_facts_is_kept_without_links():
    # Claude Haiku 5.5 answered an empty search without a citation; the evidence dump that
    # replaced it listed every Heron part the model had looked at.
    found = evidence({"total": 10}, "Search found 10 revisions. KST-1001 revision A")
    question = "Heron parts heavier than 10 kg"
    adapter = scripted(tool("get_bom"), answer("No Heron part weighs more than 10 kg."))
    run = run_tool_loop(adapter, stub_registry(found), settings(), question, {})
    assert run.answer == "No Heron part weighs more than 10 kg."
    assert run.references == [] and run.warnings == []
    # A new value still needs a citation.
    adapter = scripted(tool("get_bom"), answer("The heaviest Heron part weighs 2.48 kg."))
    run = run_tool_loop(adapter, stub_registry(found), settings(), question, {})
    assert run.warnings == ["The model answer lacked valid evidence citations."]


# --------------------------------------------------------------------------- no provider


def test_without_a_provider_knowledge_is_quoted_with_its_sources(principal):
    from modelryx.assistant.evaluation import run_assistant_evaluation

    report = run_assistant_evaluation(
        load_eval_set(EVAL_SET),
        settings(ai_tool_calling_enabled=False, ai_chat_model=""),
        mode="deterministic",
        label="deterministic",
        session_factory=SessionLocal,
        categories={"knowledge"},
        include_search=False,
    )
    by_id = {case["id"]: case for case in report["cases"]}
    for case_id in ("knowledge-wren-seal-storage", "knowledge-sealing-face-finish"):
        assert by_id[case_id]["passed"], by_id[case_id]
    wren = by_id["knowledge-wren-seal-storage"]["answer"]
    assert '- Storing Wren valve seals and O-rings, Storage [S1]: "Store Wren valve' in wren
    assert report["metrics"]["source_recall"] >= 0.8
