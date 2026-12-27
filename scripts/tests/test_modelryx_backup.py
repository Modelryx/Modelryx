"""Exercise the backup, restore and drill orchestration without Docker."""

import importlib.util
import json
import re
import shutil
import subprocess
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "modelryx_backup", Path(__file__).resolve().parents[1] / "modelryx_backup.py",
)
mb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mb)

ROWS = "parts\t2\nusers\t1\n"


def _objects_archive(path: Path) -> bytes:
    source = path / "source"
    (source / "parts").mkdir(parents=True, exist_ok=True)
    (source / "parts" / "model.glb").write_bytes(b"glTF")
    archive = path / "fixture-objects.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(source, arcname=".")
    return archive.read_bytes()


class FakeDocker:
    """Answer ``docker compose`` calls the way a small running stack would."""

    def __init__(self, tmp_path: Path, *, running="db\napi\ngeneral-worker\n", tables="0",
                 objects="", fail_on=None, project="modelryx-platform", rows=ROWS,
                 storage_backend=None):
        self.calls: list[list[str]] = []
        self.running = running
        self.tables = tables
        self.objects = objects
        self.fail_on = fail_on
        self.project = project
        self.rows = rows
        self.storage_backend = storage_backend
        self.archive = _objects_archive(tmp_path)

    def verbs(self) -> list[str]:
        return [" ".join(call[call.index("compose") + 1:]) for call in self.calls]

    def __call__(self, command, cwd=None, stdin=None, stdout=None, stderr=None,
                 capture_output=False, text=False, check=False, env=None):
        self.calls.append(command)
        self.env = env
        line = " ".join(command)
        if self.fail_on and self.fail_on in line:
            return subprocess.CompletedProcess(command, 1, "", "failed")
        out = ""
        if " config " in line:
            config = {"name": self.project}
            if self.storage_backend:
                config["services"] = {"api": {"environment": {
                    "MODELRYX_STORAGE_BACKEND": self.storage_backend,
                }}}
            out = json.dumps(config)
        elif " ps " in line:
            out = self.running
        elif "to_regclass" in line:
            out = "t\n"
        elif "alembic_version" in line:
            out = "0001\n"
        elif "information_schema.tables" in line:
            out = self.rows
        elif "pg_tables" in line:
            out = self.tables + "\n"
        elif "-mindepth 1" in line:
            out = self.objects
        elif "pg_dump" in line:
            stdout.write(b"PGDMP")
        elif "tar --exclude" in line:
            stdout.write(self.archive)
        elif "restore_check" in line:
            out = json.dumps({"passed": True, "checks": []})
        return subprocess.CompletedProcess(command, 0, out, "")


def test_backup_quiesces_writers_and_records_a_verifiable_manifest(tmp_path) -> None:
    docker = FakeDocker(tmp_path)
    target = mb.backup(mb.Compose(runner=docker), tmp_path / "backups")

    verbs = docker.verbs()
    stop = verbs.index("stop api general-worker")
    dump = next(i for i, verb in enumerate(verbs) if "pg_dump" in verb)
    archive = next(i for i, verb in enumerate(verbs) if "tar --exclude" in verb)
    start = verbs.index("start api general-worker")
    assert stop < dump < archive < start
    manifest = mb.read_manifest(target)
    assert manifest["schema_revision"] == "0001"
    assert manifest["quiesced_services"] == ["api", "general-worker"]
    assert manifest["database"]["table_rows"] == {"parts": 2, "users": 1}
    assert manifest["objects"]["files"] == 1 and manifest["objects"]["content_bytes"] == 4
    assert not list((tmp_path / "backups").glob(".*partial"))


def test_backup_restarts_writers_when_capture_fails(tmp_path) -> None:
    docker = FakeDocker(tmp_path, fail_on="pg_dump")
    with pytest.raises(mb.BackupError):
        mb.backup(mb.Compose(runner=docker), tmp_path / "backups")
    assert "start api general-worker" in docker.verbs()
    assert not list((tmp_path / "backups").glob("modelryx-backup-*"))


def test_backup_starts_and_stops_database_for_a_stopped_stack(tmp_path) -> None:
    docker = FakeDocker(tmp_path, running="")
    mb.backup(mb.Compose(runner=docker), tmp_path / "backups")
    verbs = docker.verbs()
    assert verbs.index("up -d --wait db") < verbs.index("stop db")
    assert not any(verb.startswith("stop api") for verb in verbs)


@pytest.fixture
def backup_dir(tmp_path) -> Path:
    return mb.backup(mb.Compose(runner=FakeDocker(tmp_path)), tmp_path / "backups")


def test_restore_loads_database_then_objects_into_an_empty_stack(tmp_path, backup_dir) -> None:
    docker = FakeDocker(tmp_path, running="db\n")
    mb.restore(mb.Compose("restored", runner=docker), backup_dir)

    verbs = docker.verbs()
    restore = next(i for i, verb in enumerate(verbs) if "pg_restore" in verb)
    extract = next(i for i, verb in enumerate(verbs) if "tar -xzf" in verb)
    assert restore < extract
    assert "--single-transaction" in verbs[restore]
    assert all("-p restored" in verb for verb in verbs)


@pytest.mark.parametrize(
    ("docker_options", "message"),
    [
        ({"running": "db\napi\n"}, "Stop api"),
        ({"running": "db\n", "tables": "12"}, "already has tables"),
        ({"running": "db\n", "objects": "stored:parts\n"}, "not empty"),
    ],
)
def test_restore_refuses_a_stack_that_is_not_empty(
    tmp_path, backup_dir, docker_options, message
) -> None:
    docker = FakeDocker(tmp_path, **docker_options)
    with pytest.raises(mb.BackupError, match=message):
        mb.restore(mb.Compose(runner=docker), backup_dir)
    assert not any("pg_restore" in verb for verb in docker.verbs())


def test_messages_of_a_first_image_build_are_not_stored_files(tmp_path, backup_dir) -> None:
    docker = FakeDocker(tmp_path, running="db\n", objects="#1 [internal] load build definition\n")
    mb.restore(mb.Compose(runner=docker), backup_dir)
    assert any("tar -xzf" in verb for verb in docker.verbs())


def test_restore_rejects_a_changed_archive_before_touching_the_stack(tmp_path, backup_dir) -> None:
    dump = backup_dir / mb.DATABASE_FILE
    dump.write_bytes(dump.read_bytes()[::-1])
    docker = FakeDocker(tmp_path, running="db\n")
    with pytest.raises(mb.BackupError, match="SHA-256"):
        mb.restore(mb.Compose(runner=docker), backup_dir)
    assert docker.calls == []


def test_restore_fails_when_restored_rows_differ(tmp_path, backup_dir) -> None:
    docker = FakeDocker(tmp_path, running="db\n", rows="parts\t1\nusers\t1\n")
    with pytest.raises(mb.BackupError, match="parts"):
        mb.restore(mb.Compose(runner=docker), backup_dir)
    assert not any("tar -xzf" in verb for verb in docker.verbs())


def test_drill_restores_into_a_portless_throwaway_project(tmp_path, backup_dir) -> None:
    docker = FakeDocker(tmp_path, running="db\n")
    report = mb.drill(mb.Compose(runner=docker), backup_dir, tmp_path, mb.DRILL_PROJECT, 5, False)

    assert report["passed"] is True
    drill_calls = [call for call in docker.calls if mb.DRILL_PROJECT in call]
    assert all(any("compose.restore-drill.yaml" in part for part in call) for call in drill_calls)
    verbs = docker.verbs()
    assert verbs[-1].endswith("down --volumes --remove-orphans")
    assert any("pg_restore" in verb for verb in verbs)
    assert list(backup_dir.glob("restore-drill-*.json"))


def test_drill_refuses_the_live_project(tmp_path, backup_dir) -> None:
    docker = FakeDocker(tmp_path, project=mb.DRILL_PROJECT)
    with pytest.raises(mb.BackupError, match="live project"):
        mb.drill(mb.Compose(runner=docker), backup_dir, tmp_path, mb.DRILL_PROJECT, 5, False)
    assert not any("down" in verb for verb in docker.verbs())


def test_backup_refuses_installations_that_store_files_in_s3(tmp_path) -> None:
    docker = FakeDocker(tmp_path, storage_backend="s3")
    with pytest.raises(mb.BackupError, match="MODELRYX_STORAGE_BACKEND=s3"):
        mb.backup(mb.Compose(runner=docker), tmp_path / "backups")
    assert all(call[2] == "config" for call in docker.calls)


def test_restore_refuses_installations_that_store_files_in_s3(tmp_path, backup_dir) -> None:
    docker = FakeDocker(tmp_path, running="db\n", storage_backend="s3")
    with pytest.raises(mb.BackupError, match="MODELRYX_STORAGE_BACKEND=s3"):
        mb.restore(mb.Compose(runner=docker), backup_dir)
    assert all(call[2] == "config" for call in docker.calls)


def test_explicit_local_backend_is_backed_up(tmp_path) -> None:
    docker = FakeDocker(tmp_path, storage_backend="local")
    target = mb.backup(mb.Compose(runner=docker), tmp_path / "backups")
    assert mb.read_manifest(target)["objects"]["files"] == 1


def _plan(tmp_path, **values):
    return mb.Plan(**{"directory": tmp_path / "backups", "drill_days": 0, **values})


def _reports(docker) -> list[dict]:
    return [json.loads(call[-1]) for call in docker.calls
            if "modelryx.services.backup_status" in call]


def _fake_backup(folder: Path, day: int, *, scheduled: bool = True) -> Path:
    path = folder / f"modelryx-backup-202601{day:02}T020000Z"
    path.mkdir(parents=True)
    (path / mb.MANIFEST).write_text(json.dumps({"scheduled": scheduled}), encoding="utf-8")
    return path


def test_a_run_copies_cleans_up_and_reports(tmp_path) -> None:
    plan = _plan(tmp_path, keep=2, copy_dir=tmp_path / "share", copy_keep=1, allow_plain_copy=True)
    plan.copy_dir.mkdir()
    by_hand = _fake_backup(plan.directory, 1, scheduled=False)
    old = [_fake_backup(plan.directory, day) for day in (2, 3)]
    project = plan.copy_dir / "modelryx-platform"
    project.mkdir()
    (project / "modelryx-backup-20260102T020000Z.tar").write_bytes(b"old")
    (project / "notes.txt").write_text("mine")
    docker = FakeDocker(tmp_path)

    assert mb.run_plan(mb.Compose(runner=docker), plan) == []

    assert by_hand.is_dir(), "a backup taken by hand is kept"
    assert [folder.is_dir() for folder in old] == [False, True]
    copy = [file.name for file in project.iterdir()]
    assert "notes.txt" in copy and len(copy) == 2
    [report] = _reports(docker)
    assert report["outcome"] == "completed"
    assert report["copied"] == "plain"
    assert report["size_bytes"] > 0


def test_a_copy_can_be_restored(tmp_path) -> None:
    folder = mb.backup(mb.Compose(runner=FakeDocker(tmp_path)), tmp_path / "backups")
    (tmp_path / "share").mkdir()
    copy = mb.copy_backup(folder, "p", _plan(tmp_path, copy_dir=tmp_path / "share"))
    with mb.opened_backup(copy, None) as opened:
        assert mb.read_manifest(opened) == mb.read_manifest(folder)
    assert not opened.exists()


def test_a_missing_copy_folder_fails_the_run_but_keeps_the_backup(tmp_path, monkeypatch) -> None:
    alerts = []
    monkeypatch.setattr(mb, "send_alert", lambda webhook, text: alerts.append(text))
    plan = _plan(tmp_path, copy_dir=tmp_path / "unplugged", allow_plain_copy=True,
                 webhook="https://chat.example/secret")
    docker = FakeDocker(tmp_path)

    [problem] = mb.run_plan(mb.Compose(runner=docker), plan)

    assert "not connected" in problem
    assert not plan.copy_dir.exists()
    assert len(mb.scheduled_backups(plan.directory)) == 1
    assert _reports(docker)[0]["outcome"] == "failed"
    assert "not connected" in alerts[0]


def test_a_failed_backup_removes_nothing(tmp_path) -> None:
    plan = _plan(tmp_path, keep=1)
    old = [_fake_backup(plan.directory, day) for day in (2, 3)]
    docker = FakeDocker(tmp_path, fail_on="pg_dump")
    assert mb.run_plan(mb.Compose(runner=docker), plan)
    assert all(folder.is_dir() for folder in old)
    assert _reports(docker)[0]["outcome"] == "failed"


def test_an_api_that_stays_down_is_a_problem(tmp_path) -> None:
    docker = FakeDocker(tmp_path, fail_on="start api")
    [problem] = mb.run_plan(mb.Compose(runner=docker), _plan(tmp_path))
    assert "did not start again" in problem


def test_a_restore_is_tested_when_the_last_test_is_old(tmp_path, monkeypatch) -> None:
    drills = []

    def drill(live, folder, *_):
        drills.append(folder)
        return {"passed": True, "drill_finished_at": datetime.now(UTC).isoformat()}

    monkeypatch.setattr(mb, "drill", drill)
    monkeypatch.setattr(mb, "backup", lambda compose, folder, scheduled: taken)
    plan = _plan(tmp_path, drill_days=30)
    taken = _fake_backup(plan.directory, 2)
    for name in mb.BACKUP_FILES:
        (taken / name).touch()
    compose = mb.Compose(runner=FakeDocker(tmp_path))
    mb.run_plan(compose, plan)
    mb.run_plan(compose, plan)
    assert drills == [taken]
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    (plan.directory / "schedule-state.json").write_text(json.dumps({"last_drill_at": old}))
    mb.run_plan(compose, plan)
    assert len(drills) == 2


def test_only_one_backup_runs_at_a_time(tmp_path) -> None:
    refused = pytest.raises(mb.BackupError, match="Another backup")
    with mb.exclusive(tmp_path), refused, mb.exclusive(tmp_path):
        pass
    with mb.exclusive(tmp_path):
        pass


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"COPY_DIR": "x"}, "AGE_RECIPIENT"),
        ({"AGE_RECIPIENT": "AGE-SECRET-KEY-1ABC"}, "public key"),
        ({"KEEP": "0"}, "KEEP"),
        ({"ALERT_WEBHOOK": "file:///etc/passwd"}, "http"),
    ],
)
def test_unsafe_settings_are_refused(values, message) -> None:
    with pytest.raises(mb.BackupError, match=message) as error:
        mb.load_plan({f"MODELRYX_BACKUP_{name}": value for name, value in values.items()})
    assert "SECRET-KEY" not in str(error.value)


def test_settings_come_from_the_env_file(tmp_path) -> None:
    file = tmp_path / ".env"
    file.write_text('# MODELRYX_BACKUP_KEEP=1\r\nMODELRYX_BACKUP_KEEP=5\r\n'
                    'MODELRYX_BACKUP_COPY_DIR="\\\\nas\\share"\r\n'
                    "MODELRYX_BACKUP_AGE_RECIPIENT=age1one, age1two\r\n", encoding="utf-8")
    plan = mb.load_plan(mb.read_env_file(file))
    assert (plan.keep, plan.copy_dir) == (5, Path("\\\\nas\\share"))
    assert plan.recipients == ("age1one", "age1two")


def test_schedule_plans_and_removes_the_run_command(tmp_path, capsys) -> None:
    docker = FakeDocker(tmp_path)
    compose = mb.Compose("modelryx-platform", runner=docker)
    mb.schedule(compose, _plan(tmp_path), "02:30", remove=False)
    if mb.os.name == "nt":
        assert "Register-ScheduledTask" in docker.calls[-1][-1]
        assert docker.env["MXR_TIME"] == "02:30"
        assert docker.env["MXR_ARGUMENTS"].endswith("--project-name modelryx-platform run")
    else:
        assert re.match(r"30 02 \* \* \* .* run$", capsys.readouterr().out.strip())
    mb.schedule(compose, _plan(tmp_path), "02:30", remove=True)
    assert _reports(docker) == [{"outcome": "stopped"}]
    with pytest.raises(mb.BackupError, match="--time"):
        mb.schedule(compose, _plan(tmp_path), "2 o'clock", remove=False)


@pytest.mark.skipif(not shutil.which("age"), reason="age is not installed")
def test_an_encrypted_copy_opens_only_with_its_key(tmp_path) -> None:
    def key(name):
        path = tmp_path / name
        subprocess.run(["age-keygen", "-o", str(path)], check=True, capture_output=True)
        return path, re.search(r"age1\w+", path.read_text())[0]

    identity, recipient = key("key.txt")
    other, _ = key("other.txt")
    folder = mb.backup(mb.Compose(runner=FakeDocker(tmp_path)), tmp_path / "backups")
    (tmp_path / "share").mkdir()
    plan = _plan(tmp_path, copy_dir=tmp_path / "share", recipients=(recipient,))
    copy = mb.copy_backup(folder, "p", plan)
    assert copy.name.endswith(".tar.age")
    assert b"modelryx-backup" not in copy.read_bytes()
    with mb.opened_backup(copy, identity) as opened:
        assert mb.read_manifest(opened) == mb.read_manifest(folder)

    def refused(file, with_key, message):
        with pytest.raises(mb.BackupError, match=message), mb.opened_backup(file, with_key):
            pass

    refused(copy, None, "--identity")
    refused(copy, other, "could not be read")
    damaged = tmp_path / "damaged.tar.age"
    damaged.write_bytes(copy.read_bytes()[:-20])
    refused(damaged, identity, "could not be read")
    with pytest.raises(mb.BackupError, match="could not be written"):
        mb.copy_backup(folder, "p", _plan(tmp_path, copy_dir=tmp_path / "share",
                                          recipients=("age1wrong",)))
    assert [file.name for file in copy.parent.iterdir()] == [copy.name]


def test_a_mistake_in_the_settings_is_logged_and_reported(tmp_path, monkeypatch) -> None:
    alerts = []
    monkeypatch.setattr(mb, "send_alert", lambda webhook, text: alerts.append(text))
    docker = FakeDocker(tmp_path)
    values = {
        "MODELRYX_BACKUP_DIR": str(tmp_path / "backups"),
        "MODELRYX_BACKUP_KEEP": "seven",
        "MODELRYX_BACKUP_ALERT_WEBHOOK": "https://chat.example/secret",
    }
    assert mb.run_logged(mb.Compose(runner=docker), values) == 1
    assert "MODELRYX_BACKUP_KEEP" in (tmp_path / "backups/backup.log").read_text("utf-8")
    [report] = _reports(docker)
    assert report["outcome"] == "failed"
    assert "MODELRYX_BACKUP_KEEP" in report["detail"]
    assert "MODELRYX_BACKUP_KEEP" in alerts[0]
