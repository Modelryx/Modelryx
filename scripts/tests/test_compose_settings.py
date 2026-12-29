"""Every setting must reach the server, with the default that the server has."""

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
    "MODELRYX_PROCESS_ROLE",  # Each program sets it for itself.
}


def test_every_setting_reaches_the_server() -> None:
    # Both the API and the general worker get this block.
    shared = COMPOSE.split("environment: &app-environment", 1)[1].split("depends_on:", 1)[0]
    passed = set(re.findall(r"\$\{(MODELRYX_\w+)", shared)) | FIXED
    lost = {f"MODELRYX_{name.upper()}" for name in FIELDS} - passed
    assert not lost, "Add these to the environment of the API in compose.yaml"


def test_every_setting_is_used() -> None:
    server = ROOT / "server/src/server/modelryx"
    code = "\n".join(
        path.read_text(encoding="utf-8")
        for path in server.rglob("*.py")
        if path.name != "config.py"
    )
    # Validators and helper functions of the settings use some of them.
    config = (server / "core/config.py").read_text(encoding="utf-8")
    code += config.split("class Settings(", 1)[0] + config.split("@field_validator", 1)[1]
    unused = {name for name in FIELDS if not re.search(rf"\b{name}\b", code)}
    assert not unused, "Nothing reads these settings"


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
