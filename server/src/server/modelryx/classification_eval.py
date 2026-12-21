"""Evaluate classification suggestions (C3) on a labelled set, with rules only or the model.

    python -m modelryx.classification_eval                 # rules, shipped set
    python -m modelryx.classification_eval --model         # rules + the configured chat model
    python -m modelryx.classification_eval --set my.json --output report.json

The set holds a class tree and items with the class and values a designer would choose (see
``tests/ai_eval/classification_eval_v1.json``). Nothing touches the database: the tree is
built in memory, so the same run works against any organization's own set.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from modelryx.models import Item, PartClass, PartClassAttribute
from modelryx.services.classification import ClassTree
from modelryx.services.classification_suggest import ItemFacts, suggest_from_facts, words_of

SET_NAME = Path("tests") / "ai_eval" / "classification_eval_v1.json"
# The repository checkout, else the current folder (the test image runs from /app).
DEFAULT_SET = next(
    (
        path
        for path in (Path(__file__).resolve().parents[3] / SET_NAME, Path.cwd() / SET_NAME)
        if path.is_file()
    ),
    SET_NAME,
)


def build_tree(classes: list[dict[str, Any]]) -> tuple[ClassTree, dict[str, PartClass]]:
    by_code: dict[str, PartClass] = {}
    attributes: dict[uuid.UUID, list[PartClassAttribute]] = {}
    for index, entry in enumerate(classes):
        parent = by_code[entry["parent"]] if entry.get("parent") else None
        row = PartClass(
            id=uuid.uuid4(),
            code=entry["code"],
            name=entry["name"],
            description=entry.get("description"),
            parent_id=parent.id if parent else None,
            is_active=True,
            sort_order=index,
        )
        by_code[row.code] = row
        attributes[row.id] = [
            PartClassAttribute(
                id=uuid.uuid4(),
                class_id=row.id,
                key=spec["key"],
                label=spec["label"],
                data_type=spec["type"],
                unit=spec.get("unit"),
                allowed_values=spec.get("allowed_values") or [],
                required=bool(spec.get("required")),
                sort_order=position,
            )
            for position, spec in enumerate(entry.get("attributes") or [])
        ]
    return ClassTree({row.id: row for row in by_code.values()}, attributes), by_code


def _facts(case: dict[str, Any]) -> ItemFacts:
    spec = case["item"]
    item = Item(
        id=uuid.uuid4(),
        part_number=spec["part_number"],
        name=spec["name"],
        description=spec.get("description"),
        category=spec.get("category"),
        part_type=spec.get("type", "PART"),
    )
    text = " ".join(
        str(value)
        for value in (item.part_number, item.name, item.description, item.category)
        if value
    )
    metadata = case.get("metadata") or {}
    return ItemFacts(
        item=item,
        text=text,
        words=set(words_of(text)),
        material=metadata.get("material"),
        mass_kg=metadata.get("mass_kg"),
        metadata_summary={key: value for key, value in metadata.items() if value},
    )


def evaluate(data: dict[str, Any], *, gateway=None) -> dict[str, Any]:
    tree, by_code = build_tree(data["classes"])
    code_of = {row.id: code for code, row in by_code.items()}
    rows = []
    for case in data["cases"]:
        neighbours = [
            (number, name, by_code[code].id) for number, name, code in case.get("neighbours", [])
        ]
        suggestion = suggest_from_facts(
            tree, _facts(case), neighbours, gateway=gateway, model_enabled=gateway is not None
        )
        expected = case["expected"]
        got = code_of.get(suggestion.class_id) if suggestion.class_id else None
        values = {row.key: row.value for row in suggestion.values}
        wanted = expected.get("values") or {}
        rows.append(
            {
                "id": case["id"],
                "hard": bool(case.get("hard")),
                "expected_class": expected["class"],
                "class": got,
                "class_correct": got == expected["class"],
                "in_top3": expected["class"] is None
                or expected["class"]
                in [code_of[row.part_class.id] for row in suggestion.candidates[:3]],
                "confidence": suggestion.confidence,
                "method": suggestion.method,
                "model_status": suggestion.model_status,
                "values": values,
                "expected_values": wanted,
                "values_correct": sum(
                    1 for key, value in values.items() if wanted.get(key) == value
                )
                if got == expected["class"]
                else 0,
                "values_suggested": len(values) if got == expected["class"] else 0,
                "values_expected": len(wanted),
            }
        )
    total = len(rows)
    hard = [row for row in rows if row["hard"]]
    easy = [row for row in rows if not row["hard"]]
    with_class = [row for row in rows if row["class"] is not None]
    high = [row for row in rows if row["confidence"] == "high"]
    expected_none = [row for row in rows if row["expected_class"] is None]
    suggested_values = sum(row["values_suggested"] for row in rows)
    expected_values = sum(row["values_expected"] for row in rows)
    correct_values = sum(row["values_correct"] for row in rows)

    def rate(part: int, whole: int) -> float | None:
        return round(part / whole, 4) if whole else None

    return {
        "cases": total,
        "class_accuracy": rate(sum(row["class_correct"] for row in rows), total),
        "class_accuracy_plain": rate(sum(row["class_correct"] for row in easy), len(easy)),
        "class_accuracy_hard": rate(sum(row["class_correct"] for row in hard), len(hard)),
        "top3_recall": rate(sum(row["in_top3"] for row in rows), total),
        "suggested_class_precision": rate(
            sum(row["class_correct"] for row in with_class), len(with_class)
        ),
        "high_confidence_precision": rate(sum(row["class_correct"] for row in high), len(high)),
        "high_confidence_share": rate(len(high), total),
        "no_class_accuracy": rate(
            sum(row["class"] is None for row in expected_none), len(expected_none)
        ),
        "value_precision": rate(correct_values, suggested_values),
        "value_recall": rate(correct_values, expected_values),
        "model_used": sum(row["model_status"] == "used" for row in rows),
        "results": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--set", type=Path, default=DEFAULT_SET, help="evaluation set (JSON)")
    parser.add_argument("--model", action="store_true", help="let the chat model refine")
    parser.add_argument("--output", type=Path, help="write the full report as JSON")
    args = parser.parse_args(argv)
    data = json.loads(args.set.read_text(encoding="utf-8"))
    gateway = None
    if args.model:
        from modelryx.core.config import get_settings
        from modelryx.services.ai import AiGateway

        gateway = AiGateway(get_settings())
        if not gateway.chat_enabled:
            print("No chat provider is configured or allowed; run without --model.")
            return 2
    report = evaluate(data, gateway=gateway)
    for key, value in report.items():
        if key != "results":
            print(f"{key}: {value}")
    misses = [row for row in report["results"] if not row["class_correct"]]
    for row in misses:
        print(f"  miss {row['id']}: expected {row['expected_class']}, got {row['class']}")
    if args.output:
        args.output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
