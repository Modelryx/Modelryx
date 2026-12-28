"""The evaluation of new parts: its cases are sound, and its score finds mistakes."""

import copy
import json
from pathlib import Path

import pytest
from modelryx.assistant.part_evaluation import run, score
from modelryx.assistant.part_forms import PartWords, Said, check_words
from modelryx.assistant.part_requests import asks_for_new_part, continues
from modelryx.core.config import get_settings
from modelryx.services.ai import AiGateway
from test_assistant_actions import FakeAdapter

CASES = json.loads(
    (Path(__file__).parent / "ai_eval/new_part_eval_v1.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_every_sentence_reaches_the_form_and_its_sizes_are_found(case):
    first, *rest = case["messages"]
    assert asks_for_new_part(first)
    assert all(continues(message, {"waiting": False}) for message in rest)
    said = Said(case["messages"])
    sizes = case["expect"].get("sizes", {})
    assert [value for value in sizes.values() if not said.has(value)] == []


ANSWER = {
    "shape": "plate",
    "sizes": {"width": 100, "depth": 60, "thickness": 10},
    "holes": [{"diameter": 6, "corners": {}}],
}


def test_the_score_finds_mistakes():
    case = CASES[0]
    outcome = check_words(PartWords.model_validate(ANSWER), Said(case["messages"]))
    assert score(case["expect"], outcome) == []
    wrong = copy.deepcopy(outcome)
    wrong.form["sizes"]["width"] = 60
    wrong.form["holes"][0]["positions"].pop()
    wrong.assumed = []
    assert score(case["expect"], wrong) == [
        "width is 60, not 100",
        "hole count is 3, not 4",
        "positions not marked",
    ]


def test_report(monkeypatch):
    adapter = FakeAdapter([[("fill_in_part_form", ANSWER)]] * 2)
    monkeypatch.setattr("modelryx.services.ai.create_chat_adapter", lambda _: adapter)
    monkeypatch.setattr(AiGateway, "chat_enabled", property(lambda _: True))
    report = run([CASES[0], {**CASES[0], "expect": {"kind": "other"}}], get_settings())
    assert (report["cases"], report["passed"], report["wrong_sizes"]) == (2, 1, 0)
