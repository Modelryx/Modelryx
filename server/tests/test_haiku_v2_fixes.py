"""Fixes from the Haiku run of assistant eval set v2 (2026-12-20)."""

import uuid
from pathlib import Path

from modelryx.assistant.citation_check import check_citations, tidy_answer
from modelryx.assistant.drawing_questions import question_focus
from modelryx.assistant.evaluation import load_eval_set, seed_dataset
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.tools import EngineeringToolRegistry, EvidenceResult
from modelryx.core.auth import Principal
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.interpreter import deterministic_interpret
from modelryx.engineering_search.models import AISearchRequest

EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"
ADMIN = Principal("modelryx-evaluation", "Modelryx Evaluation", ("administrator",))


def _open_item() -> AssistantContext:
    return AssistantContext.model_validate(
        {"item": {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}}
    )


def test_drawing_questions_about_holes_and_who_drew_it_read_the_drawing():
    context = _open_item()
    holes = "What size are the holes on this drawing?"
    assert classify_intent(holes, context) == "DRAWING_QUESTION"
    assert question_focus(holes) == "dimensions"
    drew = "Who drew this drawing and who checked it?"
    assert classify_intent(drew, context) == "DRAWING_QUESTION"
    assert question_focus(drew) == "title_block"
    # Without the drawing named, "size" still means the part's envelope.
    assert classify_intent("How many holes does this part have?", context) == "ITEM_METADATA"


def test_thinner_than_reads_the_shortest_side():
    request = deterministic_interpret(AISearchRequest(query="Heron parts thinner than 5 mm"))[0]
    assert request.filters.geometry.thickness_mm.lt == 5
    assert request.text.terms == ["heron"]
    thick = deterministic_interpret(AISearchRequest(query="plates 3 mm thick"))[0]
    assert thick.filters.geometry.thickness_mm.eq == 3


def _search(request: dict) -> list[str]:
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, ADMIN, get_settings())
        tool = registry.tools["search_items"]
        result = tool.handler(tool.arguments.model_validate({"request": {**request, "limit": 20}}))
        return [row["item_number"] for row in result.data["results"]]


def test_text_terms_may_match_different_fields_and_thickness_filters():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
    # "osprey" is in the item name, "anodized" in the revision metadata.
    assert _search({"text": {"terms": ["osprey", "anodized"]}}) == [
        "OSP-1002",
        "OSP-1004",
        "OSP-1010",
    ]
    assert _search({"text": {"terms": ["kestrel", "titanium"]}}) == ["KST-1006"]
    # Assemblies have no recorded geometry (stored as 0): they are not "thinner than 5 mm".
    thin = _search(
        {"text": {"terms": ["heron"]}, "filters": {"geometry": {"thickness_mm": {"lt": 5}}}}
    )
    assert sorted(thin) == ["HRN-1004", "HRN-1007", "HRN-1008"]


def test_search_rows_carry_the_lifecycle_state():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
        registry = EngineeringToolRegistry(db, ADMIN, get_settings())
        tool = registry.tools["search_items"]
        result = tool.handler(
            tool.arguments.model_validate(
                {"request": {"filters": {"identifiers": ["FLC-1002"]}, "limit": 5}}
            )
        )
    assert result.data["results"][0]["lifecycle_state"] == "RELEASED"


def test_a_part_number_the_user_mistyped_is_not_an_unsupported_claim():
    evidence = EvidenceResult(
        data={"results": [{"item_number": "OSP-1003", "name": "Osprey Pump Drive Shaft"}]},
        summary="OSP-1003",
        references=[],
        actions=[],
        versions=[],
    )
    answer = "OP-1003 resolves to one item: OSP-1003, the Osprey Pump Drive Shaft [T1]."
    quoted = check_citations(answer, [("T1", evidence)], "Where is OP-1003 used?")
    assert quoted.unsupported == []
    # A part number the user did not type is still checked.
    invented = check_citations(
        "OSP-1003 is used in OSP-9999 [T1].", [("T1", evidence)], "Where is OSP-1003 used?"
    )
    assert [claim.facts for claim in invented.unsupported] == [["OSP-9999"]]


def test_search_rows_carry_uploaded_properties_and_material_missing_skips_assemblies():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
        registry = EngineeringToolRegistry(db, ADMIN, get_settings())
        tool = registry.tools["search_items"]
        found = tool.handler(
            tool.arguments.model_validate(
                {"request": {"filters": {"identifiers": ["OSP-1002"]}, "limit": 5}}
            )
        )
        missing = tool.handler(
            tool.arguments.model_validate(
                {
                    "request": {
                        "text": {"terms": ["heron"]},
                        "filters": {"material_presence": "missing"},
                        "limit": 20,
                    }
                }
            )
        )
    assert found.data["results"][0]["properties"] == {
        "finish": "anodized",
        "supplier": "Apex Castings",
    }
    # Assemblies never record a material, so only the gasket lacks one.
    assert [row["item_number"] for row in missing.data["results"]] == ["HRN-1007"]


def test_every_revision_result_states_its_lifecycle():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        ids = seed_dataset(db, data["dataset"])
        registry = EngineeringToolRegistry(db, ADMIN, get_settings())
        item_id, revision_id = ids["KST-1001"]
        arguments = registry.tools["get_item_properties"].arguments.model_validate(
            {"item_id": str(item_id), "revision_id": str(revision_id), "features": ["fillet"]}
        )
        properties = registry.execute("get_item_properties", arguments, 10)
        drawing_ids = ids["FLC-4001"]
        drawing = registry.execute(
            "get_drawing_annotations",
            registry.tools["get_drawing_annotations"].arguments.model_validate(
                {"item_id": str(drawing_ids[0]), "revision_id": str(drawing_ids[1])}
            ),
            10,
        )
    assert properties.data["lifecycle_state"] == "RELEASED"
    assert drawing.data["lifecycle_state"] == "WORKING"


def _evidence(data: dict, summary: str, passage: bool = False) -> EvidenceResult:
    return EvidenceResult(
        data=data,
        summary=summary,
        references=[],
        actions=[],
        versions=[],
        sources=[object()] if passage else [],
    )


def test_tidy_answer_fixes_part_number_prefix_typos_only():
    bom = _evidence(
        {"assembly": "OSP-2001", "revision_code": "C", "lines": [{"item_number": "OSP-1005"}]},
        "BOM",
    )
    answer = "OP-2001 revision C uses 4 of OSP-1005 [T1]."
    question = "How many OSP-1005 are used in the OSP-2001 assembly?"
    tidied = tidy_answer(answer, [("T1", bom)], question)
    assert tidied == "OSP-2001 revision C uses 4 of OSP-1005 [T1]."
    assert check_citations(tidied, [("T1", bom)], question).unsupported == []
    # A different number is never rewritten, and neither is a part number the user typed.
    assert tidy_answer("OSP-2002 is related [T1].", [("T1", bom)]) == "OSP-2002 is related [T1]."
    assert tidy_answer("OP-2001 [T1].", [("T1", bom)], "Is OP-2001 used?") == "OP-2001 [T1]."


def test_tidy_answer_drops_uncited_mentions_of_unused_passages():
    passage = _evidence({"passages": [{"text": "HRN-1010 bracket material change"}]}, "", True)
    search = _evidence({"results": [{"item_number": "HRN-1003"}]}, "1 result")
    answer = (
        "One Heron part has no holes: HRN-1003 [T2]. Sixteen items have unknown hole counts. "
        "The knowledge passage about the HRN-1010 bracket does not address holes, so I did not "
        "use it."
    )
    tidied = tidy_answer(answer, [("T1", passage), ("T2", search)], "Which have no holes?")
    assert "HRN-1010" not in tidied
    assert tidied == (
        "One Heron part has no holes: HRN-1003 [T2]. Sixteen items have unknown hole counts."
    )
    # An uncited sentence about a part from tool evidence is kept (the citation check
    # reports it), and so is the passage when the answer cites it.
    kept = "HRN-1003 has no holes. See [T1]."
    assert tidy_answer(kept, [("T1", passage), ("T2", search)]) == kept
    cited = "HRN-1010 changed material [T1]. Its holes are unchanged."
    assert tidy_answer(cited, [("T1", passage)]) == cited
