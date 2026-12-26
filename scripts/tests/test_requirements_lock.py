"""The lock files of the server fit the ranges in its pyproject.toml."""
import re
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

SERVER = Path(__file__).resolve().parents[2] / "server"
PROJECT = tomllib.loads((SERVER / "pyproject.toml").read_text(encoding="utf-8"))["project"]
LOCAL = {"modelryx-worker-sdk"}


def locked(filename: str) -> dict[str, str]:
    text = (SERVER / filename).read_text(encoding="utf-8")
    entries = re.findall(r"^([A-Za-z0-9._-]+)(?:\[[^]]*\])?==([^\s;\\]+)", text, re.MULTILINE)
    return {canonicalize_name(name): version for name, version in entries}


@pytest.mark.parametrize(
    ("filename", "extras"),
    [("requirements.txt", ["s3"]), ("requirements-dev.txt", ["s3", "dev"])],
)
def test_every_dependency_is_locked_within_its_range(filename, extras):
    versions = locked(filename)
    wanted = list(PROJECT["dependencies"])
    for extra in extras:
        wanted += PROJECT["optional-dependencies"][extra]
    for requirement in map(Requirement, wanted):
        name = canonicalize_name(requirement.name)
        if name in LOCAL:
            continue
        assert name in versions, f"{name} is not in {filename}"
        assert requirement.specifier.contains(versions[name], prereleases=True), (
            f"{name} {versions[name]} in {filename} does not fit {requirement}"
        )


def test_tests_run_with_the_versions_of_the_image():
    runtime, development = locked("requirements.txt"), locked("requirements-dev.txt")
    assert runtime.items() <= development.items()
