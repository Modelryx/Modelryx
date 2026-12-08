"""Exercise the backup, restore and drill orchestration without Docker."""

import importlib.util
import json
import subprocess
import tarfile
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
                 capture_output=False, text=False, check=False):
        self.calls.append(command)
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
        ({"running": "db\n", "objects": "/var/lib/modelryx/objects/parts\n"}, "not empty"),
    ],
)
def test_restore_refuses_a_stack_that_is_not_empty(
    tmp_path, backup_dir, docker_options, message
) -> None:
    docker = FakeDocker(tmp_path, **docker_options)
    with pytest.raises(mb.BackupError, match=message):
        mb.restore(mb.Compose(runner=docker), backup_dir)
    assert not any("pg_restore" in verb for verb in docker.verbs())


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
