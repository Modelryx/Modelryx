"""Check the Ask Modelryx pilot release gates (S10 / M9) from dated evidence files.

Each gate reads one evidence file named in a release manifest and reports ``pass``,
``fail`` or ``pending`` (no evidence yet), plus what the gate waits on: nothing, a
provider API key, or people. The release is ``general`` only when every gate passes for
the manifest's commit; until then Ask Modelryx stays labelled Preview.

    python scripts/check_ai_pilot_gates.py --template > pilot-gates.json
    python scripts/check_ai_pilot_gates.py --template sign-off > sign-off.json
    python scripts/check_ai_pilot_gates.py --template defect-review > defect-review.json
    python scripts/check_ai_pilot_gates.py pilot-gates.json [--markdown] [--require-all]

Paths in the manifest are relative to the manifest's folder. Leave a path empty while the
evidence does not exist; that gate then shows as pending.
"""

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path

try:  # imported as scripts.check_ai_pilot_gates (tests) or run as a script
    from scripts import score_ai_pilot
except ImportError:  # pragma: no cover - exercised when run directly
    import score_ai_pilot

VERSION = 1
EVIDENCE = (
    "search_corpus",
    "search_provider",
    "assistant_eval",
    "benchmark_deterministic",
    "benchmark_provider",
    "user_study",
    "sign_off",
    "defect_review",
)
RELEASE_FIELDS = (
    "commit",
    "chat_model",
    "search_corpus_version",
    "assistant_eval_set_version",
    "dataset",
    "hardware",
)
SIGN_OFF_ROLES = ("product", "engineering", "domain")
MIN_PARTICIPANTS = 5
CRITICAL_TASK_COMPLETION = 0.80
# Waits on: what has to happen before the gate can pass.
NOTHING, KEY, PEOPLE = "nothing", "provider key", "people"

GATES = (
    # id, title, evidence key, waits on
    ("search_corpus", "Locked search corpus, deterministic parser", "search_corpus", NOTHING),
    (
        "search_provider",
        "Search interpretation with the release chat model",
        "search_provider",
        KEY,
    ),
    (
        "assistant_quality",
        "Assistant question set with the release chat model",
        "assistant_eval",
        KEY,
    ),
    (
        "latency_deterministic",
        "Latency on the agreed dataset and hardware, deterministic",
        "benchmark_deterministic",
        NOTHING,
    ),
    (
        "latency_provider",
        "Latency on the agreed dataset and hardware, provider",
        "benchmark_provider",
        KEY,
    ),
    (
        "first_text",
        "Streamed answer shows first text in under 2 s, provider",
        "benchmark_provider",
        KEY,
    ),
    ("user_study", "Five-user fixed-task study", "user_study", PEOPLE),
    ("sign_off", "Product, engineering and domain sign-off", "sign_off", PEOPLE),
    ("defect_review", "No open severity-1/2 search or answer defects", "defect_review", PEOPLE),
)


class GateError(Exception):
    """The evidence exists but does not meet the gate; the message says why."""


def manifest_template():
    return {
        "version": VERSION,
        "release": dict.fromkeys(RELEASE_FIELDS, ""),
        "evidence": dict.fromkeys(EVIDENCE, ""),
    }


def sign_off_template():
    return {
        "version": VERSION,
        "commit": "",
        "search_corpus_version": "",
        "date": "",
        "decision": "",
        "approvers": dict.fromkeys(SIGN_OFF_ROLES, ""),
        "notes": "",
    }


def defect_review_template():
    return {
        "version": VERSION,
        "commit": "",
        "date": "",
        "tracker": "",
        "query": "",
        "reviewed_by": "",
        "open_severity_1": None,
        "open_severity_2": None,
    }


TEMPLATES = {
    "manifest": manifest_template,
    "sign-off": sign_off_template,
    "defect-review": defect_review_template,
}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _iso_date(value, label):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise GateError(f"{label} needs a YYYY-MM-DD date") from None
    if parsed.isoformat() != value:
        raise GateError(f"{label} needs a YYYY-MM-DD date")
    return parsed


def _same_commit(found, release, label):
    if not _text(found):
        raise GateError(f"{label} does not name the commit it ran on")
    expected = release["commit"].strip()
    found = found.strip()
    # Short and full hashes of the same commit both count.
    if not (expected.startswith(found) or found.startswith(expected)) or min(
        len(found), len(expected)
    ) < 7:
        raise GateError(f"{label} ran on {found}, not the release commit {expected}")


def _rate(value):
    return f"{value:.1%}" if isinstance(value, (int, float)) else "n/a"


# --------------------------------------------------------------------------- gate checks


def check_search_corpus(report, release):
    if report.get("mode") != "deterministic":
        raise GateError("use the deterministic corpus report (no --provider)")
    if report.get("partition") not in ("all", "locked"):
        raise GateError("run the locked partition or all cases")
    _same_commit(report.get("commit"), release, "Corpus report")
    if str(report.get("corpus_version")) != release["search_corpus_version"]:
        raise GateError(
            f"corpus version {report.get('corpus_version')} is not the release corpus "
            f"{release['search_corpus_version']}"
        )
    if report.get("case_count") != report.get("cases_available"):
        raise GateError("the report covers only part of the corpus (--max-cases)")
    failures = [*report.get("threshold_failures", []), *report.get("qualification_failures", [])]
    if failures or report.get("release_ready") is not True:
        raise GateError("failed: " + ", ".join(failures or ["release_ready is false"]))
    metrics = report["metrics"]
    return (
        f"{report['case_count']} cases, critical filters "
        f"{_rate(metrics.get('critical_filter_exact_match'))}"
    )


def check_search_provider(report, release):
    if report.get("mode") != "provider":
        raise GateError("use a provider-mode report (--provider)")
    model = release["chat_model"]
    rows = [row for row in report.get("reports", []) if row.get("provider") == model]
    if not rows:
        raise GateError(f"the report has no run for {model}")
    row = rows[0]
    if "error" in row:
        raise GateError(row["error"])
    if str(row.get("corpus_version")) != release["search_corpus_version"]:
        raise GateError("the run used another corpus version")
    _same_commit(row.get("commit"), release, "Provider search report")
    if row.get("partition") not in ("all", "locked") or row.get("case_count") != row.get(
        "cases_available"
    ):
        raise GateError("run the whole locked partition (no --max-cases)")
    if row.get("threshold_failures"):
        raise GateError("below threshold: " + ", ".join(row["threshold_failures"]))
    metrics = row["metrics"]
    return (
        f"{model}: critical filters {_rate(metrics.get('critical_filter_exact_match'))}, "
        f"model answered {_rate(metrics.get('model_answer_rate'))}, "
        f"p95 {metrics.get('interpretation_p95_ms', 0):.0f} ms"
    )


def check_assistant_quality(report, release):
    model = release["chat_model"]
    rows = [row for row in report.get("reports", []) if row.get("provider") == model]
    if not rows:
        raise GateError(f"the report has no run for {model}")
    row = rows[0]
    if "error" in row:
        raise GateError(row["error"])
    if row.get("mode") != "provider":
        raise GateError("the run was not in provider mode")
    if str(row.get("eval_set_version")) != release["assistant_eval_set_version"]:
        raise GateError("the run used another question set version")
    _same_commit(row.get("commit"), release, "Assistant evaluation")
    if row.get("case_count") != row.get("cases_available"):
        raise GateError("run every question (no --max-cases or --category)")
    if row.get("threshold_failures"):
        raise GateError("below threshold: " + ", ".join(row["threshold_failures"]))
    metrics = row["metrics"]
    return (
        f"{model}: pass {_rate(metrics['pass_rate'])}, supported claims "
        f"{_rate(metrics['supported_claim_rate'])} of {metrics['claims_checked']}, "
        f"forbidden facts {metrics['forbidden_fact_count']}"
    )


def _benchmark(report, release, mode):
    if report.get("chat_mode") != mode:
        raise GateError(f"use a {mode}-mode benchmark report")
    _same_commit(report.get("commit"), release, "Benchmark")
    for key in ("dataset", "hardware"):
        if (report.get(key) or "").strip() != release[key].strip():
            raise GateError(f"the benchmark {key} is not the agreed {key} in the manifest")
    if report.get("complete") is not True:
        raise GateError("the benchmark had errors or skipped samples")


def _latency_summary(report, names):
    operations = report["operations"]
    parts = {
        "assisted_search_request": (
            "assisted search",
            operations["assisted_search"]["request_p95_ms"],
        ),
        "structured_search_execution": (
            "structured execution",
            operations["structured_search"]["execution_p95_ms"],
        ),
        "assistant_first_text": (
            "first text",
            (operations.get("assistant_stream") or {}).get("first_text_p95_ms"),
        ),
    }
    return ", ".join(
        f"{parts[name][0]} p95 {parts[name][1]:.0f} ms"
        for name in names
        if parts[name][1] is not None
    )


def _latency(report, release, mode, names):
    _benchmark(report, release, mode)
    targets = report.get("targets", {})
    missing = [name for name in names if name not in targets]
    if missing:
        raise GateError("the benchmark predates these targets: " + ", ".join(missing))
    failed = [name for name in names if targets[name]["status"] != "pass"]
    if failed:
        raise GateError("missed: " + ", ".join(failed) + f" ({_latency_summary(report, names)})")
    return f"{report['iterations']} iterations, " + _latency_summary(report, names)


LATENCY_TARGETS = ("assisted_search_request", "structured_search_execution")


def check_latency_deterministic(report, release):
    return _latency(report, release, "deterministic", LATENCY_TARGETS)


def check_latency_provider(report, release):
    return _latency(report, release, "provider", LATENCY_TARGETS)


def check_first_text(report, release):
    summary = _latency(report, release, "provider", ("assistant_first_text",))
    streamed = report["operations"]["assistant_stream"].get("streamed_samples", 0)
    return f"{summary}; {streamed} answers streamed draft text"


def check_user_study(observations, release):
    try:
        scored = score_ai_pilot.score(observations)
    except (TypeError, ValueError) as error:
        raise GateError(f"study input: {error}") from None
    _same_commit(scored["study"]["commit"], release, "Study")
    if scored["study"]["dataset"].strip() != release["dataset"].strip():
        raise GateError("the study used another dataset than the manifest")
    if scored["participant_count"] < MIN_PARTICIPANTS:
        raise GateError(
            f"{scored['participant_count']} participants; the study needs {MIN_PARTICIPANTS}"
        )
    targets = scored["targets"]
    pending = [name for name, status in targets.items() if status == "pending"]
    if pending:
        raise GateError("observations incomplete: " + ", ".join(pending))
    failed = [name for name, status in targets.items() if status == "fail"]
    weak_tasks = [
        task
        for task, row in scored["tasks"].items()
        if (row["workflows"]["ask_modelryx"]["completion_rate"] or 0) < CRITICAL_TASK_COMPLETION
        and not math.isclose(
            row["workflows"]["ask_modelryx"]["completion_rate"] or 0,
            CRITICAL_TASK_COMPLETION,
            abs_tol=1e-12,
        )
    ]
    if failed or weak_tasks:
        raise GateError(
            "missed: "
            + ", ".join(failed + [f"{task} completion < 80%" for task in weak_tasks])
        )
    overall = scored["overall"]
    return (
        f"{scored['participant_count']} participants on {scored['study']['date']}: completion "
        f"{_rate(overall['workflows']['ask_modelryx']['completion_rate'])}, median time "
        f"-{_rate(overall['verified_time']['median_reduction'])}, supported claims "
        f"{_rate(overall['evidence_review']['support_rate'])}"
    )


def check_sign_off(record, release):
    if record.get("version") != VERSION:
        raise GateError("use a sign-off record from --template sign-off")
    _same_commit(record.get("commit"), release, "Sign-off")
    if str(record.get("search_corpus_version")) != release["search_corpus_version"]:
        raise GateError("the sign-off names another corpus version")
    signed = _iso_date(record.get("date"), "Sign-off")
    approvers = record.get("approvers") or {}
    missing = [role for role in SIGN_OFF_ROLES if not _text(approvers.get(role))]
    if missing:
        raise GateError("no name for: " + ", ".join(missing))
    if record.get("decision") != "approve":
        raise GateError(f"decision is {record.get('decision') or 'empty'}, not approve")
    return f"approved {signed.isoformat()} by " + ", ".join(
        f"{approvers[role]} ({role})" for role in SIGN_OFF_ROLES
    )


def check_defect_review(record, release):
    if record.get("version") != VERSION:
        raise GateError("use a defect review record from --template defect-review")
    _same_commit(record.get("commit"), release, "Defect review")
    reviewed = _iso_date(record.get("date"), "Defect review")
    if not all(_text(record.get(key)) for key in ("tracker", "query", "reviewed_by")):
        raise GateError("name the tracker, the query used and who reviewed it")
    counts = [record.get("open_severity_1"), record.get("open_severity_2")]
    if any(type(value) is not int or value < 0 for value in counts):
        raise GateError("fill in the open severity-1 and severity-2 counts")
    if sum(counts):
        raise GateError(f"{counts[0]} severity-1 and {counts[1]} severity-2 issues open")
    return f"0 open severity-1/2 in {record['tracker']} on {reviewed.isoformat()}"


CHECKS = {
    "search_corpus": check_search_corpus,
    "search_provider": check_search_provider,
    "assistant_quality": check_assistant_quality,
    "latency_deterministic": check_latency_deterministic,
    "latency_provider": check_latency_provider,
    "first_text": check_first_text,
    "user_study": check_user_study,
    "sign_off": check_sign_off,
    "defect_review": check_defect_review,
}


# --------------------------------------------------------------------------- manifest


def _read_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.keys() != {"version", "release", "evidence"}:
        raise ValueError("Use a manifest from --template")
    if manifest["version"] != VERSION:
        raise ValueError(f"Manifest version must be {VERSION}")
    release, evidence = manifest["release"], manifest["evidence"]
    if not isinstance(release, dict) or release.keys() != set(RELEASE_FIELDS):
        raise ValueError("The manifest release must contain " + ", ".join(RELEASE_FIELDS))
    empty = [key for key in RELEASE_FIELDS if not _text(release[key])]
    if empty:
        raise ValueError("Fill in the manifest release " + ", ".join(empty))
    if not isinstance(evidence, dict) or evidence.keys() != set(EVIDENCE):
        raise ValueError("The manifest evidence must contain " + ", ".join(EVIDENCE))
    if any(not isinstance(value, str) for value in evidence.values()):
        raise ValueError("Evidence entries are file paths (empty while pending)")
    return release, evidence


def _load(path):
    with path.open(encoding="utf-8-sig") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise GateError(f"{path.name} is not a JSON object")
    return value


def check_gates(manifest, base):
    release, evidence = _read_manifest(manifest)
    gates = []
    for gate_id, title, key, waits_on in GATES:
        row = {"id": gate_id, "gate": title, "evidence": evidence[key] or None}
        if not evidence[key].strip():
            row.update(status="pending", waits_on=waits_on, detail="no evidence yet")
        else:
            path = (base / evidence[key]).resolve()
            try:
                row["detail"] = CHECKS[gate_id](_load(path), release)
                row.update(status="pass", waits_on=NOTHING)
            except OSError as error:
                row.update(status="fail", waits_on=waits_on, detail=f"cannot read: {error}")
            except ValueError as error:
                row.update(status="fail", waits_on=waits_on, detail=f"invalid JSON: {error}")
            except GateError as error:
                row.update(status="fail", waits_on=waits_on, detail=str(error))
            except (KeyError, TypeError, AttributeError) as error:
                row.update(
                    status="fail",
                    waits_on=waits_on,
                    detail=f"unexpected report format ({type(error).__name__}: {error})",
                )
        gates.append(row)
    passed = all(row["status"] == "pass" for row in gates)
    return {
        "version": VERSION,
        "release": release,
        "checked_on": date.today().isoformat(),
        "gates": gates,
        "summary": {
            status: sum(row["status"] == status for row in gates)
            for status in ("pass", "fail", "pending")
        },
        "all_passed": passed,
        # MODELRYX_AI_RELEASE_STAGE to deploy with: Preview until every gate passes.
        "release_stage": "general" if passed else "preview",
    }


def to_markdown(report):
    label = {"pass": "Pass", "fail": "Fail", "pending": "Pending"}
    lines = [
        f"Pilot gates for commit {report['release']['commit']}, chat model "
        f"{report['release']['chat_model']}, checked {report['checked_on']}.",
        "",
        "| Gate | Status | Waits on | Evidence |",
        "| --- | --- | --- | --- |",
    ]
    for row in report["gates"]:
        waits = "" if row["status"] == "pass" else row["waits_on"]
        detail = str(row["detail"]).replace("|", "\\|")
        lines.append(f"| {row['gate']} | {label[row['status']]} | {waits} | {detail} |")
    lines += [
        "",
        f"Release stage: **{report['release_stage']}** "
        f"({report['summary']['pass']} of {len(report['gates'])} gates pass).",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("manifest", nargs="?", type=Path)
    parser.add_argument(
        "--template",
        nargs="?",
        const="manifest",
        choices=sorted(TEMPLATES),
        help="print a blank manifest, sign-off or defect review record",
    )
    parser.add_argument("--markdown", action="store_true", help="print a Markdown table")
    parser.add_argument(
        "--require-all", action="store_true", help="exit 1 unless every gate passes"
    )
    args = parser.parse_args(argv)
    if args.template:
        if args.manifest or args.markdown or args.require_all:
            parser.error("--template takes no other arguments")
        print(json.dumps(TEMPLATES[args.template](), indent=2))
        return 0
    if args.manifest is None:
        parser.error("Provide a manifest or use --template")
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        report = check_gates(manifest, args.manifest.resolve().parent)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(to_markdown(report) if args.markdown else json.dumps(report, indent=2))
    failed = report["summary"]["fail"] > 0
    return int(failed or (args.require_all and not report["all_passed"]))


if __name__ == "__main__":
    sys.exit(main())
