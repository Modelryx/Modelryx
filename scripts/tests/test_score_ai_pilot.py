import json
from copy import deepcopy

import pytest

from scripts.score_ai_pilot import _template, main, score


@pytest.fixture
def observations():
    study = _template()
    study["study"] = {
        "commit": "a1b2c3d",
        "dataset": "synthetic-pilot-a-b",
        "date": "2026-12-07",
        "configuration": "providers blocked",
    }
    for trial in study["trials"]:
        trial["completed"] = True
        if trial["workflow"] == "standard":
            trial["elapsed_seconds"] = 100
        else:
            trial["elapsed_seconds"] = 70
            trial["review"] = {
                "claims_reviewed": 100,
                "claims_supported": 98,
                "unauthorized_disclosures": 0,
            }
    return study


def test_scores_completion_paired_time_and_reviewed_claims(observations):
    report = score(observations)
    assert report["pilot_targets_met"] is True
    assert report["overall"]["workflows"]["ask_modelryx"]["completion_rate"] == 1
    assert report["overall"]["verified_time"] == {
        "paired_completions": 4,
        "standard_median_seconds": 100,
        "ask_modelryx_median_seconds": 70,
        "median_reduction": pytest.approx(0.30),
    }
    assert report["overall"]["evidence_review"]["support_rate"] == 0.98
    assert report["tasks"]["find_part"]["verified_time"]["paired_completions"] == 1
    assert (
        report["tasks"]["check_assembly_impact"]["verified_time"]["paired_completions"]
        == 1
    )
    assert "P01" not in json.dumps(report)


def test_failed_task_counts_for_completion_but_does_not_skew_paired_time(observations):
    standard, assisted = observations["trials"][:2]
    standard.update(completed=False, elapsed_seconds=1000)
    assisted.update(elapsed_seconds=900)
    report = score(observations)
    assert report["overall"]["workflows"]["standard"]["completed"] == 3
    assert report["overall"]["workflows"]["ask_modelryx"]["completed"] == 4
    assert report["overall"]["verified_time"]["paired_completions"] == 3
    assert report["overall"]["verified_time"]["ask_modelryx_median_seconds"] == 70
    assert report["tasks"]["find_part"]["verified_time"]["median_reduction"] is None


def test_partial_collection_is_pending_but_a_recorded_disclosure_fails(observations):
    observations["trials"][1]["review"]["unauthorized_disclosures"] = 1
    observations["trials"] = observations["trials"][:2]
    report = score(observations)
    assert report["pilot_targets_met"] is False
    assert report["targets"] == {
        "completion": "pending",
        "median_time_reduction": "pending",
        "claim_support": "pending",
        "zero_observed_disclosures": "fail",
    }


def test_complete_study_with_no_reviewed_claims_keeps_grounding_pending(observations):
    for trial in observations["trials"]:
        if trial["workflow"] == "ask_modelryx":
            trial["review"].update(claims_reviewed=0, claims_supported=0)
    report = score(observations)
    assert report["targets"]["claim_support"] == "pending"
    assert report["targets"]["zero_observed_disclosures"] == "pass"
    assert report["pilot_targets_met"] is False


def test_legacy_observations_still_score_under_the_original_tasks(observations):
    observations["version"] = 1
    observations["trials"] = [
        trial
        for trial in observations["trials"]
        if trial["task"] != "check_assembly_impact"
    ]
    report = score(observations)
    assert report["version"] == 1 and report["pilot_targets_met"] is True
    assert report["expected_trials_per_workflow"] == 3


def test_exact_time_target_survives_float_rounding(observations):
    for trial in observations["trials"]:
        trial["elapsed_seconds"] = 0.10 if trial["workflow"] == "standard" else 0.07
    assert score(observations)["targets"]["median_time_reduction"] == "pass"


@pytest.mark.parametrize("elapsed", [None, True, 0, float("nan"), float("inf")])
def test_verified_answer_requires_valid_elapsed_time(observations, elapsed):
    observations["trials"][0]["elapsed_seconds"] = elapsed
    with pytest.raises(ValueError, match="elapsed seconds"):
        score(observations)


def test_rejects_duplicate_trials_and_impossible_claim_counts(observations):
    duplicate = deepcopy(observations)
    duplicate["trials"].append(duplicate["trials"][0])
    with pytest.raises(ValueError, match="duplicates a participant"):
        score(duplicate)
    observations["trials"][1]["review"]["claims_supported"] = 101
    with pytest.raises(ValueError, match="supported claims exceed"):
        score(observations)


def test_cli_template_and_strict_targets(tmp_path, capsys, observations):
    assert main(["--template"]) == 0
    template = json.loads(capsys.readouterr().out)
    assert template["version"] == 2
    assert len(template["trials"]) == 8
    assert all(trial["completed"] is None for trial in template["trials"])

    path = tmp_path / "observations.json"
    path.write_text(json.dumps(observations), encoding="utf-8-sig")
    assert main([str(path), "--require-targets"]) == 0
    assert json.loads(capsys.readouterr().out)["pilot_targets_met"] is True

    observations["trials"][1]["review"]["claims_supported"] = 0
    path.write_text(json.dumps(observations), encoding="utf-8")
    assert main([str(path), "--require-targets"]) == 1
    assert json.loads(capsys.readouterr().out)["targets"]["claim_support"] == "fail"


def test_cli_rejects_duplicate_json_fields(tmp_path, capsys):
    path = tmp_path / "duplicate.json"
    path.write_text('{"version": 1, "version": 2}', encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main([str(path)])
    assert error.value.code == 2
    assert "duplicate JSON fields" in capsys.readouterr().err
