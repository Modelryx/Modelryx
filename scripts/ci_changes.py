"""Classify changes for Platform CI and STEP CI."""

import json
import os
import subprocess
from pathlib import PurePosixPath


# These Markdown files are copied into images or used as package metadata.
BUILD_READMES = {"server/README.md", "worker-sdk/README.md"}
DOC_ASSETS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".pdf", ".rst"}
STEP_CI_FILES = {".github/workflows/step.yml", "scripts/ci_changes.py", "worker-sdk/README.md"}


def requires_ci(paths):
    if not paths:
        return True
    for path in paths:
        if path.startswith("workers/freecad/"):
            continue
        suffix = PurePosixPath(path).suffix.lower()
        if path in BUILD_READMES:
            return True
        if suffix == ".md":
            continue
        if path.startswith("docs/") and suffix in DOC_ASSETS:
            continue
        return True
    return False


def requires_step_ci(paths):
    return any(
        path in STEP_CI_FILES
        or (
            path.startswith(("workers/step/", "worker-sdk/"))
            and PurePosixPath(path).suffix.lower() != ".md"
        )
        for path in paths
    )


def git(*arguments):
    return subprocess.run(
        ["git", *arguments], check=True, capture_output=True,
    ).stdout


def changed_paths(event_name, event):
    if event_name == "pull_request":
        base = event["pull_request"]["base"]["sha"]
        head = event["pull_request"]["head"]["sha"]
        # Compare the complete PR, excluding unrelated changes on the base branch.
        base = git("merge-base", base, head).decode().strip()
    elif event_name == "push":
        base, head = event["before"], event["after"]
        if not base.strip("0") or not head.strip("0"):
            raise ValueError("New/deleted branch: no complete comparison range")
    else:
        raise ValueError("Unknown event: run full CI")
    # Disabling rename detection includes both old and new names, so moving a
    # build input to a documentation path cannot accidentally skip validation.
    raw = git("diff", "--no-renames", "--name-only", "-z", base, head, "--")
    return [name.decode("utf-8", errors="surrogateescape") for name in raw.split(b"\0") if name]


def main():
    run_ci = True
    run_step_ci = True
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as stream:
            paths = changed_paths(os.environ["GITHUB_EVENT_NAME"], json.load(stream))
        run_ci = requires_ci(paths)
        run_step_ci = requires_step_ci(paths)
        print(f"Changed paths: {len(paths)}; platform CI: {run_ci}; STEP CI: {run_step_ci}")
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError):
        # Missing history, force pushes or malformed events must never waive CI.
        print("Could not establish changed paths; running Platform CI and STEP CI.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
        stream.write(f"run_ci={str(run_ci).lower()}\n")
        stream.write(f"run_step_ci={str(run_step_ci).lower()}\n")


if __name__ == "__main__":
    main()
