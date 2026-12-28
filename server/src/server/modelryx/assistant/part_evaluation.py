"""Measure how well a model fills in the form of a new part (assistant/part_forms.py).

    python -m modelryx.assistant.part_evaluation --cases tests/ai_eval/new_part_eval_v1.json

It asks the configured chat provider, which costs money, and needs no database. Each case has the
messages of a user and what must come out: a form, the sizes to ask for, or a refusal. A case passes
only if everything that it names is right. ``wrong_sizes`` counts the worst kind of mistake: a form
that is ready to be confirmed, with another size than the user gave.
"""

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from modelryx.assistant.part_forms import Outcome, fill_in
from modelryx.core.config import Settings, get_settings
from modelryx.services.ai import AiGateway

SECONDS = 90
TOLERANCE = 0.01


def _holes(form: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for hole in form.get("holes", []):
        circle = hole.get("bolt_circle")
        places = hole.get("positions") or []
        found.append({**hole, "count": circle["count"] if circle else len(places)})
    return found


def _hole_problems(expected: dict[str, Any], hole: dict[str, Any]) -> list[str]:
    problems = []
    for name in ("count", "diameter", "depth"):
        if name in expected and abs((hole.get(name) or 0) - expected[name]) > TOLERANCE:
            problems.append(f"hole {name} is {hole.get(name)}, not {expected[name]}")
    if "thread" in expected and hole.get("thread") != expected["thread"]:
        problems.append(f"thread is {hole.get('thread')}, not {expected['thread']}")
    if expected.get("counterbore") and not hole.get("counterbore"):
        problems.append("no counterbore")
    if "first" in expected and not any(
        all(abs(a - b) <= TOLERANCE for a, b in zip(place, expected["first"], strict=True))
        for place in hole.get("positions") or []
    ):
        problems.append(f"no hole at {expected['first']}")
    return problems


def score(expect: dict[str, Any], outcome: Outcome) -> list[str]:
    """What is wrong with an outcome."""
    if outcome.kind != expect["kind"]:
        found = outcome.missing or outcome.problems
        return [f"{outcome.kind} instead of {expect['kind']}: {found}"]
    problems = [
        f"did not ask for the {name}"
        for name in expect.get("missing", [])
        if not any(name in entry for entry in outcome.missing)
    ]
    if outcome.kind != "ready":
        return problems
    form = outcome.form or {}
    if form["shape"] != expect["shape"]:
        return [f"shape is {form['shape']}"]
    for name, value in {**expect["sizes"]}.items():
        if abs(form["sizes"][name] - value) > TOLERANCE:
            problems.append(f"{name} is {form['sizes'][name]}, not {value}")
    if abs((form.get("corner_radius") or 0) - expect.get("corner_radius", 0)) > TOLERANCE:
        problems.append(f"corner radius is {form.get('corner_radius')}")
    if expect.get("material") and not form.get("material"):
        problems.append("no material")
    holes, wanted = _holes(form), expect.get("holes", [])
    if expect.get("any_order"):
        holes, wanted = (sorted(rows, key=lambda row: row["count"]) for rows in (holes, wanted))
    if len(holes) != len(wanted):
        problems.append(f"{len(holes)} groups of holes, not {len(wanted)}")
    else:
        for expected, hole in zip(wanted, holes, strict=True):
            problems += _hole_problems(expected, hole)
    for name in ("pockets", "slots"):
        if len(form.get(name, [])) != expect.get(name, 0):
            problems.append(f"{len(form.get(name, []))} {name}")
    marks = {entry.rpartition(".")[2] for entry in outcome.assumed}
    problems += [f"{name} not marked" for name in expect.get("assumed", []) if name not in marks]
    problems += [f"{name} marked" for name in expect.get("not_assumed", []) if name in marks]
    if bool(outcome.left_out) != bool(expect.get("left_out")):
        problems.append(f"left out: {outcome.left_out}")
    return problems


def run(cases: list[dict[str, Any]], settings: Settings) -> dict[str, Any]:
    gateway = AiGateway(settings)
    if not gateway.chat_enabled:
        raise SystemExit("No chat provider is configured")
    rows = []
    for case in cases:
        said: list[str] = []
        words, outcome, turns = None, Outcome("unavailable"), 0
        started = time.monotonic()
        for message in case["messages"]:
            said.append(message)
            deadline = time.monotonic() + SECONDS
            outcome = fill_in(
                gateway.chat_adapter, said, words, lambda end=deadline: end - time.monotonic()
            )
            words, turns = outcome.words or words, turns + max(outcome.turns, 1)
        problems = score(case["expect"], outcome)
        rows.append(
            {
                "id": case["id"],
                "passed": not problems,
                "problems": problems,
                "outcome": outcome.kind,
                "model_calls": turns,
                "seconds": round(time.monotonic() - started, 1),
            }
        )
    return {
        "provider": settings.ai_chat_provider,
        "model": settings.ai_chat_model,
        "cases": len(rows),
        "passed": sum(row["passed"] for row in rows),
        "wrong_sizes": sum(
            row["outcome"] == "ready" and any(" is " in entry for entry in row["problems"])
            for row in rows
        ),
        "model_calls": sum(row["model_calls"] for row in rows),
        "results": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--only", help="IDs of cases, separated by commas")
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
    if args.only:
        cases = [case for case in cases if case["id"] in args.only.split(",")]
    report = run(cases, get_settings())
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["passed"] == report["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
