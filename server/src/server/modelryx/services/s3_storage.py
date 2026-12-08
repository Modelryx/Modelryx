"""S3-compatible object storage backend.

Selected with ``MODELRYX_STORAGE_BACKEND=s3``. Objects live in an existing private
bucket under an optional key prefix; credentials follow the standard AWS credential
chain. Requires the ``s3`` extra (``pip install 'modelryx-server[s3]'``).
"""

from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import ClientError

from modelryx.services.storage import StorageProvider, StoredObject

_MISSING = {"NoSuchKey", "404", "NotFound"}
# Managed transfers switch to multipart above this size and retry parts independently.
_PART_BYTES = 64 * 1024 * 1024
_TRANSFER = TransferConfig(multipart_threshold=_PART_BYTES, multipart_chunksize=_PART_BYTES)


def _missing(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") in _MISSING


class S3ObjectStorage(StorageProvider):
    """Use an existing private bucket; credentials follow the AWS credential chain."""

    def __init__(
        self, bucket: str, *, endpoint_url: str | None = None,
        region_name: str | None = None, prefix: str = "", addressing_style: str = "auto",
        client=None,
    ) -> None:
        if not bucket.strip():
            raise ValueError("An S3 bucket is required")
        if addressing_style not in {"auto", "path", "virtual"}:
            raise ValueError("Invalid S3 addressing style")
        self.bucket = bucket
        self.prefix = self._validate_key(prefix.rstrip("/")) + "/" if prefix else ""
        self.client = client if client is not None else boto3.client(
            "s3", endpoint_url=endpoint_url, region_name=region_name,
            config=Config(
                signature_version="s3v4", s3={"addressing_style": addressing_style},
                connect_timeout=10, read_timeout=60,
                retries={"mode": "standard", "max_attempts": 3},
            ),
        )

    @staticmethod
    def _validate_key(key: str) -> str:
        if (
            not key or "\\" in key or any(ord(char) < 32 for char in key)
            or any(part in {"", ".", ".."} for part in key.split("/"))
        ):
            raise ValueError(
                "Object keys must be relative paths without empty or traversal segments"
            )
        return key

    def _key(self, storage_key: str) -> str:
        key = self.prefix + self._validate_key(storage_key)
        if len(key.encode("utf-8")) > 1024:
            raise ValueError("S3 object key exceeds 1024 bytes")
        return key

    # -- StorageProvider ------------------------------------------------------

    def open_read(self, storage_key: str) -> BinaryIO:
        """Return a streaming body. The caller must close it."""
        key = self._key(storage_key)
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        except ClientError as exc:
            if _missing(exc):
                raise FileNotFoundError(storage_key) from exc
            raise

    def open_range(self, storage_key: str, start: int, end: int) -> BinaryIO:
        """Fetch only the requested bytes from S3."""
        key = self._key(storage_key)
        try:
            return self.client.get_object(
                Bucket=self.bucket, Key=key, Range=f"bytes={start}-{end}"
            )["Body"]
        except ClientError as exc:
            if _missing(exc):
                raise FileNotFoundError(storage_key) from exc
            raise

    def put_file(self, storage_key: str, source: Path, *, move: bool = False) -> None:
        """Upload a complete file. S3 publishes an object only once the upload completes."""
        with Path(source).open("rb") as stream:
            self.put_stream(storage_key, stream)
        if move:
            Path(source).unlink(missing_ok=True)

    def put_stream(self, storage_key: str, source: BinaryIO) -> int:
        """Upload from the stream's current position, using managed multipart transfers.

        Returns the number of bytes uploaded, or -1 for a stream that cannot seek.
        """
        key = self._key(storage_key)
        length = -1
        if source.seekable():
            start = source.tell()
            length = source.seek(0, 2) - start
            source.seek(start)
        self.client.upload_fileobj(source, self.bucket, key, Config=_TRANSFER)
        return length

    def copy(self, source_key: str, destination_key: str) -> None:
        """Server-side copy; large objects are copied in parts without passing through here."""
        source = {"Bucket": self.bucket, "Key": self._key(source_key)}
        destination = self._key(destination_key)
        try:
            self.client.copy(source, self.bucket, destination, Config=_TRANSFER)
        except ClientError as exc:
            if _missing(exc):
                raise FileNotFoundError(source_key) from exc
            raise

    def _head(self, storage_key: str) -> dict | None:
        try:
            return self.client.head_object(Bucket=self.bucket, Key=self._key(storage_key))
        except ClientError as exc:
            if _missing(exc):
                return None
            raise

    def exists(self, storage_key: str) -> bool:
        return self._head(storage_key) is not None

    def size(self, storage_key: str) -> int:
        head = self._head(storage_key)
        if head is None:
            raise FileNotFoundError(storage_key)
        return int(head["ContentLength"])

    def delete(self, storage_key: str) -> None:
        """Delete the current object; versioned buckets retain historical versions."""
        self.client.delete_object(Bucket=self.bucket, Key=self._key(storage_key))

    def iter_objects(self, prefix: str = "") -> Iterator[StoredObject]:
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self.prefix + prefix):
            for item in page.get("Contents", []):
                key = item["Key"][len(self.prefix):]
                if key and not key.endswith("/"):
                    yield StoredObject(key, int(item["Size"]), item["LastModified"])

    # -- Compatibility helpers -------------------------------------------------

    def upload(self, storage_key: str, source: BinaryIO) -> None:
        self.put_stream(storage_key, source)

    def upload_file(self, storage_key: str, source: Path) -> None:
        self.put_file(storage_key, source)

    def open_download(self, storage_key: str) -> BinaryIO:
        return self.open_read(storage_key)

    def download_file(self, storage_key: str, destination: Path) -> None:
        """Publish a complete local copy atomically; remove temporary files on failure."""
        self.download_to(storage_key, destination)
