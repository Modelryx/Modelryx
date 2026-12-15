"""Score an on-prem (local OpenAI-compatible) chat model for Ask Modelryx (L3).

The on-prem scorecard holds a local model to the same quality and latency bars as the pilot
release gates (scripts/check_ai_pilot_gates.py), and adds what only matters on-prem: the
server's compatibility with Ask Modelryx, and proof that no engineering data leaves the
network. Optionally it compares the local model side by side with a hosted baseline.

    python scripts/check_ai_onprem_scorecard.py --template > onprem-scorecard.json
    python scripts/check_ai_onprem_scorecard.py onprem-scorecard.json [--markdown] [--require-all]

Evidence files (paths relative to the manifest's folder; leave empty while pending):

- probe: ``python -m modelryx.ai_probe --output probe.json`` on the Modelryx server
- search_provider / assistant_eval: the evaluation CLIs with
  ``--provider openai_compatible:<model> --base-url <local URL>``
- benchmark_provider: scripts/benchmark_ai_pilot.py against a server using the local model
- baseline_search_provider / baseline_assistant_eval (optional): the same evaluations for
  ``release.baseline_model``, a hosted model, for the side-by-side comparison

The local model is "on-prem ready" only when every row passes for the manifest's commit.
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

try:  # imported as scripts.check_ai_onprem_scorecard (tests) or run as a script
    from scripts import check_ai_pilot_gates as pilot
except ImportError:  # pragma: no cover - exercised when run directly
    import check_ai_pilot_gates as pilot

VERSION = 1
EVIDENCE = (
    "probe",
    "search_provider",
    "assistant_eval",
    "benchmark_provider",
    "baseline_search_provider",
    "baseline_assistant_eval",
)
# server: e.g. "Ollama 0.13 on the Modelryx host"; baseline_model may stay empty.
RELEASE_FIELDS = (*pilot.RELEASE_FIELDS, "server", "baseline_model")
OPTIONAL_RELEASE_FIELDS = ("baseline_model",)
GateError = pilot.GateError

ROWS = (
    # id, title, evidence key
    (
        "compatibility",
        "Server runs Ask Modelryx (schema output, tools, citations, streaming)",
        "probe",
    ),
    ("privacy", "No engineering data leaves the network; destinations pinned", "probe"),
    (
        "search_provider",
        "Search interpretation, same bars as the pilot",
        "search_provider",
    ),
    (
        "assistant_quality",
        "Assistant question set, same bars as the pilot",
        "assistant_eval",
    ),
    (
        "latency_provider",
        "Search latency on the agreed dataset and hardware",
        "benchmark_provider",
    ),
    (
        "first_text",
        "Streamed answer shows first text in under 2 s",
        "benchmark_provider",
    ),
)

# Metrics shown side by side with the hosted baseline: (report, metric key, label).
COMPARISON = (
    ("assistant_eval", "pass_rate", "Assistant pass rate"),
    ("assistant_eval", "supported_claim_rate", "Supported claims"),
    ("assistant_eval", "tool_selection_accuracy", "Tool selection"),
    ("assistant_eval", "forbidden_fact_count", "Forbidden facts"),
    ("search_provider", "critical_filter_exact_match", "Search critical filters"),
    ("search_provider", "model_answer_rate", "Search model answered"),
    ("search_provider", "interpretation_p95_ms", "Search interpretation p95 (ms)"),
)


def manifest_template():
    return {
        "version": VERSION,
        "release": dict.fromkeys(RELEASE_FIELDS, ""),
        "evidence": dict.fromkeys(EVIDENCE, ""),
    }


def _probe_model(report, release):
    if report.get("version") != 1 or "checks" not in report:
        raise GateError("use a report from python -m modelryx.ai_probe")
    pilot._same_commit(report.get("commit"), release, "Probe report")
    if report.get("chat_model") != release["chat_model"]:
        raise GateError(
            f"the probe ran {report.get('chat_model')}, not {release['chat_model']}"
        )


def check_compatibility(report, release):
    _probe_model(report, release)
    failed = [
        f"{row['id']} ({row['detail']})"
        for row in report["checks"]
        if row["required"] and row["status"] != "pass"
    ]
    if failed or report.get("compatible") is not True:
        raise GateError("failed: " + "; ".join(failed or ["compatible is false"]))
    passed = [row["id"] for row in report["checks"] if row["status"] == "pass"]
    stream = next((row for row in report["checks"] if row["id"] == "streaming"), {})
    first = (
        f", first streamed text {stream['first_text_ms']:.0f} ms"
        if "first_text_ms" in stream
        else ""
    )
    return f"{len(passed)} checks pass ({', '.join(passed)}){first}"


def check_privacy(report, release):
    _probe_model(report, release)
    destinations = report["destinations"]
    leaving = [
        f"{row['kind']} goes to {row['origin']} ({row['scope']})"
        for row in destinations
        if row["scope"] not in ("loopback", "private")
    ]
    if leaving or report.get("local_only") is not True:
        raise GateError("; ".join(leaving or ["local_only is false"]))
    unpinned = [row["kind"] for row in destinations if not row["pinned"]]
    if unpinned:
        raise GateError(
            "set MODELRYX_AI_"
            + " and MODELRYX_AI_".join(kind.upper() for kind in unpinned)
            + "_ALLOWED_ORIGINS to the local origin only"
        )
    return ", ".join(
        f"{row['kind']} {row['origin']} ({row['scope']}, pinned)"
        for row in destinations
    )


CHECKS = {
    "compatibility": check_compatibility,
    "privacy": check_privacy,
    "search_provider": pilot.check_search_provider,
    "assistant_quality": pilot.check_assistant_quality,
    "latency_provider": pilot.check_latency_provider,
    "first_text": pilot.check_first_text,
}


def _read_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.keys() != {
        "version",
        "release",
        "evidence",
    }:
        raise ValueError("Use a manifest from --template")
    if manifest["version"] != VERSION:
        raise ValueError(f"Manifest version must be {VERSION}")
    release, evidence = manifest["release"], manifest["evidence"]
    if not isinstance(release, dict) or release.keys() != set(RELEASE_FIELDS):
        raise ValueError(
            "The manifest release must contain " + ", ".join(RELEASE_FIELDS)
        )
    if any(not isinstance(value, str) for value in release.values()):
        raise ValueError("Manifest release values are text")
    empty = [
        key
        for key in RELEASE_FIELDS
        if key not in OPTIONAL_RELEASE_FIELDS and not pilot._text(release[key])
    ]
    if empty:
        raise ValueError("Fill in the manifest release " + ", ".join(empty))
    if not release["chat_model"].startswith("openai_compatible:"):
        raise ValueError("chat_model is the local model as openai_compatible:<model>")
    if not isinstance(evidence, dict) or evidence.keys() != set(EVIDENCE):
        raise ValueError("The manifest evidence must contain " + ", ".join(EVIDENCE))
    if any(not isinstance(value, str) for value in evidence.values()):
        raise ValueError("Evidence entries are file paths (empty while pending)")
    return release, evidence


def _metrics(path, model):
    report = pilot._load(path)
    rows = [row for row in report.get("reports", []) if row.get("provider") == model]
    if not rows or "error" in rows[0]:
        return None
    return rows[0].get("metrics") or {}


def compare(release, evidence, base):
    """Side-by-side metrics, local model vs the hosted baseline (information, not a gate)."""
    baseline = release["baseline_model"].strip()
    if not baseline:
        return None
    rows = []
    for key in ("assistant_eval", "search_provider"):
        local_path, baseline_path = evidence[key], evidence[f"baseline_{key}"]
        try:
            local = (
                _metrics(base / local_path, release["chat_model"])
                if local_path
                else None
            )
            hosted = _metrics(base / baseline_path, baseline) if baseline_path else None
        except (OSError, ValueError, GateError, AttributeError):
            local = hosted = None
        for report, metric, label in COMPARISON:
            if report != key:
                continue
            left = (local or {}).get(metric)
            right = (hosted or {}).get(metric)
            delta = (
                left - right
                if isinstance(left, (int, float)) and isinstance(right, (int, float))
                else None
            )
            rows.append(
                {"metric": label, "local": left, "baseline": right, "delta": delta}
            )
    return {"baseline_model": baseline, "rows": rows}


def check_scorecard(manifest, base):
    release, evidence = _read_manifest(manifest)
    rows = []
    for row_id, title, key in ROWS:
        row = {"id": row_id, "check": title, "evidence": evidence[key] or None}
        if not evidence[key].strip():
            row.update(status="pending", detail="no evidence yet")
        else:
            path = (base / evidence[key]).resolve()
            try:
                row["detail"] = CHECKS[row_id](pilot._load(path), release)
                row["status"] = "pass"
            except OSError as error:
                row.update(status="fail", detail=f"cannot read: {error}")
            except ValueError as error:
                row.update(status="fail", detail=f"invalid JSON: {error}")
            except GateError as error:
                row.update(status="fail", detail=str(error))
            except (KeyError, TypeError, AttributeError) as error:
                row.update(
                    status="fail",
                    detail=f"unexpected report format ({type(error).__name__}: {error})",
                )
        rows.append(row)
    ready = all(row["status"] == "pass" for row in rows)
    return {
        "version": VERSION,
        "release": release,
        "checked_on": datetime.now(UTC).date().isoformat(),
        "rows": rows,
        "summary": {
            status: sum(row["status"] == status for row in rows)
            for status in ("pass", "fail", "pending")
        },
        "onprem_ready": ready,
        "comparison": compare(release, evidence, base),
    }


def _value(value, metric):
    if value is None:
        return "n/a"
    if "ms" in metric or "Forbidden" in metric:
        return f"{value:.0f}"
    return f"{value:.1%}"


def _delta(value, metric):
    if value is None:
        return ""
    if "ms" in metric or "Forbidden" in metric:
        return f"{value:+.0f}"
    return f"{value * 100:+.1f} pts"


def to_markdown(report):
    label = {"pass": "Pass", "fail": "Fail", "pending": "Pending"}
    release = report["release"]
    lines = [
        (
            f"On-prem scorecard for {release['chat_model']} on {release['server']}, commit "
            f"{release['commit']}, checked {report['checked_on']}."
        ),
        "",
        "| Check | Status | Evidence |",
        "| --- | --- | --- |",
    ]
    for row in report["rows"]:
        detail = str(row["detail"]).replace("|", "\\|")
        lines.append(f"| {row['check']} | {label[row['status']]} | {detail} |")
    lines += [
        "",
        (
            f"On-prem ready: **{'yes' if report['onprem_ready'] else 'no'}** "
            f"({report['summary']['pass']} of {len(report['rows'])} checks pass)."
        ),
    ]
    comparison = report["comparison"]
    if comparison:
        lines += [
            "",
            f"Side by side with {comparison['baseline_model']} (information only):",
            "",
            "| Metric | Local | Baseline | Difference |",
            "| --- | --- | --- | --- |",
        ]
        for row in comparison["rows"]:
            metric = row["metric"]
            lines.append(
                f"| {metric} | {_value(row['local'], metric)} | "
                f"{_value(row['baseline'], metric)} | {_delta(row['delta'], metric)} |"
            )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("manifest", nargs="?", type=Path)
    parser.add_argument(
        "--template", action="store_true", help="print a blank manifest"
    )
    parser.add_argument("--markdown", action="store_true", help="print Markdown tables")
    parser.add_argument(
        "--require-all", action="store_true", help="exit 1 unless every check passes"
    )
    args = parser.parse_args(argv)
    if args.template:
        if args.manifest or args.markdown or args.require_all:
            parser.error("--template takes no other arguments")
        print(json.dumps(manifest_template(), indent=2))
        return 0
    if args.manifest is None:
        parser.error("Provide a manifest or use --template")
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
        report = check_scorecard(manifest, args.manifest.resolve().parent)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(to_markdown(report) if args.markdown else json.dumps(report, indent=2))
    failed = report["summary"]["fail"] > 0
    return int(failed or (args.require_all and not report["onprem_ready"]))


if __name__ == "__main__":
    sys.exit(main())
