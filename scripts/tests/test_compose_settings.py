"""Every documented setting must reach the server, with the default that the server has."""

import json
import re
from pathlib import Path

from test_production_settings import Settings

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = (ROOT / "compose.yaml").read_text(encoding="utf-8")
FIELDS = Settings.model_fields
# Settings that Compose decides itself, because they describe its own network and volumes.
FIXED = {
    "MODELRYX_DATABASE_URL",
    "MODELRYX_SERVER_URL",
    "MODELRYX_STEP_WORKER_URL",
    "MODELRYX_STORAGE_ROOT",
    "MODELRYX_PROCESSING_WORKER_ROLE",
}


def test_documented_settings_reach_the_server() -> None:
    documents = [ROOT / ".env.example", ROOT / "README.md", ROOT / "DEVELOPMENT.md"]
    documents += (ROOT / "docs").rglob("*.md")
    passed = set(re.findall(r"\$\{(MODELRYX_\w+)", COMPOSE)) | FIXED
    lost = {
        f"{name} ({document.relative_to(ROOT).as_posix()})"
        for document in documents
        for name in re.findall(r"MODELRYX_\w+", document.read_text(encoding="utf-8"))
        if name.removeprefix("MODELRYX_").lower() in FIELDS and name not in passed
    }
    assert not lost, "Add these to the environment of the API in compose.yaml"


def test_compose_has_the_defaults_of_the_server() -> None:
    different = {}
    pattern = r"^      MODELRYX_(\w+): \"?\$\{MODELRYX_\1:-(.*)\}\"?\r?$"
    for name, default in re.findall(pattern, COMPOSE, re.MULTILINE):
        field = FIELDS.get(name.lower())
        if field is None or default in {"", "auto"}:  # Empty and "auto" leave it to the server.
            continue
        expected = field.get_default(call_default_factory=True)
        try:
            actual = json.loads(default)
        except ValueError:
            actual = default
        if actual != expected and default != str(expected):
            different[name] = (actual, expected)
    assert not different


def test_services_limit_their_logs() -> None:
    for file in ("compose.yaml", "compose.https.yaml"):
        text = (ROOT / file).read_text(encoding="utf-8")
        limited = re.findall(r"^    logging:", text, re.MULTILINE)
        assert text.count("restart: unless-stopped") == len(limited), file
