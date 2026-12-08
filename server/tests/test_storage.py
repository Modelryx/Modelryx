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


@pytest.fixture(params=["local", "memory"])
def storage(request, tmp_path: Path) -> StorageProvider:
    return LocalStorageProvider(tmp_path / "objects") if request.param == "local" else (
        MemoryStorage()
    )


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


def test_file_response_streams_from_any_provider() -> None:
    import asyncio

    storage = MemoryStorage()
    storage.put_bytes("docs/report.pdf", b"%PDF-1.7 body")
    response = storage.file_response(
        "docs/report.pdf", media_type="application/pdf", filename="Bericht ü.pdf"
    )
    assert response.headers["content-length"] == "13"
    assert response.headers["content-disposition"] == (
        "attachment; filename*=utf-8''Bericht%20%C3%BC.pdf"
    )

    async def body() -> bytes:
        return b"".join([chunk async for chunk in response.body_iterator])

    assert asyncio.run(body()) == b"%PDF-1.7 body"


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
