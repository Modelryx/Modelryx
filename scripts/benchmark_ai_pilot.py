"""Measure Ask Modelryx workflows on a configured test deployment."""

import argparse
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

OPERATIONS = (
    "assisted_search",
    "structured_search",
    "search_refinement",
    "saved_comparison",
    "comparison_explanation",
    "change_review",
    "assistant_stream",
)
CASE_IDS = ("current_revision_id", "released_revision_id", "comparison_id", "change_id")
ASSEMBLY_IMPACT_SCOPES = ("current", "released")
STREAM_PATH = "/ai/assistant/messages/stream"


class ProbeError(Exception):
    """Carry a short failure label for the aggregate report."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, url, token):
        target = urllib.parse.urlsplit(url)
        port = target.port
        if (
            target.scheme not in {"http", "https"}
            or not target.hostname
            or port == 0
            or any(char.isspace() for char in url)
            or target.username is not None
            or target.password is not None
            or "?" in url
            or "#" in url
        ):
            raise ValueError(
                "Use an HTTP(S) server address without credentials, query, or fragment"
            )
        self.base = url.rstrip("/")
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path, payload=None, *, status=200):
        body = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            f"{self.base}/api/v1{path}",
            data=body,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        started = time.perf_counter()
        try:
            with self.opener.open(request, timeout=60) as response:
                if response.status != status:
                    raise ProbeError(f"http_{response.status}")
                data = response.read()
        except urllib.error.HTTPError as error:
            error.close()
            raise ProbeError(f"http_{error.code}") from None
        except (OSError, ValueError):
            raise ProbeError("transport_error") from None
        elapsed_ms = (time.perf_counter() - started) * 1000
        try:
            result = json.loads(data)
        except (UnicodeError, ValueError):
            raise ProbeError("invalid_json") from None
        if not isinstance(result, dict):
            raise ProbeError("invalid_response")
        return result, elapsed_ms

    def stream(self, path, payload):
        """POST and read server-sent events, timing each event from the request start.

        Returns ``[(event, data, elapsed_ms), ...]`` in arrival order.
        """
        request = urllib.request.Request(
            f"{self.base}/api/v1{path}",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
        )
        started = time.perf_counter()
        events = []
        try:
            with self.opener.open(request, timeout=120) as response:
                if response.status != 200:
                    raise ProbeError(f"http_{response.status}")
                event, data = None, []
                for raw in response:
                    line = raw.decode("utf-8").rstrip("\r\n")
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].strip())
                    elif not line and event is not None:
                        elapsed_ms = (time.perf_counter() - started) * 1000
                        try:
                            body = json.loads("\n".join(data) or "{}")
                        except ValueError:
                            raise ProbeError("invalid_json") from None
                        events.append((event, body, elapsed_ms))
                        event, data = None, []
        except urllib.error.HTTPError as error:
            error.close()
            raise ProbeError(f"http_{error.code}") from None
        except (OSError, UnicodeError, ValueError):
            raise ProbeError("transport_error") from None
        return events


def _template(*, assembly_impact=False):
    case = {"query": "Find part ABC-100", **dict.fromkeys(CASE_IDS, "")}
    if assembly_impact:
        case["assembly_impact"] = {
            scope: {"assembly_revision_ids": [""], "coverage": "complete"}
            for scope in ASSEMBLY_IMPACT_SCOPES
        }
    return {
        "version": 1,
        "commit": "",
        "dataset": "",
        "hardware": "",
        "configuration": "",
        "chat_mode": "provider" if assembly_impact else "deterministic",
        "cases": [case],
    }


def _canonical_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _validate_profile(profile):
    fields = {
        "version",
        "commit",
        "dataset",
        "hardware",
        "configuration",
        "chat_mode",
        "cases",
    }
    if (
        not isinstance(profile, dict)
        or profile.keys() != fields
        or type(profile["version"]) is not int
        or profile["version"] != 1
    ):
        raise ValueError("Use a version 1 profile from --template")
    for key in ("commit", "dataset", "hardware", "configuration"):
        if not isinstance(profile[key], str) or not profile[key].strip():
            raise ValueError(f"Fill in the profile's {key}")
    if profile["chat_mode"] not in ("deterministic", "provider"):
        raise ValueError("chat_mode must be deterministic or provider")
    if not isinstance(profile["cases"], list) or not profile["cases"]:
        raise ValueError("Provide at least one benchmark case")
    for number, case in enumerate(profile["cases"], start=1):
        fields = {"query", *CASE_IDS}
        if not isinstance(case, dict) or not fields <= case.keys() <= fields | {
            "assembly_impact"
        }:
            raise ValueError(f"Case {number} must contain the query and all four IDs")
        query = case["query"]
        if not isinstance(query, str) or not 2 <= len(query.strip()) <= 2000:
            raise ValueError(f"Case {number} needs a search query of 2–2000 characters")
        for key in CASE_IDS:
            if not _canonical_uuid(case[key]):
                raise ValueError(f"Case {number} needs a canonical UUID for {key}")
        if case["current_revision_id"] == case["released_revision_id"]:
            raise ValueError(
                f"Case {number} needs distinct current and released revisions"
            )
        if "assembly_impact" not in case:
            continue
        impact = case["assembly_impact"]
        if profile["chat_mode"] != "provider":
            raise ValueError(f"Case {number} needs provider mode for assembly impact")
        if not isinstance(impact, dict) or impact.keys() != set(ASSEMBLY_IMPACT_SCOPES):
            raise ValueError(
                f"Case {number} needs current and released assembly impact expectations"
            )
        for scope, expected in impact.items():
            label = f"Case {number} {scope} assembly impact"
            if not isinstance(expected, dict) or expected.keys() != {
                "assembly_revision_ids",
                "coverage",
            }:
                raise ValueError(f"{label} needs assembly revision IDs and coverage")
            ids = expected["assembly_revision_ids"]
            if (
                not isinstance(ids, list)
                or not all(_canonical_uuid(value) for value in ids)
                or len(set(ids)) != len(ids)
            ):
                raise ValueError(
                    f"{label} needs a list of unique canonical assembly revision UUIDs"
                )
            if expected["coverage"] not in ("complete", "partial"):
                raise ValueError(f"{label} coverage must be complete or partial")
    return profile


def _check_search(response, revision_id, parser, scope):
    trace = response["trace"]
    if trace["parser"] != parser:
        raise ProbeError("parser_mismatch")
    if trace["revision_scope"] != scope or not any(
        row["revision_id"] == revision_id for row in response["results"]
    ):
        raise ProbeError("search_evidence_mismatch")
    if not isinstance(response["interpretation"], dict):
        raise ProbeError("invalid_response")


def _check_comparison(response, case):
    if (
        response["id"] != case["comparison_id"]
        or response["from_revision_id"] != case["released_revision_id"]
        or response["to_revision_id"] != case["current_revision_id"]
        or not response["from_snapshot_id"]
        or not response["to_snapshot_id"]
    ):
        raise ProbeError("comparison_evidence_mismatch")


def _check_explanation(response, comparison, chat_mode):
    mode = "AI" if chat_mode == "provider" else "DETERMINISTIC"
    if response["mode"] != mode:
        raise ProbeError("explanation_mode_mismatch")
    valid_keys = {
        change["change_key"]
        for domain in comparison["domains"]
        if domain["status"] in {"COMPLETED", "UNCHANGED"}
        for change in domain["changes"]
    }
    keys = response["verified_change_keys"]
    if (
        response["comparison_id"] != comparison["id"]
        or not isinstance(response["id"], str)
        or not response["id"]
        or not keys
        or not set(keys) <= valid_keys
    ):
        raise ProbeError("comparison_evidence_mismatch")


def _check_change(response, case):
    if (
        response["id"] != case["change_id"]
        or response["status"] != "IN_REVIEW"
        or not response["can_release"]
        or not any(
            target["comparison_id"] == case["comparison_id"]
            and target["before_revision_id"] == case["released_revision_id"]
            and target["after_revision_id"] == case["current_revision_id"]
            for target in response["revisions"]
        )
    ):
        raise ProbeError("change_evidence_mismatch")
    if response["release_blocker"] and (response["release_blocker_source"] or {}).get(
        "section"
    ) not in {
        "package",
        "tasks",
        "revisions",
    }:
        raise ProbeError("change_evidence_mismatch")


def _check_assembly_impact(response, case, scope):
    if response["assembly_scope"] != scope:
        raise ProbeError("assembly_scope_mismatch")
    if (
        response["conversation_id"] is not None
        or response["message_id"] is not None
        or response["feedback_available"] is not False
        or response["retained_until"] is not None
    ):
        raise ProbeError("assembly_impact_retained")
    expected = case["assembly_impact"][scope]
    coverage = response["assembly_impact_coverage"]
    warnings = response["warnings"]
    if (
        coverage["status"] != expected["coverage"]
        or type(coverage["retrieved_revisions"]) is not int
        or type(coverage["checked_revisions"]) is not int
        or coverage["retrieved_revisions"] != 1
        or coverage["checked_revisions"] != 1
        or not isinstance(warnings, list)
        or (
            expected["coverage"] == "partial"
            and not any(
                isinstance(warning, str) and warning.strip() for warning in warnings
            )
        )
    ):
        raise ProbeError("assembly_impact_coverage_mismatch")
    source_types = {"SEARCH_RESULT": [], "REVISION": [], "ASSEMBLY": []}
    for row in response["sources"]:
        source_types[row["metadata"]["reference_type"]].append(row)
    revision = case["current_revision_id"]
    search = source_types["SEARCH_RESULT"]
    checked = source_types["REVISION"]
    assemblies = source_types["ASSEMBLY"]
    labels = {row["label"] for row in checked}
    if (
        {row["revision_id"] for row in search} != {revision}
        or {row["revision_id"] for row in checked} != {revision}
        or {row["revision_id"] for row in assemblies}
        != set(expected["assembly_revision_ids"])
        or any(not re.fullmatch(r"T[1-9][0-9]*", label) for label in labels)
        or any(row["label"] not in labels for row in assemblies)
        or not any(f"[{label}]" in response["answer"] for label in labels)
    ):
        raise ProbeError("assembly_impact_evidence_mismatch")
    matches = response["assembly_impact_matches"]
    if len(matches) != 1 or matches[0]["revision_id"] != revision:
        raise ProbeError("assembly_impact_evidence_mismatch")
    usage = matches[0]["usage"]
    if (
        usage is None
        or usage["evidence_id"] not in labels
        or {row["revision_id"] for row in usage["assemblies"]}
        != set(expected["assembly_revision_ids"])
    ):
        raise ProbeError("assembly_impact_evidence_mismatch")


def _check_stream(events, case):
    """Return (first visible text ms, total ms, streamed) for one streamed answer.

    First visible text is the first ``delta`` (draft model text) or, when the answer arrives
    without a draft, the ``answer`` event itself: what the user waits for before reading.
    """
    names = [name for name, _, _ in events]
    if "error" in names:
        status = next(body for name, body, _ in events if name == "error").get("status")
        raise ProbeError(f"stream_error_{status}")
    if names.count("answer") != 1 or names[-1] != "answer":
        raise ProbeError("stream_incomplete")
    answer, total_ms = events[-1][1], events[-1][2]
    if (
        not isinstance(answer.get("answer"), str)
        or not answer["answer"].strip()
        or answer.get("intent") == "GUIDANCE"
        or not any(
            row.get("revision_id") == case["current_revision_id"]
            for row in answer.get("references") or []
        )
    ):
        raise ProbeError("stream_evidence_mismatch")
    first = next(
        elapsed for name, _, elapsed in events if name in {"delta", "answer"}
    )
    return first, total_ms, "delta" in names


def _new_samples(operations):
    return {
        name: {
            "wall_ms": [],
            "execution_ms": [],
            "first_text_ms": [],
            "streamed": 0,
            "failures": Counter(),
        }
        for name in operations
    }


def _iterate(client, case, chat_mode, samples):
    def measure(name, path, check, payload=None, *, status=200):
        try:
            body, elapsed = client.request(path, payload, status=status)
            check(body)
            if name == "structured_search":
                execution = body["trace"]["duration_ms"]
                if (
                    type(execution) not in (int, float)
                    or not math.isfinite(execution)
                    or execution < 0
                ):
                    raise ProbeError("invalid_response")
                samples[name]["execution_ms"].append(execution)
            samples[name]["wall_ms"].append(elapsed)
            return body
        except ProbeError as error:
            samples[name]["failures"][str(error)] += 1
        except (KeyError, TypeError, ValueError, OverflowError):
            samples[name]["failures"]["invalid_response"] += 1
        return None

    parser = "llm" if chat_mode == "provider" else "deterministic"
    initial = measure(
        "assisted_search",
        "/ai/search",
        lambda body: _check_search(
            body, case["current_revision_id"], parser, "current"
        ),
        {"query": case["query"], "limit": 50},
    )
    if initial is not None:

        def check_structured(body):
            _check_search(body, case["current_revision_id"], "direct", "current")
            expected = {
                (row["item_id"], row["revision_id"]) for row in initial["results"]
            }
            actual = {(row["item_id"], row["revision_id"]) for row in body["results"]}
            if actual != expected or body["total"] != initial["total"]:
                raise ProbeError("search_evidence_mismatch")

        measure(
            "structured_search", "/search", check_structured, initial["interpretation"]
        )
        measure(
            "search_refinement",
            "/ai/search",
            lambda body: _check_search(
                body, case["released_revision_id"], "deterministic", "released"
            ),
            {
                "query": "Only released",
                "refine_from": initial["interpretation"],
                "limit": 50,
            },
        )

    comparison_path = f"/revision-comparisons/{case['comparison_id']}"
    comparison = measure(
        "saved_comparison", comparison_path, lambda body: _check_comparison(body, case)
    )
    explanation = None
    if comparison is not None:
        explanation = measure(
            "comparison_explanation",
            comparison_path + "/explanations",
            lambda body: _check_explanation(body, comparison, chat_mode),
            {"comparison_only": True, "level": "QUICK"},
            status=201,
        )
    measure(
        "change_review",
        f"/engineering-changes/{case['change_id']}",
        lambda body: _check_change(body, case),
    )
    try:
        first, total, streamed = _check_stream(
            client.stream(
                STREAM_PATH, {"message": case["query"], "context": {}}
            ),
            case,
        )
        sample = samples["assistant_stream"]
        sample["wall_ms"].append(total)
        sample["first_text_ms"].append(first)
        sample["streamed"] += streamed
    except ProbeError as error:
        samples["assistant_stream"]["failures"][str(error)] += 1
    except (AttributeError, KeyError, TypeError, ValueError, StopIteration):
        samples["assistant_stream"]["failures"]["invalid_response"] += 1
    for scope in case.get("assembly_impact", {}):
        measure(
            f"assembly_impact_{scope}",
            "/ai/query",
            lambda body, scope=scope: _check_assembly_impact(body, case, scope),
            {
                "question": case["query"],
                "assembly_scope": scope,
                "retain_for_feedback": False,
            },
        )
    return explanation["id"] if explanation is not None else None


def _p95(values):
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None


def benchmark(client, profile, iterations, warmups):
    if iterations < len(profile["cases"]):
        raise ValueError("Use enough iterations to cover every benchmark case")
    expected = dict.fromkeys(OPERATIONS, iterations)
    impact_samples = sum(
        "assembly_impact" in profile["cases"][index % len(profile["cases"])]
        for index in range(iterations)
    )
    if impact_samples:
        expected.update(
            {
                f"assembly_impact_{scope}": impact_samples
                for scope in ASSEMBLY_IMPACT_SCOPES
            }
        )
    warmup_samples = _new_samples(expected)
    observed_explanations = set()
    for index in range(warmups):
        explanation_id = _iterate(
            client,
            profile["cases"][index % len(profile["cases"])],
            profile["chat_mode"],
            warmup_samples,
        )
        if explanation_id is not None:
            observed_explanations.add(explanation_id)
    samples = _new_samples(expected)
    reused = 0
    for index in range(iterations):
        explanation_id = _iterate(
            client,
            profile["cases"][index % len(profile["cases"])],
            profile["chat_mode"],
            samples,
        )
        if explanation_id is not None:
            reused += explanation_id in observed_explanations
            observed_explanations.add(explanation_id)
    results = {}
    for name, sample in samples.items():
        count = len(sample["wall_ms"])
        results[name] = {
            "samples": count,
            "errors": dict(sample["failures"]),
            "skipped": expected[name] - count - sum(sample["failures"].values()),
            "request_p95_ms": _p95(sample["wall_ms"]),
        }
        if name == "structured_search":
            results[name]["execution_p95_ms"] = _p95(sample["execution_ms"])
        if name == "assistant_stream":
            results[name]["first_text_p95_ms"] = _p95(sample["first_text_ms"])
            results[name]["streamed_samples"] = sample["streamed"]
    results["comparison_explanation"]["reused_within_run"] = reused
    warmup_errors = {
        name: dict(sample["failures"])
        for name, sample in warmup_samples.items()
        if sample["failures"]
    }
    complete = not warmup_errors and all(
        row["samples"] == expected[name] for name, row in results.items()
    )
    gate_values = {
        "structured_search_execution": ("structured_search", "execution_p95_ms", 500),
        "assisted_search_request": ("assisted_search", "request_p95_ms", 5000),
        # S8/S10: a streamed answer shows its first text within 2 s.
        "assistant_first_text": ("assistant_stream", "first_text_p95_ms", 2000),
    }
    targets = {}
    for name, (operation, metric, limit) in gate_values.items():
        result = results[operation]
        usable = result["samples"] == iterations and operation not in warmup_errors
        targets[name] = {
            "p95_limit_ms": limit,
            "status": (
                "pending"
                if not usable
                else "pass"
                if result[metric] < limit
                else "fail"
            ),
        }
    return {
        "version": 1,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        **{
            key: profile[key]
            for key in ("commit", "dataset", "hardware", "configuration", "chat_mode")
        },
        "cases": len(profile["cases"]),
        "iterations": iterations,
        "warmups": warmups,
        "warmup_errors": warmup_errors,
        "operations": results,
        "complete": complete,
        "targets": targets,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, nargs="?")
    parser.add_argument("--template", action="store_true")
    parser.add_argument(
        "--assembly-impact",
        action="store_true",
        help="Include assembly impact in the template",
    )
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--require-targets", action="store_true")
    args = parser.parse_args(argv)
    if args.template:
        print(json.dumps(_template(assembly_impact=args.assembly_impact), indent=2))
        return 0
    if args.assembly_impact:
        parser.error("--assembly-impact is used with --template")
    if args.profile is None or args.iterations < 1 or args.warmups < 0:
        parser.error("Provide a profile, positive iterations, and nonnegative warmups")
    token = os.getenv("MODELRYX_PILOT_TOKEN", "").strip()
    if not token:
        parser.error("Set MODELRYX_PILOT_TOKEN to a test deployment token")
    try:
        with args.profile.open(encoding="utf-8-sig") as stream:
            profile = _validate_profile(json.load(stream))
        report = benchmark(
            Client(args.url, token), profile, args.iterations, args.warmups
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, allow_nan=False))
    missed = any(target["status"] != "pass" for target in report["targets"].values())
    return int(not report["complete"] or (args.require_targets and missed))


if __name__ == "__main__":
    raise SystemExit(main())
