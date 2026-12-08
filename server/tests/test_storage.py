import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from modelryx.services.storage import (
    LocalStorageProvider,
    StorageProvider,
    StoredObject,
    get_storage,
    upload_partial_path,
    work_root,
)


class MemoryStorage(StorageProvider):
    """A provider with no filesystem behind it, exercising the base-class conveniences."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def open_read(self, storage_key):
        import io

        if storage_key not in self.objects:
            raise FileNotFoundError(storage_key)
        return io.BytesIO(self.objects[storage_key])

    def put_file(self, storage_key, source, *, move=False):
        self.objects[storage_key] = Path(source).read_bytes()
        if move:
            Path(source).unlink()

    def exists(self, storage_key):
        return storage_key in self.objects

    def size(self, storage_key):
        if storage_key not in self.objects:
            raise FileNotFoundError(storage_key)
        return len(self.objects[storage_key])

    def delete(self, storage_key):
        self.objects.pop(storage_key, None)

    def iter_objects(self, prefix=""):
        from datetime import UTC, datetime

        for key in sorted(self.objects):
            if key.startswith(prefix):
                yield StoredObject(key, len(self.objects[key]), datetime.now(UTC))


@pytest.fixture
def s3_storage(monkeypatch):
    """The S3 backend against moto's in-process S3, with a key prefix like production."""
    pytest.importorskip("boto3")
    moto = pytest.importorskip("moto")
    import boto3
    from modelryx.services.s3_storage import S3ObjectStorage

    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    with moto.mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="modelryx-test")
        yield S3ObjectStorage("modelryx-test", prefix="site-a", client=client)


@pytest.fixture(params=["local", "memory", "s3"])
def storage(request, tmp_path: Path) -> StorageProvider:
    if request.param == "local":
        return LocalStorageProvider(tmp_path / "objects")
    if request.param == "s3":
        return request.getfixturevalue("s3_storage")
    return MemoryStorage()


def test_streamed_round_trip(storage: StorageProvider) -> None:
    with storage.open_write("parts/one/file.step") as stream:
        stream.write(b"step-")
        stream.write(b"data")

    assert storage.exists("parts/one/file.step")
    assert storage.size("parts/one/file.step") == 9
    with storage.open_read("parts/one/file.step") as stream:
        assert stream.read() == b"step-data"
    assert storage.sha256("parts/one/file.step") == hashlib.sha256(b"step-data").hexdigest()


def test_failed_write_publishes_nothing(storage: StorageProvider) -> None:
    with pytest.raises(RuntimeError), storage.open_write("parts/broken.step") as stream:
        stream.write(b"partial")
        raise RuntimeError("client went away")
    assert not storage.exists("parts/broken.step")


def test_put_file_move_consumes_source(storage: StorageProvider, tmp_path: Path) -> None:
    source = tmp_path / "upload.partial"
    source.write_bytes(b"uploaded")
    storage.put_file("blobs/ab/abc-8", source, move=True)
    assert not source.exists()
    assert storage.read_bytes("blobs/ab/abc-8") == b"uploaded"

    kept = tmp_path / "kept.bin"
    kept.write_bytes(b"kept")
    storage.put_file("blobs/ab/kept", kept)
    assert kept.read_bytes() == b"kept"


def test_copy_download_and_local_file(storage: StorageProvider, tmp_path: Path) -> None:
    storage.put_bytes("a/source.bin", b"source")
    storage.copy("a/source.bin", "b/copy.bin")
    storage.put_bytes("b/copy.bin", b"changed")
    assert storage.read_bytes("a/source.bin") == b"source"

    target = storage.download_to("a/source.bin", tmp_path / "out" / "local.bin")
    assert target.read_bytes() == b"source"
    with storage.local_file("a/source.bin") as path:
        assert path.read_bytes() == b"source"
    with pytest.raises(FileNotFoundError):
        storage.read_bytes("a/missing.bin")
    with pytest.raises(FileNotFoundError):
        storage.size("a/missing.bin")


def test_listing_and_prefix_delete(storage: StorageProvider) -> None:
    for key in ("cad-sessions/s1/source.step", "cad-sessions/s1/execution-1/result.step",
                "cad-sessions/s10/source.step", "parts/p/model.glb"):
        storage.put_bytes(key, key.encode())

    assert sorted(item.key for item in storage.iter_objects("cad-sessions/s1/")) == [
        "cad-sessions/s1/execution-1/result.step",
        "cad-sessions/s1/source.step",
    ]
    assert storage.delete_prefix("cad-sessions/s1") == 2
    assert storage.exists("cad-sessions/s10/source.step")
    assert {item.key for item in storage.iter_objects()} == {
        "cad-sessions/s10/source.step",
        "parts/p/model.glb",
    }


@pytest.mark.parametrize(
    "key", ["../outside", "/absolute", "a//b", "a/./b", "a\\b", "", "a/../../b"]
)
def test_rejects_unsafe_keys(storage: StorageProvider, key: str) -> None:
    with pytest.raises(ValueError):
        storage.put_bytes(key, b"x")


def _served(storage: StorageProvider, **request_headers):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    def endpoint(_request):
        return storage.file_response(
            "docs/report.pdf", media_type="application/pdf", filename="Bericht ü.pdf"
        )

    app = Starlette(routes=[Route("/file", endpoint)])
    return TestClient(app).get("/file", headers=request_headers)


def test_file_response_serves_whole_objects_and_byte_ranges(storage: StorageProvider) -> None:
    body = b"%PDF-1.7 " + bytes(range(256)) * 4
    storage.put_bytes("docs/report.pdf", body)

    whole = _served(storage)
    assert whole.status_code == 200
    assert whole.content == body
    assert whole.headers["content-length"] == str(len(body))
    assert whole.headers["accept-ranges"] == "bytes"
    assert whole.headers["content-disposition"] == (
        "attachment; filename*=utf-8''Bericht%20%C3%BC.pdf"
    )

    part = _served(storage, range="bytes=4-99")
    assert part.status_code == 206
    assert part.content == body[4:100]
    assert part.headers["content-range"] == f"bytes 4-99/{len(body)}"

    suffix = _served(storage, range="bytes=-10")
    assert suffix.status_code == 206 and suffix.content == body[-10:]
    open_ended = _served(storage, range=f"bytes={len(body) - 3}-")
    assert open_ended.status_code == 206 and open_ended.content == body[-3:]

    unsatisfiable = _served(storage, range=f"bytes={len(body) + 5}-")
    assert unsatisfiable.status_code == 416
    assert unsatisfiable.headers["content-range"] == f"bytes */{len(body)}"


def test_file_response_raises_for_missing_objects(storage: StorageProvider) -> None:
    with pytest.raises(FileNotFoundError):
        storage.file_response("docs/missing.pdf")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None), ("bytes=0-0", (0, 0)), ("bytes=5-", (5, 9)), ("bytes=-3", (7, 9)),
        ("bytes=8-100", (8, 9)), ("bytes=10-", False), ("bytes=-0", False),
        ("bytes=4-2", False), ("bytes=0-1,4-5", None), ("items=0-1", None), ("bytes=-", None),
    ],
)
def test_range_parsing(header, expected) -> None:
    from modelryx.services.object_response import parse_range

    assert parse_range(header, 10) == expected


def test_local_listing_skips_host_scratch(tmp_path: Path) -> None:
    settings = SimpleNamespace(storage_root=tmp_path)
    storage = get_storage(settings)
    storage.put_bytes("parts/model.step", b"model")
    partial = upload_partial_path(settings, "parts/upload.step")
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"part")

    assert work_root(settings).is_relative_to(tmp_path)
    assert [item.key for item in storage.iter_objects()] == ["parts/model.step"]
    with pytest.raises(ValueError):
        upload_partial_path(settings, "../escape")


def test_work_root_can_live_outside_the_object_store(tmp_path: Path) -> None:
    settings = SimpleNamespace(storage_root=tmp_path / "objects", work_root=tmp_path / "work")
    assert upload_partial_path(settings, "parts/a.step") == (
        tmp_path / "work" / "uploads" / "parts" / "a.step.partial"
    )
    assert storage_free_bytes_is_reported(settings)


def storage_free_bytes_is_reported(settings) -> bool:
    free = get_storage(settings).free_bytes()
    return free is not None and free > 0


def test_s3_keys_stay_under_the_configured_prefix(s3_storage) -> None:
    s3_storage.put_bytes("parts/a.step", b"a")
    listed = s3_storage.client.list_objects_v2(Bucket="modelryx-test")["Contents"]
    assert [item["Key"] for item in listed] == ["site-a/parts/a.step"]
    s3_storage.client.put_object(Bucket="modelryx-test", Key="other/b.step", Body=b"b")
    assert [item.key for item in s3_storage.iter_objects()] == ["parts/a.step"]


def test_s3_backend_is_selected_from_settings(monkeypatch, tmp_path: Path) -> None:
    pytest.importorskip("boto3")
    from modelryx.core.config import Settings
    from modelryx.services.s3_storage import S3ObjectStorage

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    settings = Settings(
        environment="test", storage_backend="s3", storage_root=tmp_path / "scratch",
        s3_bucket="modelryx-test", s3_region="us-east-1", s3_endpoint_url="",
    )
    storage = get_storage(settings)
    assert isinstance(storage, S3ObjectStorage)
    assert get_storage(settings) is storage
    assert storage.free_bytes() is None
    assert settings.s3_endpoint_url is None
    # Host-local scratch still lives on this host, under storage_root by default.
    assert work_root(settings) == (tmp_path / "scratch" / ".work").resolve()

    with pytest.raises(ValueError, match="MODELRYX_S3_BUCKET"):
        Settings(environment="test", storage_backend="s3", s3_bucket=" ")
