"""AI-11: cited claims in model answers are checked against the evidence they cite."""

import uuid
from types import SimpleNamespace

from modelryx.assistant.citation_check import (
    check_citations,
    citation_keys,
    is_uncited_empty_result,
)


def evidence(data, summary="", labels=()):
    refs = [SimpleNamespace(label=label, item_number=label.split()[0]) for label in labels]
    return SimpleNamespace(data=data, summary=summary, references=refs)


KST_1001 = evidence(
    {
        "item_id": str(uuid.uuid4()),
        "item_number": "KST-1001",
        "revision_code": "B",
        "lifecycle_state": "RELEASED",
        "material": "Steel 1.4301",
        "mass_kg": 1.85,
        "bounding_box_mm": [120.0, 80.0, 45.5],
    },
    "KST-1001 revision B",
    ["KST-1001 — Gearbox housing, revision B"],
)
KST_1002 = evidence(
    {
        "item_number": "KST-1002",
        "revision_code": "A",
        "lifecycle_state": "WORKING",
        "mass_kg": 0.42,
    },
)


def test_supported_claims_pass_with_unit_conversion_and_rounding():
    check = check_citations(
        "KST-1001 revision B is released and weighs 1850 g [T1]. It is 12 cm long, "
        "about 1.9 kg in total [T1].\nKST-1002 weighs 0.42 kg [T2].",
        [("T1", KST_1001), ("T2", KST_1002)],
    )
    assert check.unsupported == []
    assert check.checked_claims == 3 and check.supported_claim_rate == 1.0


def test_a_fact_missing_from_the_cited_evidence_is_flagged():
    check = check_citations(
        "KST-1001 weighs 2.4 kg [T1]. KST-1002 weighs 0.42 kg [T1].",
        [("T1", KST_1001), ("T2", KST_1002)],
    )
    assert [(claim.facts, claim.reason) for claim in check.unsupported] == [
        (["2.4 kg"], "unsupported"),
        (["KST-1002", "0.42 kg"], "miscited"),
    ]
    assert check.supported_claim_rate == 0.0


def test_citations_carry_to_list_lines_and_earlier_sentences():
    check = check_citations(
        "Matching parts [T1]:\n- KST-1001, revision B, 1.85 kg\n"
        "The housing is released. Its mass is 1.85 kg [T1].\n"
        "Untraced: WRN-9999 weighs 3 kg.",
        [("T1", KST_1001)],
    )
    assert check.unsupported == []
    assert check.checked_claims == 3
    assert check.uncited_facts == ["WRN-9999", "3 kg"]


def test_negated_lifecycle_states_and_unchecked_text_are_ignored():
    check = check_citations(
        "KST-1002 is not released and has no obsolete revisions [T1]. It is the lighter part, "
        "made of aluminium [T1].",
        [("T1", KST_1002)],
    )
    assert check.unsupported == []
    assert check.checked_claims == 1


def test_wrong_revision_and_lifecycle_are_flagged():
    check = check_citations("KST-1002 revision C is obsolete [T1].", [("T1", KST_1002)])
    assert check.unsupported[0].facts == ["revision C", "obsolete"]
    assert check.stored()["unsupported"][0]["reason"] == "unsupported"


def test_digits_inside_record_ids_do_not_support_a_value():
    # This ID's "-422" group once let "0.42 kg" (420 g) pass as stated by the evidence.
    with_id = evidence(
        {**KST_1001.data, "item_id": "5a98611f-c422-428a-93a6-697f065e9bf0"},
        "KST-1001 revision B",
    )
    check = check_citations("KST-1001 weighs 0.42 kg [T1].", [("T1", with_id)])
    assert [claim.facts for claim in check.unsupported] == [["0.42 kg"]]


def test_record_ids_scopes_and_negated_states_are_not_claims():
    # False positives from the first real Claude Haiku 5.5 assistant run.
    check = check_citations(
        "KST-1001 revision B (revision ID 49f72ba8-937f-4136-a8bf-1fa2864db07b) [T1].\n"
        "- Revision ID: 49f72ba8-937f-4136-a8bf-1fa2864db07b [T1]\n"
        "- Revision B is the only revision I checked [T1].\n"
        "- Scope: current (working) assemblies, depth 5 [T1].\n"
        "I did not check released assemblies, so a released-scope query may differ [T1].\n"
        "I did not filter by lifecycle, so this is not a check of which revision is "
        "superseded [T1].",
        [("T1", KST_1001)],
    )
    assert check.unsupported == []


def test_a_difference_of_two_cited_values_is_supported_in_a_comparison():
    pairs = [("T1", KST_1001), ("T2", KST_1002)]
    check = check_citations(
        "KST-1001 is heavier: 1.85 kg against 0.42 kg, a difference of 1.43 kg [T1][T2].", pairs
    )
    assert check.unsupported == []
    # Outside a comparison, a value is still checked on its own.
    check = check_citations("KST-1001 is 40 mm longer than it is wide [T1].", pairs)
    assert check.unsupported == []
    check = check_citations("KST-1001 has a 40 mm boss [T1].", pairs)
    assert [claim.facts for claim in check.unsupported] == [["40 mm"]]
    # A wrong difference is still flagged.
    check = check_citations("KST-1001 is 1.7 kg heavier than KST-1002 [T1][T2].", pairs)
    assert [claim.facts for claim in check.unsupported] == [["1.7 kg"]]


def test_densities_and_negated_or_empty_result_sentences_are_not_claims():
    # False positives from the second Claude Haiku 5.5 assistant run.
    check = check_citations(
        "At about 2,700 kg/m³, 1.85 kg is a plausible mass [T1].\n"
        "Released assemblies were not checked [T1].\n"
        "I did not check whether revision B is the current or released revision [T1].\n"
        "A text search for OSP-1005 supplier and finish returned no passages [T1].\n"
        "The search for HRN-1002 returned 0 results [T1].\n"
        "- It does not appear in KST-2002 [T1].",
        [("T1", KST_1001)],
    )
    assert check.unsupported == []
    # Values and revision codes in a negated sentence are still checked.
    check = check_citations("KST-1001 revision C does not weigh 9.5 kg [T1].", [("T1", KST_1001)])
    assert [claim.facts for claim in check.unsupported] == [["9.5 kg", "revision C"]]


def test_a_table_header_row_is_not_a_claim():
    check = check_citations(
        "KST-1001 has one revision [T1]:\n\n"
        "| Revision | Lifecycle | Superseded |\n"
        "|---|---|---|\n"
        "| B | released | no |",
        [("T1", KST_1001)],
    )
    assert check.unsupported == []


def test_citations_with_a_note_or_several_keys_are_read():
    # Claude Haiku 5.5 wrote "[T1, from the search result]" in the 85% run.
    assert citation_keys("carbon steel [T1, from the search result]") == {"1"}
    assert citation_keys("both shafts [T2, T3] and [T4; see BOM]") == {"2", "3", "4"}
    check = check_citations(
        "- KST-1002 weighs 0.42 kg [T2, from the search result]",
        [("T1", KST_1001), ("T2", KST_1002)],
    )
    assert check.unsupported == [] and check.checked_claims == 1


def test_a_borrowed_citation_that_does_not_hold_leaves_the_facts_uncited():
    # The sentence cites nothing itself; the [T1] belongs to the next sentence.
    check = check_citations(
        "KST-1002 is working. I resolved the part by exact item number [T1].\n"
        "Where used [T1]:\n- Where-used for KST-1002 was not run.",
        [("T1", KST_1001), ("T2", KST_1002)],
    )
    assert check.unsupported == []
    assert check.uncited_facts == ["KST-1002", "working", "KST-1002"]
    # A citation the sentence gives itself is still checked.
    check = check_citations("KST-1002 is working [T1].", [("T1", KST_1001), ("T2", KST_1002)])
    assert check.unsupported[0].reason == "miscited"


def test_an_empty_result_that_only_restates_the_question_needs_no_citation():
    question = "Heron parts heavier than 10 kg"
    assert is_uncited_empty_result("No Heron part weighs more than 10 kg.", question)
    assert is_uncited_empty_result("I couldn't find any Heron part over 10 kg.", question)
    assert not is_uncited_empty_result("No part over 10 kg; the heaviest is 2.48 kg.", question)
    assert not is_uncited_empty_result("No match except HRN-1002.", question)
    assert not is_uncited_empty_result("Made up, no citation.", question)
    assert not is_uncited_empty_result("Invented result", question)
