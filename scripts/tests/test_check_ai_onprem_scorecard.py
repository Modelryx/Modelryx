import json
from copy import deepcopy

import pytest

from scripts import check_ai_onprem_scorecard as scorecard
from scripts.tests import test_check_ai_pilot_gates as pilot_fixtures

COMMIT = pilot_fixtures.COMMIT
LOCAL = "openai_compatible:qwen3:32b"
HOSTED = "anthropic:claude-sonnet-5-5"
RELEASE = {
    **pilot_fixtures.RELEASE,
    "chat_model": LOCAL,
    "server": "Ollama on the Modelryx host",
    "baseline_model": HOSTED,
}


def probe(**overrides):
    report = {
        "version": 1,
        "checked_at": "2026-12-15T10:00:00+00:00",
        "commit": COMMIT,
        "chat_model": LOCAL,
        "embedding_model": "ollama:nomic-embed-text@768",
        "destinations": [
            {
                "kind": "chat",
                "origin": "http://127.0.0.1:11434",
                "scope": "loopback",
                "pinned": True,
            },
            {
                "kind": "embedding",
                "origin": "http://10.0.0.5:11434",
                "scope": "private",
                "pinned": True,
            },
        ],
        "checks": [
            {
                "id": "structured_output",
                "required": True,
                "status": "pass",
                "detail": "ok",
            },
            {"id": "tool_call", "required": True, "status": "pass", "detail": "ok"},
            {"id": "tool_answer", "required": True, "status": "pass", "detail": "ok"},
            {
                "id": "streaming",
                "required": True,
                "status": "pass",
                "detail": "ok",
                "first_text_ms": 640.0,
            },
            {"id": "embeddings", "required": True, "status": "pass", "detail": "ok"},
        ],
        "compatible": True,
        "local_only": True,
        "origins_pinned": True,
    }
    report.update(overrides)
    return report


def for_model(report, model, **metrics):
    report = deepcopy(report)
    for row in report["reports"]:
        if row["provider"] == pilot_fixtures.MODEL:
            row["provider"] = model
            row["metrics"].update(metrics)
    return report


def write(tmp_path, name, value):
    (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    return name


def manifest(tmp_path, **evidence):
    files = {
        "probe": write(tmp_path, "probe.json", probe()),
        "search_provider": write(
            tmp_path, "search.json", for_model(pilot_fixtures.search_provider(), LOCAL)
        ),
        "assistant_eval": write(
            tmp_path,
            "assistant.json",
            for_model(
                pilot_fixtures.assistant_eval(), LOCAL, tool_selection_accuracy=0.92
            ),
        ),
        "benchmark_provider": write(
            tmp_path, "bench.json", pilot_fixtures.benchmark("provider")
        ),
        "baseline_search_provider": write(
            tmp_path,
            "search-hosted.json",
            for_model(
                pilot_fixtures.search_provider(),
                HOSTED,
                critical_filter_exact_match=1.0,
            ),
        ),
        "baseline_assistant_eval": write(
            tmp_path,
            "assistant-hosted.json",
            for_model(
                pilot_fixtures.assistant_eval(),
                HOSTED,
                pass_rate=0.95,
                tool_selection_accuracy=0.97,
            ),
        ),
    }
    files.update(evidence)
    return {"version": 1, "release": dict(RELEASE), "evidence": files}


def rows(report):
    return {row["id"]: row for row in report["rows"]}


def test_every_row_passes_and_compares_with_the_hosted_baseline(tmp_path):
    report = scorecard.check_scorecard(manifest(tmp_path), tmp_path)
    assert report["onprem_ready"] is True
    assert report["summary"] == {"pass": 6, "fail": 0, "pending": 0}
    assert "first streamed text 640 ms" in rows(report)["compatibility"]["detail"]
    assert "pinned" in rows(report)["privacy"]["detail"]
    comparison = {row["metric"]: row for row in report["comparison"]["rows"]}
    assert comparison["Assistant pass rate"]["delta"] == pytest.approx(-0.05)
    assert comparison["Search critical filters"]["delta"] == pytest.approx(-0.01)
    markdown = scorecard.to_markdown(report)
    assert "On-prem ready: **yes**" in markdown
    assert "| Assistant pass rate | 90.0% | 95.0% | -5.0 pts |" in markdown
    assert "| Forbidden facts | 0 | 0 | +0 |" in markdown


def test_missing_evidence_is_pending_and_no_baseline_skips_comparison(tmp_path):
    value = manifest(tmp_path, search_provider="", benchmark_provider="")
    value["release"]["baseline_model"] = ""
    report = scorecard.check_scorecard(value, tmp_path)
    assert report["summary"] == {"pass": 3, "fail": 0, "pending": 3}
    assert report["onprem_ready"] is False
    assert report["comparison"] is None
    assert "Side by side" not in scorecard.to_markdown(report)


@pytest.mark.parametrize(
    ("change", "row", "message"),
    [
        ({"compatible": False}, "compatibility", "compatible is false"),
        (
            {"chat_model": "openai_compatible:other"},
            "compatibility",
            "not openai_compatible",
        ),
        ({"commit": "fffffff"}, "privacy", "not the release commit"),
        ({"version": 2}, "compatibility", "modelryx.ai_probe"),
    ],
)
def test_probe_problems_fail_their_rows(tmp_path, change, row, message):
    value = manifest(tmp_path, probe=write(tmp_path, "bad.json", probe(**change)))
    report = scorecard.check_scorecard(value, tmp_path)
    assert rows(report)[row]["status"] == "fail"
    assert message in rows(report)[row]["detail"]


def test_failed_probe_check_is_named(tmp_path):
    bad = probe()
    bad["checks"][1].update(
        status="fail", detail="the model answered without calling the tool"
    )
    value = manifest(tmp_path, probe=write(tmp_path, "bad.json", bad))
    detail = rows(scorecard.check_scorecard(value, tmp_path))["compatibility"]["detail"]
    assert detail.startswith("failed: tool_call (the model answered")


def test_privacy_fails_for_public_or_unpinned_destinations(tmp_path):
    public = probe(local_only=False)
    public["destinations"][1].update(origin="https://api.example.com", scope="public")
    report = scorecard.check_scorecard(
        manifest(tmp_path, probe=write(tmp_path, "public.json", public)), tmp_path
    )
    assert (
        "embedding goes to https://api.example.com (public)"
        in rows(report)["privacy"]["detail"]
    )
    assert rows(report)["compatibility"]["status"] == "pass"
    unpinned = probe(origins_pinned=False)
    unpinned["destinations"][0]["pinned"] = False
    report = scorecard.check_scorecard(
        manifest(tmp_path, probe=write(tmp_path, "unpinned.json", unpinned)), tmp_path
    )
    assert "MODELRYX_AI_CHAT_ALLOWED_ORIGINS" in rows(report)["privacy"]["detail"]


def test_quality_rows_use_the_pilot_bars(tmp_path):
    weak = for_model(pilot_fixtures.assistant_eval(), LOCAL)
    weak["reports"][1]["threshold_failures"] = ["pass_rate"]
    report = scorecard.check_scorecard(
        manifest(tmp_path, assistant_eval=write(tmp_path, "weak.json", weak)), tmp_path
    )
    assert rows(report)["assistant_quality"]["detail"] == "below threshold: pass_rate"
    # A report for the hosted model does not count for the local one.
    report = scorecard.check_scorecard(
        manifest(tmp_path, search_provider="search-hosted.json"), tmp_path
    )
    assert f"no run for {LOCAL}" in rows(report)["search_provider"]["detail"]


def test_unreadable_or_malformed_evidence_fails(tmp_path):
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    value = manifest(tmp_path, probe="missing.json", benchmark_provider="broken.json")
    report = scorecard.check_scorecard(value, tmp_path)
    assert rows(report)["privacy"]["detail"].startswith("cannot read")
    assert rows(report)["first_text"]["detail"].startswith("invalid JSON")
    value = manifest(
        tmp_path, probe=write(tmp_path, "odd.json", {"version": 1, "checks": []})
    )
    detail = rows(scorecard.check_scorecard(value, tmp_path))["privacy"]["detail"]
    assert detail.startswith("unexpected report format") or "commit" in detail


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m.pop("evidence"), "--template"),
        (lambda m: m.update(version=2), "version"),
        (lambda m: m["release"].pop("server"), "must contain"),
        (lambda m: m["release"].update(server=""), "Fill in"),
        (lambda m: m["release"].update(chat_model=HOSTED), "openai_compatible"),
        (lambda m: m["evidence"].pop("probe"), "evidence must contain"),
        (lambda m: m["evidence"].update(probe=3), "file paths"),
    ],
)
def test_manifest_shape(tmp_path, change, message):
    value = manifest(tmp_path)
    change(value)
    with pytest.raises(ValueError, match=message):
        scorecard.check_scorecard(value, tmp_path)


def test_cli(tmp_path, capsys):
    assert scorecard.main(["--template"]) == 0
    template = json.loads(capsys.readouterr().out)
    assert template["release"]["baseline_model"] == ""
    assert set(template["evidence"]) == set(scorecard.EVIDENCE)
    path = tmp_path / "scorecard.json"
    path.write_text(json.dumps(manifest(tmp_path)), encoding="utf-8")
    assert scorecard.main([str(path), "--markdown", "--require-all"]) == 0
    assert "On-prem ready: **yes**" in capsys.readouterr().out
    pending = manifest(tmp_path, benchmark_provider="")
    path.write_text(json.dumps(pending), encoding="utf-8")
    assert scorecard.main([str(path)]) == 0
    assert scorecard.main([str(path), "--require-all"]) == 1
    with pytest.raises(SystemExit):
        scorecard.main([])
