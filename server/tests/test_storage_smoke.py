from pathlib import Path

from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.services import storage_smoke
from modelryx.services.storage import LocalStorageProvider


def test_storage_checks_pass_and_leave_nothing_behind(tmp_path: Path) -> None:
    storage = LocalStorageProvider(tmp_path)
    report = storage_smoke.run(storage=storage, backend="local", multipart_mb=1)

    assert report.passed, report.as_dict()
    names = [check.name for check in report.checks]
    assert "storage.byte_ranges" in names and "storage.multipart_upload" in names
    assert names[-1] == "storage.prefix_delete"
    assert list(storage.iter_objects()) == []


def test_a_broken_store_is_reported_and_still_cleaned_up(tmp_path: Path) -> None:
    class CorruptRanges(LocalStorageProvider):
        def open_range(self, storage_key, start, end):
            stream = super().open_range(storage_key, start, end)
            stream.read(1)  # off by one, as a misconfigured proxy might be
            return stream

    storage = CorruptRanges(tmp_path)
    report = storage_smoke.run(storage=storage, backend="local")

    failed = [check.name for check in report.checks if not check.passed]
    assert failed == ["storage.byte_ranges"]
    assert not report.passed
    assert list(storage.iter_objects()) == []


def test_api_round_trip_uploads_downloads_and_purges() -> None:
    with TestClient(app) as client:
        report = storage_smoke.run(client=client, db_factory=SessionLocal)

    assert report.passed, report.as_dict()
    assert [check.name for check in report.checks if check.name.startswith("api.")] == [
        "api.ready_and_sign_in",
        "api.upload_attachment",
        "api.download_whole_and_range",
        "api.purge_and_remove_object",
    ]


def test_cli_prints_a_json_report(capsys) -> None:
    import json

    assert storage_smoke.main([]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["passed"] is True
    assert printed["run_prefix"].startswith("smoke-tests/")
