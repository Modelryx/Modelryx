"""Classification suggestion evaluation set (C3): the rules' baseline and the model path."""

import json

from modelryx.classification_eval import DEFAULT_SET, evaluate, main


def _data():
    return json.loads(DEFAULT_SET.read_text(encoding="utf-8"))


def test_rules_baseline_on_the_shipped_set():
    report = evaluate(_data())
    assert report["cases"] >= 35
    assert report["model_used"] == 0
    # Plain cases name their class; hard ones need knowledge the rules do not have.
    assert report["class_accuracy_plain"] >= 0.95
    assert report["class_accuracy_hard"] < 0.5
    assert report["high_confidence_precision"] >= 0.95
    assert report["no_class_accuracy"] == 1.0
    assert report["value_precision"] >= 0.95


class OracleGateway:
    """Answers with the expected class when it was shown that class, like a perfect model."""

    chat_enabled = True

    def __init__(self, cases):
        self.expected = {case["item"]["part_number"]: case["expected"] for case in cases}
        self.calls = 0

    def structured_chat(self, *, system, payload, schema, schema_name):
        self.calls += 1
        expected = self.expected[payload["item"]["item_number"]]
        shown = {row["code"] for row in payload["candidate_classes"]}
        code = expected["class"] if expected["class"] in shown else None
        values = [
            {"key": key, "value": str(value), "reason": "from the name"}
            for key, value in expected["values"].items()
        ]
        return {"class_code": code, "confidence": "high", "reason": "", "values": values}


def test_the_model_sees_the_whole_small_tree_and_can_fix_hard_cases():
    data = _data()
    gateway = OracleGateway(data["cases"])
    report = evaluate(data, gateway=gateway)
    assert gateway.calls == report["cases"] == report["model_used"]
    assert report["class_accuracy"] == 1.0
    assert report["value_recall"] == 1.0


def test_command_line_report(tmp_path, capsys):
    output = tmp_path / "report.json"
    assert main(["--output", str(output)]) == 0
    assert "class_accuracy:" in capsys.readouterr().out
    assert json.loads(output.read_text())["cases"] >= 35
