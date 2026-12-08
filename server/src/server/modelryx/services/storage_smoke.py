"""Smoke-test the configured object store, and optionally the API on top of it.

Run it where the API runs, with the same settings (for Compose, inside the API container)::

    python -m modelryx.services.storage_smoke
    python -m modelryx.services.storage_smoke --api-url http://localhost:8000
    python -m modelryx.services.storage_smoke --multipart-mb 70

It works with any ``MODELRYX_STORAGE_BACKEND``; it exists to prove a real S3-compatible bucket
before production use. The storage checks write only under a unique ``smoke-tests/<run>/`` key
prefix and delete it afterwards. They cover streamed and byte-range reads, server-side copies,
listing, local copies for tools, missing objects, prefix deletes and, with ``--multipart-mb``,
an upload large enough to use multipart transfers.

``--api-url`` adds a round trip through the running API: it creates a ``SMOKE-...`` Item, uploads
an attachment, checks that the bytes landed in the object store, downloads it whole and as a byte
range, then permanently purges the Item and checks that the object is gone. Point it at a test or
staging installation: the Item is removed, but the audit log keeps its records. Like
``restore_check``, it signs in as an active administrator with a short-lived token, so it needs no
password.

It prints a JSON report and exits non-zero when any check fails.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from modelryx.core.config import get_settings
from modelryx.services.storage import StorageProvider, get_storage

API = "/api/v1"
PREFIX = "smoke-tests"


@dataclass
class Check:
    name: str
    passed: bool = True
    detail: str = ""
    seconds: float = 0.0


@dataclass
class SmokeReport:
    backend: str
    run_prefix: str
    checks: list[Check] = field(default_factory=list)
    cleanup_failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks) and not self.cleanup_failures

    def run(self, name: str, function: Callable[[], str | None]) -> bool:
        started = time.monotonic()
        check = Check(name)
        try:
            check.detail = function() or ""
        except Exception as exc:  # noqa: BLE001 - every failure belongs in the report
            check.passed = False
            check.detail = f"{type(exc).__name__}: {exc}"[:2000]
        check.seconds = round(time.monotonic() - started, 3)
        self.checks.append(check)
        return check.passed

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "backend": self.backend,
            "run_prefix": self.run_prefix,
            "checks": [asdict(check) for check in self.checks],
            "cleanup_failures": self.cleanup_failures,
        }


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def run_storage_checks(
    storage: StorageProvider, report: SmokeReport, *, multipart_mb: int = 0
) -> None:
    """Exercise every StorageProvider operation under the report's run prefix."""
    prefix = report.run_prefix
    small = os.urandom(256 * 1024) + b"modelryx-smoke"
    key = f"{prefix}/objects/sample.bin"
    copy_key = f"{prefix}/copies/sample-copy.bin"
    streamed_key = f"{prefix}/objects/streamed.bin"

    def put_and_read() -> str:
        storage.put_bytes(key, small)
        _expect(storage.exists(key), "object does not exist after upload")
        _expect(storage.size(key) == len(small), f"size is {storage.size(key)}")
        _expect(storage.read_bytes(key) == small, "downloaded bytes differ")
        _expect(storage.sha256(key) == _sha256(small), "SHA-256 differs")
        return f"{len(small)} bytes"

    def streamed_write() -> str:
        with storage.open_write(streamed_key) as stream:
            for _ in range(4):
                stream.write(small[:65536])
        _expect(storage.read_bytes(streamed_key) == small[:65536] * 4, "streamed bytes differ")
        return "4 chunks"

    def byte_ranges() -> str:
        for start, end in [(0, 0), (1000, 70_000), (len(small) - 14, len(small) - 1)]:
            with storage.open_range(key, start, end) as stream:
                part = stream.read(end - start + 1)
            _expect(part == small[start : end + 1], f"range {start}-{end} differs")
        return "3 ranges"

    def server_side_copy() -> str:
        storage.copy(key, copy_key)
        _expect(storage.read_bytes(copy_key) == small, "copied bytes differ")
        return ""

    def listing() -> str:
        listed = {item.key: item.byte_size for item in storage.iter_objects(prefix + "/")}
        expected = {key: len(small), copy_key: len(small), streamed_key: 65536 * 4}
        _expect(
            {k: v for k, v in listed.items() if k in expected} == expected,
            f"listing returned {sorted(listed)}",
        )
        return f"{len(listed)} objects"

    def local_copy_for_tools() -> str:
        with storage.local_file(key) as path:
            _expect(Path(path).read_bytes() == small, "local file differs")
        return ""

    def missing_object() -> str:
        missing = f"{prefix}/objects/does-not-exist.bin"
        _expect(not storage.exists(missing), "missing object reported as existing")
        try:
            storage.read_bytes(missing)
        except FileNotFoundError:
            return ""
        raise AssertionError("reading a missing object did not raise FileNotFoundError")

    def multipart() -> str:
        size = multipart_mb * 1024 * 1024
        large_key = f"{prefix}/objects/multipart.bin"
        digest = hashlib.sha256()
        with tempfile.TemporaryDirectory(prefix="modelryx-smoke-") as directory:
            source = Path(directory) / "large.bin"
            with source.open("wb") as handle:
                remaining = size
                while remaining:
                    chunk = os.urandom(min(remaining, 8 * 1024 * 1024))
                    digest.update(chunk)
                    handle.write(chunk)
                    remaining -= len(chunk)
            tail = source.read_bytes()[-4096:]
            started = time.monotonic()
            storage.put_file(large_key, source)
            upload_seconds = time.monotonic() - started
        _expect(storage.size(large_key) == size, f"size is {storage.size(large_key)}")
        _expect(storage.sha256(large_key) == digest.hexdigest(), "SHA-256 differs")
        with storage.open_range(large_key, size - 4096, size - 1) as stream:
            _expect(stream.read(4096) == tail, "final range differs")
        return f"{multipart_mb} MiB uploaded in {upload_seconds:.1f} s"

    def prefix_delete() -> str:
        removed = storage.delete_prefix(prefix)
        left = list(storage.iter_objects(prefix + "/"))
        _expect(not left, f"{len(left)} objects remain after delete_prefix")
        _expect(not storage.exists(key), "deleted object still exists")
        return f"{removed} objects removed"

    if not report.run("storage.put_and_read", put_and_read):
        return
    report.run("storage.streamed_write", streamed_write)
    report.run("storage.byte_ranges", byte_ranges)
    report.run("storage.server_side_copy", server_side_copy)
    report.run("storage.listing", listing)
    report.run("storage.local_copy_for_tools", local_copy_for_tools)
    report.run("storage.missing_object", missing_object)
    if multipart_mb:
        report.run("storage.multipart_upload", multipart)
    report.run("storage.prefix_delete", prefix_delete)


def _content_key(db, version_id: uuid.UUID) -> str:
    from sqlalchemy import select

    from modelryx.models import ArtifactFile, ContentBlob

    artifact = db.scalar(select(ArtifactFile).where(ArtifactFile.artifact_id == version_id))
    _expect(artifact is not None, "attachment file record is missing")
    if artifact.content_blob_id is None:
        return artifact.storage_key
    return db.get(ContentBlob, artifact.content_blob_id).storage_key


def _remove_unreferenced_blob(db, storage: StorageProvider, storage_key: str) -> bool:
    """Delete a content blob nothing references any more, as the reconciler would."""
    from sqlalchemy import func, select, text

    from modelryx.models import AdditionalFileStage, ArtifactFile, ContentBlob

    blob = db.scalar(select(ContentBlob).where(ContentBlob.storage_key == storage_key))
    if blob is None:
        return False
    # Serialize with uploads promoting identical bytes, like the API does.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
        {"identity": f"{blob.sha256}:{blob.byte_size}"},
    )
    references = db.scalar(
        select(func.count()).select_from(ArtifactFile).where(
            ArtifactFile.content_blob_id == blob.id
        )
    ) + db.scalar(
        select(func.count()).select_from(AdditionalFileStage).where(
            AdditionalFileStage.content_blob_id == blob.id,
            AdditionalFileStage.status != "CANCELLED",
        )
    )
    _expect(references == 0, f"content blob is still referenced {references} times")
    storage.delete(blob.storage_key)
    db.delete(blob)
    db.commit()
    return True


def run_api_checks(
    storage: StorageProvider, report: SmokeReport, client, db_factory
) -> None:
    """Upload, download and purge one attachment through the API."""
    from modelryx.services.restore_check import api_headers

    content = b"Modelryx storage smoke test\n" + os.urandom(128 * 1024)
    state: dict[str, Any] = {}

    def ready() -> str:
        response = client.get("/health/ready")
        _expect(response.status_code == 200, f"/health/ready returned {response.status_code}")
        with db_factory() as db:
            state["headers"] = api_headers(db, client)
        return ""

    def upload() -> str:
        headers = state["headers"]
        number = f"SMOKE-{report.run_prefix.rsplit('/', 1)[-1]}"
        item = client.post(
            f"{API}/items",
            headers=headers,
            json={"item_number": number, "name": "Storage smoke test (safe to delete)"},
        )
        _expect(item.status_code == 201, f"create Item returned {item.status_code}: {item.text}")
        state["item"] = item.json()
        created = client.post(
            f"{API}/items/{state['item']['id']}/attachments",
            headers=headers,
            json={
                "client_version_id": str(uuid.uuid4()),
                "name": "Storage smoke test",
                "attachment_type": "OTHER",
                "filename": "storage-smoke.bin",
                "mime_type": "application/octet-stream",
                "byte_size": len(content),
                "sha256": _sha256(content),
            },
        )
        _expect(
            created.status_code == 201,
            f"create attachment returned {created.status_code}: {created.text}",
        )
        version = created.json()["versions"][0]
        state["version_id"] = uuid.UUID(version["id"])
        uploaded = client.put(
            version["upload_url"],
            headers={**headers, "Content-Type": "application/octet-stream"},
            content=content,
        )
        _expect(uploaded.status_code == 200, f"upload returned {uploaded.status_code}")
        with db_factory() as db:
            state["content_key"] = _content_key(db, state["version_id"])
        _expect(storage.size(state["content_key"]) == len(content), "stored size differs")
        _expect(storage.sha256(state["content_key"]) == _sha256(content), "stored hash differs")
        return f"stored at {state['content_key']}"

    def download() -> str:
        url = f"{API}/attachment-versions/{state['version_id']}/download"
        whole = client.get(url, headers=state["headers"])
        _expect(whole.status_code == 200, f"download returned {whole.status_code}")
        _expect(whole.content == content, "downloaded bytes differ")
        part = client.get(url, headers={**state["headers"], "Range": "bytes=100-4195"})
        _expect(part.status_code == 206, f"range download returned {part.status_code}")
        _expect(part.content == content[100:4196], "range bytes differ")
        _expect(
            part.headers.get("content-range") == f"bytes 100-4195/{len(content)}",
            f"content-range was {part.headers.get('content-range')}",
        )
        return ""

    def purge() -> str:
        item = state["item"]
        response = client.post(
            f"{API}/admin/items/{item['id']}/purge",
            headers=state["headers"],
            json={"item_number": item["item_number"]},
        )
        _expect(response.status_code == 200, f"purge returned {response.status_code}")
        state.pop("item")
        failures = response.json().get("file_cleanup_failures") or []
        _expect(not failures, f"purge could not remove {failures}")
        gone = client.get(
            f"{API}/attachment-versions/{state['version_id']}/download",
            headers=state["headers"],
        )
        _expect(gone.status_code == 404, f"download after purge returned {gone.status_code}")
        # Attachment bytes live in a shared, content-addressed blob. Purge leaves blobs for
        # the reconciler; this run's blob has random content, so remove it the same way now.
        with db_factory() as db:
            removed = _remove_unreferenced_blob(db, storage, state["content_key"])
        _expect(not storage.exists(state["content_key"]), "purged object still exists")
        return "removed the unreferenced content blob" if removed else ""

    try:
        if not report.run("api.ready_and_sign_in", ready):
            return
        if report.run("api.upload_attachment", upload):
            report.run("api.download_whole_and_range", download)
        if "item" in state:
            report.run("api.purge_and_remove_object", purge)
    finally:
        # A failure part-way still removes the smoke Item and its files.
        item = state.get("item")
        if item is not None:
            try:
                client.post(
                    f"{API}/admin/items/{item['id']}/purge",
                    headers=state["headers"],
                    json={"item_number": item["item_number"]},
                )
            except Exception as exc:  # noqa: BLE001
                report.cleanup_failures.append(f"Item {item['item_number']}: {exc}")


def run(
    *,
    storage: StorageProvider | None = None,
    backend: str | None = None,
    multipart_mb: int = 0,
    client=None,
    db_factory=None,
) -> SmokeReport:
    settings = get_settings()
    storage = storage or get_storage(settings)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    report = SmokeReport(
        backend=backend or settings.storage_backend,
        run_prefix=f"{PREFIX}/{stamp}-{uuid.uuid4().hex[:8]}",
    )
    try:
        run_storage_checks(storage, report, multipart_mb=multipart_mb)
        if client is not None:
            run_api_checks(storage, report, client, db_factory)
    finally:
        try:
            storage.delete_prefix(report.run_prefix)
        except Exception as exc:  # noqa: BLE001
            report.cleanup_failures.append(f"{report.run_prefix}/: {exc}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test the configured object store")
    parser.add_argument("--api-url", help="also round-trip an attachment through this API")
    parser.add_argument(
        "--multipart-mb", type=int, default=0,
        help="also upload an object of this many MiB (use 70+ to exercise multipart)",
    )
    args = parser.parse_args(argv)
    if args.multipart_mb < 0:
        parser.error("--multipart-mb must not be negative")
    if args.api_url:
        import httpx

        from modelryx.core.db import SessionLocal

        with httpx.Client(base_url=args.api_url, timeout=120) as client:
            report = run(multipart_mb=args.multipart_mb, client=client, db_factory=SessionLocal)
    else:
        report = run(multipart_mb=args.multipart_mb)
    json.dump(report.as_dict(), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
