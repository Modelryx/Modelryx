"""AI-11: cited claims in model answers are checked against the evidence they cite."""

import uuid
from types import SimpleNamespace

from modelryx.assistant.citation_check import check_citations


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
