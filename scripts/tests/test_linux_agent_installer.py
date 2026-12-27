"""Run the Linux installer of the Local CAD Agent with a stand-in for the agent."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux installer")


@pytest.fixture
def installer(tmp_path):
    source = tmp_path / "source"
    prebuilt = source / "artifacts/linux-x64"
    prebuilt.mkdir(parents=True)
    for name in ("install-linux.sh", "modelryx-local-cad-agent.desktop.in"):
        content = (ROOT / "local_cad_agent" / name).read_bytes()
        (source / name).write_bytes(content.replace(b"\r\n", b"\n"))
    # A real program, because Linux protects the file of a running one.
    shutil.copy(shutil.which("sleep"), prebuilt / "Modelryx.LocalCad.Agent")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "xdg-mime").write_text("#!/bin/sh\n")
    (tools / "xdg-mime").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    environment = {"HOME": str(home), "PATH": f"{tools}:{os.environ['PATH']}"}

    def run(*arguments):
        return subprocess.run(
            ["sh", str(source / "install-linux.sh"), *arguments],
            env=environment, capture_output=True, text=True, check=False,
        )

    run.settings = home / ".config/Modelryx/LocalCadAgent/settings.json"
    run.agent = home / ".local/share/modelryx/local-cad-agent/app/Modelryx.LocalCad.Agent"
    return run


def test_changes_the_allowed_addresses_and_keeps_the_rest(installer) -> None:
    assert installer().returncode == 0
    installer.settings.write_text(json.dumps({
        "ExternalPreprocessors": [{"Id": "freecad", "Extensions": [".fcstd"]}],
        "AllowedOrigins": ["http://old:5173"],
    }, indent=2))
    assert installer().returncode == 0
    assert json.loads(installer.settings.read_text())["AllowedOrigins"] == ["http://old:5173"]

    result = installer("--allowed-origins", "https://pdm.example.com/,http://192.168.1.20:5173")
    assert result.returncode == 0, result.stderr
    assert json.loads(installer.settings.read_text()) == {
        "ExternalPreprocessors": [{"Id": "freecad", "Extensions": [".fcstd"]}],
        "AllowedOrigins": ["https://pdm.example.com", "http://192.168.1.20:5173"],
    }


@pytest.mark.parametrize("settings", ["{}", '{ "ExternalPreprocessors": [] }',
                                      '{"AllowedOrigins": null}'])
def test_adds_the_addresses_when_there_are_none(installer, settings) -> None:
    installer.settings.parent.mkdir(parents=True)
    installer.settings.write_text(settings)
    result = installer("--allowed-origins", "https://pdm.example.com")
    assert result.returncode == 0, result.stderr
    saved = json.loads(installer.settings.read_text())
    assert saved["AllowedOrigins"] == ["https://pdm.example.com"]


@pytest.mark.parametrize("origin", ['https://a"b', "pdm.example.com", "https://a|b"])
def test_refuses_what_is_not_an_address(installer, origin) -> None:
    result = installer("--allowed-origins", origin)
    assert result.returncode == 2
    assert not installer.settings.exists()


@pytest.mark.skipif(not shutil.which("pkill"), reason="pkill is not installed")
def test_replaces_a_running_agent(installer) -> None:
    assert installer().returncode == 0
    with subprocess.Popen([str(installer.agent), "60"]) as agent:
        time.sleep(0.2)
        result = installer("--allowed-origins", "https://pdm.example.com")
        assert result.returncode == 0, result.stderr
        assert agent.wait(5) != 0
    assert "was stopped" in result.stdout
    assert installer.agent.is_file()
