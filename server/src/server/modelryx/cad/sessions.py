import hashlib
from datetime import UTC, datetime
from pathlib import Path

from modelryx.models import CADSession
from modelryx.services.storage import StorageProvider, join_key, validate_key

ACTIVE_SESSION_STATES = {
    "CREATED",
    "OPENING",
    "READY",
    "EXECUTING",
    "VERIFYING",
    "READY_TO_REVIEW",
}
TERMINAL_SESSION_STATES = {"COMMITTED", "FAILED", "DISCARDED", "CANCELLED", "EXPIRED"}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


WORKSPACE_PREFIX = "cad-sessions"


def isolated_workspace_key(session_id, filename: str) -> str:
    """Storage key of a CAD session's private copy of its native source."""
    safe_suffix = Path(filename).suffix.lower()
    if not safe_suffix or len(safe_suffix) > 20 or not safe_suffix[1:].isalnum():
        raise ValueError("CAD sessions require a filename with a safe native extension")
    return join_key(WORKSPACE_PREFIX, str(session_id), f"source{safe_suffix}")


def workspace_key_for(storage_key: str) -> str:
    """The session workspace (storage key prefix) that holds ``storage_key``."""
    return storage_key.rsplit("/", 1)[0]


def validate_workspace_key(workspace_key: str) -> str:
    """Accept only ``cad-sessions/<session>`` style workspace prefixes."""
    try:
        key = validate_key(str(workspace_key).rstrip("/"))
    except ValueError as exc:
        raise ValueError("CAD session workspace is outside the configured session root") from exc
    parts = key.split("/")
    if len(parts) < 2 or parts[0] != WORKSPACE_PREFIX:
        raise ValueError("CAD session workspace is outside the configured session root")
    return key


def workspace_object_key(workspace_key: str, relative: str) -> str:
    """Storage key of a file inside a session workspace, rejecting traversal."""
    return join_key(validate_workspace_key(workspace_key), validate_key(relative))


def copy_verified_source(
    storage: StorageProvider,
    source_key: str,
    target_key: str,
    expected_sha256: str,
    max_bytes: int,
) -> None:
    if not storage.exists(source_key):
        raise FileNotFoundError("Authoritative native artifact is unavailable")
    if storage.size(source_key) > max_bytes:
        raise ValueError("Native artifact exceeds the CAD session size limit")
    if storage.sha256(source_key) != expected_sha256:
        raise ValueError("Authoritative native artifact checksum does not match its record")
    if storage.exists(target_key):
        raise FileExistsError("CAD session workspace already holds a source")
    storage.copy(source_key, target_key)
    if storage.sha256(target_key) != expected_sha256:
        storage.delete(target_key)
        raise ValueError("CAD session source copy failed checksum verification")


def expire_if_needed(session: CADSession) -> bool:
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if session.status in ACTIVE_SESSION_STATES and expires_at <= datetime.now(UTC):
        session.status = "EXPIRED"
        session.closed_at = datetime.now(UTC)
        session.lock_version += 1
        return True
    return False


def remove_workspace(storage: StorageProvider, workspace_key: str) -> None:
    try:
        key = validate_workspace_key(workspace_key)
    except ValueError as exc:
        raise ValueError("Refusing to remove an invalid CAD session workspace") from exc
    storage.delete_prefix(key)
