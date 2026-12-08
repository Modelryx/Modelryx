"""Object storage for authoritative and derived files.

Every durable file Modelryx keeps (uploads, blobs, worker outputs, CAD session
workspaces) is addressed by a *storage key*: a relative, ``/``-separated name
such as ``parts/<id>/revisions/<id>/artifacts/<id>/model.step``. Application
code reads and writes objects only through :class:`StorageProvider`, using
streams. It never builds a filesystem path from a storage key, so the API and the
workers can run on different hosts with a shared backend such as S3.

Files that tools need on disk (converters, archive writers, external worker
uploads) are materialized with :meth:`StorageProvider.local_file` or
:meth:`StorageProvider.download_to` into the caller's own scratch directory.

Host-local scratch space (resumable upload parts, derived preview caches) is not
object storage: it lives under :func:`work_root` and is never shared between hosts.
"""

import hashlib
import os
import shutil
import tempfile
import threading
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO

if TYPE_CHECKING:
    from starlette.responses import Response

CHUNK_BYTES = 1024 * 1024
WORK_DIRECTORY = ".work"


@dataclass(frozen=True)
class StoredObject:
    key: str
    byte_size: int
    modified_at: datetime


def validate_key(storage_key: str) -> str:
    """Reject keys that are absolute, empty or contain traversal segments."""
    if (
        not isinstance(storage_key, str)
        or not storage_key
        or "\\" in storage_key
        or storage_key.startswith("/")
        or any(ord(character) < 32 for character in storage_key)
        or any(part in {"", ".", ".."} for part in storage_key.split("/"))
    ):
        raise ValueError("Storage keys must be relative paths without traversal segments")
    return storage_key


def join_key(*parts: str) -> str:
    """Join storage key segments, validating the result."""
    return validate_key("/".join(part.strip("/") for part in parts if part.strip("/")))


def key_name(storage_key: str) -> str:
    return PurePosixPath(storage_key).name


def _copy_stream(source: BinaryIO, target: BinaryIO, digest: Any | None = None) -> int:
    copied = 0
    while chunk := source.read(CHUNK_BYTES):
        if digest is not None:
            digest.update(chunk)
        target.write(chunk)
        copied += len(chunk)
    return copied


def content_disposition(filename: str, disposition_type: str = "attachment") -> str:
    """RFC 6266 Content-Disposition value, encoded the same way as Starlette's FileResponse."""
    from urllib.parse import quote

    quoted = quote(filename)
    if quoted != filename:
        return f"{disposition_type}; filename*=utf-8''{quoted}"
    return f'{disposition_type}; filename="{filename}"'


class StorageProvider(ABC):
    """Stream-oriented access to stored objects."""

    # -- primitives every provider implements ---------------------------------

    @abstractmethod
    def open_read(self, storage_key: str) -> BinaryIO:
        """Open an object for reading. Raises FileNotFoundError when it is missing."""

    @abstractmethod
    def put_file(self, storage_key: str, source: Path, *, move: bool = False) -> None:
        """Publish a complete local file as ``storage_key``, replacing any object there.

        Publication is atomic: readers see the old object or the new one, never a
        partial write. ``move=True`` lets the provider consume ``source``; it is
        gone afterwards whether or not the provider could rename it in place.
        """

    @abstractmethod
    def exists(self, storage_key: str) -> bool: ...

    @abstractmethod
    def size(self, storage_key: str) -> int:
        """Byte size of an object. Raises FileNotFoundError when it is missing."""

    @abstractmethod
    def delete(self, storage_key: str) -> None:
        """Delete an object if it exists."""

    @abstractmethod
    def iter_objects(self, prefix: str = "") -> Iterator[StoredObject]:
        """Yield every stored object whose key starts with ``prefix``."""

    # -- conveniences built on the primitives ---------------------------------

    @contextmanager
    def open_write(self, storage_key: str) -> Iterator[BinaryIO]:
        """Write a new object through a stream; it is published only if the block succeeds."""
        validate_key(storage_key)
        with tempfile.TemporaryDirectory(prefix="modelryx-put-") as directory:
            temporary = Path(directory) / "object"
            with temporary.open("wb") as stream:
                yield stream
            self.put_file(storage_key, temporary, move=True)

    def put_stream(self, storage_key: str, source: BinaryIO) -> int:
        with self.open_write(storage_key) as target:
            return _copy_stream(source, target)

    def put_bytes(self, storage_key: str, content: bytes) -> None:
        with self.open_write(storage_key) as target:
            target.write(content)

    def read_bytes(self, storage_key: str) -> bytes:
        with self.open_read(storage_key) as stream:
            return stream.read()

    def sha256(self, storage_key: str) -> str:
        digest = hashlib.sha256()
        with self.open_read(storage_key) as stream:
            while chunk := stream.read(CHUNK_BYTES):
                digest.update(chunk)
        return digest.hexdigest()

    def copy(self, source_key: str, destination_key: str) -> None:
        with self.open_read(source_key) as source:
            self.put_stream(destination_key, source)

    def download_to(self, storage_key: str, destination: Path) -> Path:
        """Write a private local copy of an object to ``destination``."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.download")
        try:
            with self.open_read(storage_key) as source, temporary.open("xb") as target:
                _copy_stream(source, target)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    @contextmanager
    def local_file(self, storage_key: str) -> Iterator[Path]:
        """Yield a local, read-only path to the object's bytes for the duration of the block.

        Callers must not modify or keep the path. Remote providers download a
        temporary copy that is removed when the block exits.
        """
        with tempfile.TemporaryDirectory(prefix="modelryx-get-") as directory:
            yield self.download_to(storage_key, Path(directory) / key_name(storage_key))

    def delete_prefix(self, prefix: str) -> int:
        """Delete every object under ``prefix/`` and return how many were removed."""
        prefix = validate_key(prefix.rstrip("/")) + "/"
        keys = [stored.key for stored in self.iter_objects(prefix)]
        for key in keys:
            self.delete(key)
        return len(keys)

    def file_response(
        self,
        storage_key: str,
        *,
        media_type: str | None = None,
        filename: str | None = None,
        headers: dict[str, str] | None = None,
        content_disposition_type: str = "attachment",
    ) -> "Response":
        """Serve an object over HTTP, honouring single byte ranges.

        Raises FileNotFoundError when it is missing.
        """
        from modelryx.services.object_response import ObjectResponse

        response_headers = dict(headers or {})
        if filename is not None:
            response_headers.setdefault(
                "content-disposition", content_disposition(filename, content_disposition_type)
            )
        return ObjectResponse(
            self,
            storage_key,
            self.size(storage_key),
            media_type=media_type,
            headers=response_headers,
        )

    def open_range(self, storage_key: str, start: int, end: int) -> BinaryIO:
        """Open bytes ``start``..``end`` (inclusive) of an object for reading."""
        stream = self.open_read(storage_key)
        try:
            if stream.seekable():
                stream.seek(start)
            else:
                skipped = 0
                while skipped < start:
                    chunk = stream.read(min(CHUNK_BYTES, start - skipped))
                    if not chunk:
                        break
                    skipped += len(chunk)
        except BaseException:
            stream.close()
            raise
        return stream

    def free_bytes(self) -> int | None:
        """Free capacity in bytes, or None when the store has no fixed capacity."""
        return None


class LocalStorageProvider(StorageProvider):
    """Objects stored as files under one directory, keyed by their relative path.

    This is the only class that maps storage keys to filesystem paths.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, storage_key: str) -> Path:
        validate_key(storage_key)
        path = (self.root / storage_key).resolve()
        if not path.is_relative_to(self.root) or path == self.root:
            raise ValueError("Storage key escapes the configured root")
        return path

    def open_read(self, storage_key: str) -> BinaryIO:
        path = self._path(storage_key)
        if not path.is_file():
            raise FileNotFoundError(storage_key)
        return path.open("rb")

    def put_file(self, storage_key: str, source: Path, *, move: bool = False) -> None:
        destination = self._path(storage_key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.put")
        try:
            if move:
                try:
                    os.replace(source, temporary)
                except OSError:
                    shutil.copyfile(source, temporary)
                    Path(source).unlink(missing_ok=True)
            else:
                shutil.copyfile(source, temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def copy(self, source_key: str, destination_key: str) -> None:
        source = self._path(source_key)
        if not source.is_file():
            raise FileNotFoundError(source_key)
        self.put_file(destination_key, source)

    def exists(self, storage_key: str) -> bool:
        return self._path(storage_key).is_file()

    def size(self, storage_key: str) -> int:
        path = self._path(storage_key)
        if not path.is_file():
            raise FileNotFoundError(storage_key)
        return path.stat().st_size

    def delete(self, storage_key: str) -> None:
        self._path(storage_key).unlink(missing_ok=True)

    def delete_prefix(self, prefix: str) -> int:
        removed = super().delete_prefix(prefix)
        directory = self._path(prefix.rstrip("/"))
        if directory.is_dir():
            shutil.rmtree(directory)
        return removed

    def iter_objects(self, prefix: str = "") -> Iterator[StoredObject]:
        start = self.root
        if prefix:
            parent = prefix.rstrip("/").rsplit("/", 1)[0] if "/" in prefix else ""
            start = self._path(parent) if parent else self.root
        if not start.is_dir():
            return
        for directory, directories, files in os.walk(start):
            current = Path(directory)
            # Hidden top-level directories hold host-local scratch, not objects.
            if current == self.root:
                directories[:] = [name for name in directories if not name.startswith(".")]
            directories.sort()
            for name in sorted(files):
                path = current / name
                key = path.relative_to(self.root).as_posix()
                if (
                    not key.startswith(prefix)
                    or not path.is_file()
                    or path.is_symlink()
                    or (name.startswith(".") and name.endswith(".put"))  # in-flight write
                ):
                    continue
                stat = path.stat()
                yield StoredObject(
                    key=key,
                    byte_size=stat.st_size,
                    modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
                )

    @contextmanager
    def local_file(self, storage_key: str) -> Iterator[Path]:
        path = self._path(storage_key)
        if not path.is_file():
            raise FileNotFoundError(storage_key)
        yield path

    def file_response(
        self,
        storage_key: str,
        *,
        media_type: str | None = None,
        filename: str | None = None,
        headers: dict[str, str] | None = None,
        content_disposition_type: str = "attachment",
    ) -> "Response":
        from starlette.responses import FileResponse

        path = self._path(storage_key)
        if not path.is_file():
            raise FileNotFoundError(storage_key)
        return FileResponse(
            path,
            media_type=media_type,
            filename=filename,
            headers=headers,
            content_disposition_type=content_disposition_type,
        )

    def free_bytes(self) -> int | None:
        return shutil.disk_usage(self.root).free


_REMOTE_PROVIDERS: dict[tuple, StorageProvider] = {}
_REMOTE_PROVIDERS_LOCK = threading.Lock()


def get_storage(settings: Any) -> StorageProvider:
    """Return the configured object store."""
    backend = getattr(settings, "storage_backend", "local")
    if backend == "local":
        return LocalStorageProvider(settings.storage_root)
    if backend == "s3":
        identity = (
            "s3",
            settings.s3_bucket,
            settings.s3_prefix,
            settings.s3_endpoint_url,
            settings.s3_region,
            settings.s3_addressing_style,
        )
        # S3 clients are thread-safe and expensive to build; share one per configuration.
        with _REMOTE_PROVIDERS_LOCK:
            provider = _REMOTE_PROVIDERS.get(identity)
            if provider is None:
                try:
                    from modelryx.services.s3_storage import S3ObjectStorage
                except ImportError as exc:  # pragma: no cover - depends on installed extras
                    raise RuntimeError(
                        "MODELRYX_STORAGE_BACKEND=s3 requires the s3 extra (boto3)"
                    ) from exc
                provider = S3ObjectStorage(
                    settings.s3_bucket,
                    prefix=settings.s3_prefix,
                    endpoint_url=settings.s3_endpoint_url,
                    region_name=settings.s3_region,
                    addressing_style=settings.s3_addressing_style,
                )
                _REMOTE_PROVIDERS[identity] = provider
        return provider
    raise ValueError(f"Unsupported storage backend: {backend!r}")


def work_root(settings: Any) -> Path:
    """Host-local scratch directory for resumable uploads and derived caches.

    ``MODELRYX_WORK_ROOT`` when set, otherwise the hidden ``.work`` directory under
    ``storage_root``. With a local store that keeps uploads on the same filesystem as
    objects, so they are published with a rename. With S3, ``storage_root`` only holds
    this scratch space.
    """
    configured = getattr(settings, "work_root", None)
    root = Path(configured) if configured else Path(settings.storage_root) / WORK_DIRECTORY
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def work_path(settings: Any, area: str, storage_key: str, suffix: str = "") -> Path:
    """A scratch file for ``storage_key`` inside one area of the work root."""
    validate_key(storage_key)
    base = (work_root(settings) / area).resolve()
    path = (base / f"{storage_key}{suffix}").resolve()
    if not path.is_relative_to(base):
        raise ValueError("Storage key escapes the work root")
    return path


def upload_partial_path(settings: Any, storage_key: str) -> Path:
    """Host-local file that collects a resumable upload before it is published."""
    return work_path(settings, "uploads", storage_key, ".partial")
