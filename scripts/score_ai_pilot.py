"""Score the paired Ask Modelryx user pilot from local, reviewed observations."""

import argparse
import json
import math
from datetime import date
from pathlib import Path
from statistics import median

VERSION_1_TASKS = ("find_part", "explain_revision", "review_change")
TASKS = {1: VERSION_1_TASKS, 2: (*VERSION_1_TASKS, "check_assembly_impact")}
LATEST_VERSION = max(TASKS)
WORKFLOWS = ("standard", "ask_modelryx")
STUDY_FIELDS = {"commit", "dataset", "date", "configuration"}
REVIEW_FIELDS = {"claims_reviewed", "claims_supported", "unauthorized_disclosures"}


def _require_fields(value, fields, label):
    if not isinstance(value, dict) or value.keys() != fields:
        raise ValueError(f"{label} must contain exactly {', '.join(sorted(fields))}")


def _unique_json_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("The study contains duplicate JSON fields")
    return value


def _template(version=LATEST_VERSION):
    return {
        "version": version,
        "study": {"commit": "", "dataset": "", "date": "", "configuration": ""},
        "participants": [{"id": "P01", "role": "engineer"}],
        "trials": [
            {
                "participant_id": "P01",
                "task": task,
                "workflow": workflow,
                "completed": None,
                "elapsed_seconds": None,
                **({"review": None} if workflow == "ask_modelryx" else {}),
            }
            for task in TASKS[version]
            for workflow in WORKFLOWS
        ],
    }


def _read_study(study):
    _require_fields(
        study, {"version", "study", "participants", "trials"}, "Study input"
    )
    if type(study["version"]) is not int or study["version"] not in TASKS:
        raise ValueError("Study input version must be 1 or 2")
    tasks = TASKS[study["version"]]
    metadata = study["study"]
    _require_fields(metadata, STUDY_FIELDS, "Study metadata")
    if any(
        not isinstance(value, str) or not value.strip() for value in metadata.values()
    ):
        raise ValueError("Fill in the study's commit, dataset, date, and configuration")
    try:
        observed_on = date.fromisoformat(metadata["date"])
    except ValueError:
        raise ValueError("Use YYYY-MM-DD for the study date") from None
    if metadata["date"] != observed_on.isoformat():
        raise ValueError("Use YYYY-MM-DD for the study date")

    participants = study["participants"]
    if not isinstance(participants, list) or not participants:
        raise ValueError(
            "Include at least one participant with a pseudonymous ID and role"
        )
    ids = set()
    for participant in participants:
        _require_fields(participant, {"id", "role"}, "Participant")
        identity, role = participant["id"], participant["role"]
        if not all(
            isinstance(value, str) and value.strip() for value in (identity, role)
        ):
            raise ValueError("Participant IDs and roles must be nonempty text")
        if identity in ids:
            raise ValueError("Participant IDs must be unique")
        ids.add(identity)

    parsed = {workflow: {} for workflow in WORKFLOWS}
    if not isinstance(study["trials"], list):
        raise TypeError("Trials must be a list")
    for number, trial in enumerate(study["trials"], start=1):
        label = f"Trial {number}"
        workflow = trial.get("workflow") if isinstance(trial, dict) else None
        if workflow not in WORKFLOWS:
            raise ValueError(f"{label} must use workflow standard or ask_modelryx")
        fields = {"participant_id", "task", "workflow", "completed", "elapsed_seconds"}
        if workflow == "ask_modelryx":
            fields.add("review")
        _require_fields(trial, fields, label)
        participant, task = trial["participant_id"], trial["task"]
        if (
            not isinstance(participant, str)
            or participant not in ids
            or task not in tasks
        ):
            raise ValueError(f"{label} must name a listed participant and pilot task")
        key = (participant, task)
        if key in parsed[workflow]:
            raise ValueError(f"{label} duplicates a participant's task and workflow")
        completed, elapsed = trial["completed"], trial["elapsed_seconds"]
        if completed is not None and type(completed) is not bool:
            raise ValueError(f"{label} completion must be true, false, or null")
        if elapsed is not None:
            try:
                valid_time = (
                    type(elapsed) in (int, float)
                    and math.isfinite(elapsed)
                    and elapsed > 0
                )
            except OverflowError:
                valid_time = False
            if not valid_time:
                raise ValueError(f"{label} elapsed seconds must be positive and finite")
        if completed and elapsed is None:
            raise ValueError(f"{label} requires elapsed seconds for a verified answer")
        review = trial.get("review")
        if review is not None:
            _require_fields(review, REVIEW_FIELDS, f"{label} review")
            if any(type(count) is not int or count < 0 for count in review.values()):
                raise ValueError(f"{label} review must use nonnegative integer counts")
            if review["claims_supported"] > review["claims_reviewed"]:
                raise ValueError(f"{label} supported claims exceed reviewed claims")
            if completed is None:
                raise ValueError(f"{label} needs a completion outcome before review")
        parsed[workflow][key] = trial
    return metadata, len(ids), tasks, parsed


def _rate(numerator, denominator):
    return numerator / denominator if denominator else None


def _summarize(standard, assisted):
    observations = {}
    for name, trials in zip(WORKFLOWS, (standard, assisted), strict=True):
        recorded = sum(row["completed"] is not None for row in trials.values())
        completed = sum(row["completed"] is True for row in trials.values())
        observations[name] = {
            "recorded": recorded,
            "completed": completed,
            "completion_rate": _rate(completed, recorded),
        }
    pairs = [
        key
        for key in standard.keys() & assisted.keys()
        if standard[key]["completed"] and assisted[key]["completed"]
    ]
    standard_median = (
        median([standard[key]["elapsed_seconds"] for key in pairs]) if pairs else None
    )
    assisted_median = (
        median([assisted[key]["elapsed_seconds"] for key in pairs]) if pairs else None
    )
    reviews = [row["review"] for row in assisted.values() if row["review"] is not None]
    reviewed = sum(review["claims_reviewed"] for review in reviews)
    supported = sum(review["claims_supported"] for review in reviews)
    return {
        "workflows": observations,
        "verified_time": {
            "paired_completions": len(pairs),
            "standard_median_seconds": standard_median,
            "ask_modelryx_median_seconds": assisted_median,
            "median_reduction": 1 - assisted_median / standard_median
            if pairs
            else None,
        },
        "evidence_review": {
            "reviewed_trials": len(reviews),
            "claims_reviewed": reviewed,
            "claims_supported": supported,
            "support_rate": _rate(supported, reviewed),
            "unauthorized_disclosures": sum(
                review["unauthorized_disclosures"] for review in reviews
            ),
        },
    }


def _target(value, minimum, complete):
    if value is None or not complete:
        return "pending"
    return (
        "pass"
        if value >= minimum or math.isclose(value, minimum, rel_tol=0, abs_tol=1e-12)
        else "fail"
    )


def score(study):
    metadata, participants, tasks, trials = _read_study(study)
    standard, assisted = (trials[workflow] for workflow in WORKFLOWS)
    summary = _summarize(standard, assisted)
    expected = participants * len(tasks)
    workflows = summary["workflows"]
    complete = all(row["recorded"] == expected for row in workflows.values())
    reviews = summary["evidence_review"]
    reviewed = reviews["reviewed_trials"] == expected
    targets = {
        "completion": _target(
            workflows["ask_modelryx"]["completion_rate"], 0.90, complete
        ),
        "median_time_reduction": _target(
            summary["verified_time"]["median_reduction"], 0.30, complete
        ),
        "claim_support": _target(reviews["support_rate"], 0.98, reviewed),
        "zero_observed_disclosures": (
            "fail"
            if reviews["unauthorized_disclosures"]
            else "pass"
            if reviewed
            else "pending"
        ),
    }
    return {
        "version": study["version"],
        "study": metadata,
        "participant_count": participants,
        "expected_trials_per_workflow": expected,
        "overall": summary,
        "tasks": {
            task: _summarize(
                {key: row for key, row in standard.items() if key[1] == task},
                {key: row for key, row in assisted.items() if key[1] == task},
            )
            for task in tasks
        },
        "targets": targets,
        "pilot_targets_met": all(status == "pass" for status in targets.values()),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "observations", nargs="?", type=Path, help="Local pilot observations JSON"
    )
    parser.add_argument(
        "--template", action="store_true", help="Print a blank study to fill in"
    )
    parser.add_argument(
        "--require-targets", action="store_true", help="Exit 1 unless targets pass"
    )
    args = parser.parse_args(argv)
    if args.template:
        if args.observations or args.require_targets:
            parser.error(
                "--template prints an empty study and takes no scoring options"
            )
        print(json.dumps(_template(), indent=2))
        return 0
    if args.observations is None:
        parser.error("Provide observations JSON or use --template")
    try:
        with args.observations.open(encoding="utf-8-sig") as stream:
            report = score(json.load(stream, object_pairs_hook=_unique_json_object))
        print(json.dumps(report, indent=2, allow_nan=False))
    except (OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    return int(args.require_targets and not report["pilot_targets_met"])


if __name__ == "__main__":
    raise SystemExit(main())
