"""Verify that a restored installation is usable.

Run inside the API container after a restore, once ``/health/ready`` passes::

    python -m modelryx.services.restore_check

It checks that every verified stored object named by the database exists in object storage with
the recorded size and SHA-256, and then exercises the running API: source downloads, revision
previews and item history for a sample of recent records. It prints a JSON report and exits
non-zero when any check fails.

The API checks authenticate as an active administrator with a short-lived token signed by this
container's own ``MODELRYX_JWT_SECRET``; they need no password. Downloads made by the check are
recorded in the audit log like any other download.
"""

import argparse
import hashlib
import io
import json
import sys
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.auth import Principal, create_access_token
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.core.roles import effective_role, roles_for_user
from modelryx.models import (
    Artifact,
    ArtifactFile,
    AuditLog,
    ContentBlob,
    Revision,
    RevisionArtifactRelation,
    User,
)
from modelryx.services.artifact_content import current_artifact_files
from modelryx.services.storage import LocalStorageProvider

API = "/api/v1"
_CHUNK = 1024 * 1024


class HttpClient(Protocol):
    def get(self, url: str, **kwargs: Any) -> Any: ...

    def post(self, url: str, **kwargs: Any) -> Any: ...


@dataclass
class CheckResult:
    name: str
    checked: int = 0
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def check_stored_objects(db: Session, storage: LocalStorageProvider) -> CheckResult:
    """Every verified object the database names must exist with its recorded size and hash."""
    result = CheckResult("stored_objects")
    rows: list[tuple[str, str, int, str]] = [
        (f"artifact_file {row.id}", row.storage_key, row.byte_size, row.sha256)
        for row in db.scalars(
            select(ArtifactFile).where(
                ArtifactFile.state == "VERIFIED", ArtifactFile.content_blob_id.is_(None)
            )
        )
    ]
    rows.extend(
        (f"content_blob {row.id}", row.storage_key, row.byte_size, row.sha256)
        for row in db.scalars(select(ContentBlob).where(ContentBlob.state == "VERIFIED"))
    )
    for label, storage_key, byte_size, sha256 in rows:
        result.checked += 1
        path = storage.path_for(storage_key)
        if not path.is_file():
            result.failures.append(f"{label}: missing {storage_key}")
        elif path.stat().st_size != byte_size:
            result.failures.append(
                f"{label}: {storage_key} is {path.stat().st_size} bytes, expected {byte_size}"
            )
        elif _sha256_file(path) != sha256:
            result.failures.append(f"{label}: {storage_key} SHA-256 does not match")
    return result


def administrator_token(db: Session) -> str | None:
    """Sign a token for an active administrator, as the API itself would after sign-in."""
    for user in db.scalars(
        select(User).where(User.is_active.is_(True)).order_by(User.created_at)
    ):
        roles = tuple(sorted(roles_for_user(user)))
        if "administrator" in roles:
            return create_access_token(
                Principal(
                    subject=user.external_subject,
                    display_name=user.display_name,
                    role=effective_role(roles),
                    auth_version=user.auth_version or 0,
                    roles=roles,
                )
            )
    return None


def api_headers(db: Session, client: HttpClient) -> dict[str, str]:
    token = administrator_token(db)
    if token is None:
        # Nobody has signed in yet, so the bootstrap administrator does not exist in the backup.
        settings = get_settings()
        response = client.post(
            f"{API}/auth/login",
            json={
                "username": settings.bootstrap_admin_username,
                "password": settings.bootstrap_admin_password,
            },
        )
        if response.status_code != 200:
            raise RuntimeError(
                "The restored database has no active administrator and bootstrap sign-in "
                f"returned {response.status_code}"
            )
        token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def check_downloads(db: Session, client: HttpClient, headers: dict, sample: int) -> CheckResult:
    result = CheckResult("downloads")
    files = db.scalars(
        select(ArtifactFile)
        .join(Artifact, Artifact.id == ArtifactFile.artifact_id)
        .where(ArtifactFile.state == "VERIFIED")
        .order_by(ArtifactFile.created_at.desc())
        .limit(sample)
    )
    for row in files:
        result.checked += 1
        url = f"{API}/artifacts/{row.artifact_id}/files/{row.id}/download"
        response = client.get(url, headers=headers)
        if response.status_code != 200:
            result.failures.append(f"GET {url} returned {response.status_code}")
        elif hashlib.sha256(response.content).hexdigest() != row.sha256:
            result.failures.append(f"GET {url} returned content with a different SHA-256")
    return result


def _preview_revisions(db: Session, sample: int) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(RevisionArtifactRelation.revision_id)
            .join(ArtifactFile, ArtifactFile.artifact_id == RevisionArtifactRelation.artifact_id)
            .where(
                ArtifactFile.state == "VERIFIED",
                ArtifactFile.kind == "GLB",
                ArtifactFile.original_filename == "model.glb",
            )
            .group_by(RevisionArtifactRelation.revision_id)
            .order_by(RevisionArtifactRelation.revision_id)
            .limit(sample)
        )
    )


def check_previews(db: Session, client: HttpClient, headers: dict, sample: int) -> CheckResult:
    result = CheckResult("previews")
    for revision_id in _preview_revisions(db, sample):
        current = current_artifact_files(db, revision_id, artifact_types={"GLB", "METADATA"})
        glb = next((row for row in current if row.original_filename == "model.glb"), None)
        metadata = next(
            (row for row in current if row.original_filename == "model-preview.json"), None
        )
        if glb is None or metadata is None:
            # The GLB belongs to an older snapshot; the current one has no complete preview.
            continue
        result.checked += 1
        url = f"{API}/revisions/{revision_id}/preview"
        response = client.get(url, headers=headers)
        if response.status_code != 200:
            result.failures.append(f"GET {url} returned {response.status_code}")
            continue
        try:
            with zipfile.ZipFile(io.BytesIO(response.content)) as package:
                served = {
                    name: hashlib.sha256(package.read(name)).hexdigest()
                    for name in ("model.glb", "model-preview.json")
                }
        except (zipfile.BadZipFile, KeyError) as exc:
            result.failures.append(f"GET {url} returned an unreadable preview package: {exc}")
            continue
        if served != {"model.glb": glb.sha256, "model-preview.json": metadata.sha256}:
            result.failures.append(f"GET {url} served preview files that differ from storage")
    return result


def check_history(db: Session, client: HttpClient, headers: dict, sample: int) -> CheckResult:
    result = CheckResult("history")
    item_ids = list(
        db.scalars(
            select(Revision.part_id)
            .group_by(Revision.part_id)
            .order_by(Revision.part_id)
            .limit(sample)
        )
    )
    for item_id in item_ids:
        result.checked += 1
        url = f"{API}/items/{item_id}/history"
        response = client.get(url, headers=headers)
        if response.status_code != 200:
            result.failures.append(f"GET {url} returned {response.status_code}")
            continue
        entries = response.json()
        recorded = db.scalar(
            select(AuditLog.id).where(AuditLog.entity_id == item_id).limit(1)
        )
        if not isinstance(entries, list) or (recorded is not None and not entries):
            result.failures.append(f"GET {url} lost the item's recorded history")
    return result


def run_checks(
    db: Session,
    storage: LocalStorageProvider,
    client: HttpClient,
    *,
    sample: int = 20,
) -> list[CheckResult]:
    results = [check_stored_objects(db, storage)]
    ready = client.get("/health/ready")
    readiness = CheckResult("api_ready", checked=1)
    if ready.status_code != 200:
        readiness.failures.append(f"GET /health/ready returned {ready.status_code}")
        return [*results, readiness]
    results.append(readiness)
    headers = api_headers(db, client)
    results.append(check_downloads(db, client, headers, sample))
    results.append(check_previews(db, client, headers, sample))
    results.append(check_history(db, client, headers, sample))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a restored Modelryx installation")
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument(
        "--sample", type=int, default=20, help="records to exercise per API check"
    )
    args = parser.parse_args(argv)

    import httpx

    settings = get_settings()
    storage = LocalStorageProvider(settings.storage_root)
    with SessionLocal() as db, httpx.Client(base_url=args.api_url, timeout=120) as client:
        results = run_checks(db, storage, client, sample=args.sample)
    passed = all(result.passed for result in results)
    report = {
        "passed": passed,
        "checks": [{**asdict(result), "passed": result.passed} for result in results],
    }
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
