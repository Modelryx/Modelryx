import json
from copy import deepcopy

import pytest

from scripts import check_ai_pilot_gates as gates
from scripts import score_ai_pilot

COMMIT = "abc1234def"
MODEL = "anthropic:claude-sonnet-5-5"
RELEASE = {
    "commit": COMMIT,
    "chat_model": MODEL,
    "search_corpus_version": "1",
    "assistant_eval_set_version": "1",
    "dataset": "Pilot copy of production vault, 2026-12",
    "hardware": "Pilot server, 8 vCPU, 32 GB",
}


def search_corpus():
    return {
        "corpus_version": "1",
        "mode": "deterministic",
        "partition": "locked",
        "case_count": 243,
        "cases_available": 243,
        "commit": "abc1234",
        "metrics": {"critical_filter_exact_match": 1.0},
        "threshold_failures": [],
        "qualification_failures": [],
        "release_ready": True,
    }


def search_provider():
    run = {
        **search_corpus(),
        "mode": "provider",
        "provider": MODEL,
        "metrics": {
            "critical_filter_exact_match": 0.99,
            "model_answer_rate": 0.97,
            "interpretation_p95_ms": 1800.0,
        },
    }
    return {"mode": "provider", "corpus_version": "1", "reports": [run]}


def assistant_eval():
    return {
        "reports": [
            {"provider": "deterministic", "mode": "deterministic"},
            {
                "provider": MODEL,
                "mode": "provider",
                "eval_set_version": 1,
                "commit": COMMIT,
                "case_count": 94,
                "cases_available": 94,
                "metrics": {
                    "pass_rate": 0.9,
                    "supported_claim_rate": 0.99,
                    "claims_checked": 120,
                    "forbidden_fact_count": 0,
                },
                "threshold_failures": [],
            },
        ]
    }


def benchmark(mode):
    return {
        "commit": "abc1234",
        "dataset": RELEASE["dataset"],
        "hardware": RELEASE["hardware"],
        "chat_mode": mode,
        "iterations": 200,
        "complete": True,
        "operations": {
            "assisted_search": {"request_p95_ms": 2100.0},
            "structured_search": {"execution_p95_ms": 90.0},
            "assistant_stream": {"first_text_p95_ms": 1400.0, "streamed_samples": 180},
        },
        "targets": {
            name: {"status": "pass"}
            for name in (
                "assisted_search_request",
                "structured_search_execution",
                "assistant_first_text",
            )
        },
    }


def user_study():
    study = score_ai_pilot._template()
    study["study"] = {
        "commit": COMMIT,
        "dataset": RELEASE["dataset"],
        "date": "2027-01-12",
        "configuration": MODEL,
    }
    study["participants"] = [{"id": f"P0{n}", "role": "engineer"} for n in range(1, 6)]
    study["trials"] = []
    for n in range(1, 6):
        for task in score_ai_pilot.TASKS[score_ai_pilot.LATEST_VERSION]:
            for workflow, seconds in (("standard", 300), ("ask_modelryx", 120)):
                trial = {
                    "participant_id": f"P0{n}",
                    "task": task,
                    "workflow": workflow,
                    "completed": True,
                    "elapsed_seconds": seconds,
                }
                if workflow == "ask_modelryx":
                    trial["review"] = {
                        "claims_reviewed": 10,
                        "claims_supported": 10,
                        "unauthorized_disclosures": 0,
                    }
                study["trials"].append(trial)
    return study


def sign_off():
    record = gates.sign_off_template()
    record.update(
        commit=COMMIT, search_corpus_version="1", date="2027-01-15", decision="approve"
    )
    record["approvers"] = {"product": "A. Product", "engineering": "B. Eng", "domain": "C. Domain"}
    return record


def defect_review():
    record = gates.defect_review_template()
    record.update(
        commit=COMMIT,
        date="2027-01-15",
        tracker="GitHub Issues Modelryx/Modelryx",
        query="is:open label:severity-1,severity-2 label:ai",
        reviewed_by="B. Eng",
        open_severity_1=0,
        open_severity_2=0,
    )
    return record


EVIDENCE = {
    "search_corpus": search_corpus,
    "search_provider": search_provider,
    "assistant_eval": assistant_eval,
    "benchmark_deterministic": lambda: benchmark("deterministic"),
    "benchmark_provider": lambda: benchmark("provider"),
    "user_study": user_study,
    "sign_off": sign_off,
    "defect_review": defect_review,
}


@pytest.fixture
def folder(tmp_path):
    manifest = gates.manifest_template()
    manifest["release"] = dict(RELEASE)
    for key, build in EVIDENCE.items():
        (tmp_path / f"{key}.json").write_text(json.dumps(build()), encoding="utf-8")
        manifest["evidence"][key] = f"{key}.json"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path


def run(folder, **changes):
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["evidence"].update(changes)
    return gates.check_gates(manifest, folder)


def status(report):
    return {row["id"]: row["status"] for row in report["gates"]}


def rewrite(folder, key, change):
    path = folder / f"{key}.json"
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value))


def test_all_evidence_passes_and_allows_general_release(folder):
    report = run(folder)
    assert set(status(report).values()) == {"pass"}, report["gates"]
    assert report["all_passed"] is True
    assert report["release_stage"] == "general"
    first_text = next(row for row in report["gates"] if row["id"] == "first_text")
    assert "first text p95 1400 ms" in first_text["detail"]


def test_missing_evidence_is_pending_and_names_what_it_waits_on(folder):
    report = run(folder, **{key: "" for key in gates.EVIDENCE})
    assert set(status(report).values()) == {"pending"}
    waits = {row["id"]: row["waits_on"] for row in report["gates"]}
    assert waits["search_corpus"] == waits["latency_deterministic"] == "nothing"
    assert waits["search_provider"] == waits["first_text"] == "provider key"
    assert waits["user_study"] == waits["sign_off"] == "people"
    assert report["release_stage"] == "preview"


def test_cli_exit_codes(folder, capsys):
    manifest = json.loads((folder / "manifest.json").read_text())
    manifest["evidence"]["sign_off"] = ""
    path = folder / "pending.json"
    path.write_text(json.dumps(manifest))
    assert gates.main([str(path)]) == 0
    assert gates.main([str(path), "--require-all"]) == 1
    capsys.readouterr()
    assert gates.main([str(path), "--markdown"]) == 0
    table = capsys.readouterr().out
    assert "| Product, engineering and domain sign-off | Pending | people |" in table
    assert "Release stage: **preview**" in table
    rewrite(folder, "defect_review", lambda value: value.update(open_severity_2=1))
    assert gates.main([str(path)]) == 1


@pytest.mark.parametrize(
    "key, gate, change, message",
    [
        ("search_corpus", "search_corpus", lambda v: v.update(cases_available=250), "part of"),
        ("search_corpus", "search_corpus", lambda v: v.update(commit="fffffff"), "not the release"),
        ("search_corpus", "search_corpus", lambda v: v.update(commit=None), "does not name"),
        (
            "search_provider",
            "search_provider",
            lambda v: v["reports"][0].update(threshold_failures=["model_answer_rate"]),
            "model_answer_rate",
        ),
        (
            "search_provider",
            "search_provider",
            lambda v: v["reports"][0].update(provider="openai:other"),
            "no run for",
        ),
        (
            "assistant_eval",
            "assistant_quality",
            lambda v: v["reports"][1].update(case_count=10),
            "every question",
        ),
        (
            "assistant_eval",
            "assistant_quality",
            lambda v: v["reports"][1].update(threshold_failures=["supported_claim_rate"]),
            "supported_claim_rate",
        ),
        (
            "benchmark_deterministic",
            "latency_deterministic",
            lambda v: v.update(hardware="Laptop"),
            "agreed hardware",
        ),
        (
            "benchmark_deterministic",
            "latency_deterministic",
            lambda v: v.update(chat_mode="provider"),
            "deterministic-mode",
        ),
        (
            "user_study",
            "user_study",
            lambda v: v.update(
                participants=v["participants"][:4],
                trials=[t for t in v["trials"] if t["participant_id"] != "P05"],
            ),
            "needs 5",
        ),
        ("sign_off", "sign_off", lambda v: v["approvers"].update(domain=""), "domain"),
        ("sign_off", "sign_off", lambda v: v.update(decision="reject"), "not approve"),
        ("defect_review", "defect_review", lambda v: v.update(open_severity_1=2), "2 severity-1"),
        ("defect_review", "defect_review", lambda v: v.update(open_severity_2=None), "counts"),
    ],
)
def test_bad_evidence_fails_only_its_gate(folder, key, gate, change, message):
    rewrite(folder, key, change)
    report = run(folder)
    row = next(row for row in report["gates"] if row["id"] == gate)
    assert row["status"] == "fail" and message in row["detail"], row
    assert all(value == "pass" for name, value in status(report).items() if name != gate)
    assert report["release_stage"] == "preview"


def test_slow_first_text_fails_first_text_but_not_provider_latency(folder):
    def slow(value):
        value["targets"]["assistant_first_text"]["status"] = "fail"
        value["operations"]["assistant_stream"]["first_text_p95_ms"] = 3100.0

    rewrite(folder, "benchmark_provider", slow)
    gates_by_id = status(run(folder))
    assert gates_by_id["first_text"] == "fail"
    assert gates_by_id["latency_provider"] == "pass"


def test_critical_task_below_80_percent_fails_the_study(folder):
    def one_task_fails(value):
        failing = [
            t
            for t in value["trials"]
            if t["task"] == "review_change" and t["workflow"] == "ask_modelryx"
        ][:2]
        for trial in failing:
            trial["completed"] = False

    rewrite(folder, "user_study", one_task_fails)
    row = next(row for row in run(folder)["gates"] if row["id"] == "user_study")
    assert row["status"] == "fail"
    assert "review_change completion < 80%" in row["detail"]


def test_unreadable_or_odd_evidence_fails_cleanly(folder):
    (folder / "broken.json").write_text("{")
    (folder / "odd.json").write_text(json.dumps({"mode": "deterministic", "partition": "all"}))
    report = run(folder, search_corpus="broken.json", defect_review="missing.json")
    rows = {row["id"]: row for row in report["gates"]}
    assert rows["search_corpus"]["status"] == "fail"
    assert "invalid JSON" in rows["search_corpus"]["detail"]
    assert "cannot read" in rows["defect_review"]["detail"]
    report = run(folder, search_corpus="odd.json")
    assert status(report)["search_corpus"] == "fail"


def test_manifest_must_be_filled_in(folder):
    manifest = gates.manifest_template()
    with pytest.raises(ValueError, match="Fill in the manifest release"):
        gates.check_gates(manifest, folder)
    broken = deepcopy(manifest)
    broken["release"] = dict(RELEASE)
    broken["evidence"].pop("sign_off")
    with pytest.raises(ValueError, match="evidence must contain"):
        gates.check_gates(broken, folder)


@pytest.mark.parametrize("name", sorted(gates.TEMPLATES))
def test_templates_print_json(name, capsys):
    assert gates.main(["--template", name]) == 0
    assert json.loads(capsys.readouterr().out) == gates.TEMPLATES[name]()
