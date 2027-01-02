"""The list of sizes of a part with a configuration table, and Items made from it.

Everything here runs without a CAD system; the FreeCAD worker's own tests make real sizes.
"""

import hashlib
import io
import json
import threading
import uuid
import zipfile
from pathlib import Path

import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    Item,
    ItemProject,
    Project,
    ProjectMember,
    Revision,
    RevisionContentSnapshot,
    StagingSession,
    User,
)
from modelryx.services.artifact_content import current_artifact_files, latest_content_snapshot_id
from modelryx.services.processing import publish_worker_outputs, store_output
from modelryx.services.size_family import read_size_family, searchable
from modelryx.services.storage import get_storage
from sqlalchemy import select

client = TestClient(app)


def package(*names: str, active: str | None = None, change=None, extra=None) -> bytes:
    """What a CAD worker returns. ``change`` edits the list, ``extra`` adds files."""
    entries, sizes = {}, []
    for number, name in enumerate(names):
        files = {}
        for role, suffix in (("step", "step"), ("source", "FCStd")):
            content = f"{role} of {name} ".encode() + uuid.uuid4().bytes
            entries[f"size-{number}.{suffix}"] = content
            files[role] = {
                "path": f"size-{number}.{suffix}",
                "byte_size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        sizes.append(
            {
                "name": name,
                "error": None,
                "parameters": {"Length": f"{number + 1}0 mm"},
                "files": files,
                "overall_mm": [10.0 * (number + 1), 5.0, 5.0],
                "volume_mm3": 250.0,
                "mass_kg": 0.002,
                "material": "Steel",
            }
        )
    manifest = {
        "schemaVersion": 1,
        "active": active or names[0],
        "total": len(names),
        "parameters": ["Length"],
        "notSaved": None,
        "sizes": sizes,
    }
    if change:
        change(manifest)
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for name, content in {**entries, **(extra or {})}.items():
            archive.writestr(name, content)
        archive.writestr("sizes.json", json.dumps(manifest))
    return target.getvalue()


def publish(revision_id: str, content: bytes, directory: Path) -> None:
    """Store a package the way that a finished conversion does."""
    path = directory / f"{uuid.uuid4().hex}.zip"
    path.write_bytes(content)
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(revision_id))
        snapshot = db.get(RevisionContentSnapshot, latest_content_snapshot_id(db, revision.id))
        family = read_size_family(path, 10**8)
        output = store_output(
            db,
            get_storage(get_settings()),
            revision,
            snapshot,
            kind="BUNDLE",
            filename="sizes.zip",
            mime_type="application/zip",
            source=path,
        )
        publish_worker_outputs(db, revision, snapshot, [output])
        revision.derived_metadata_json = {"sizeFamily": family}
        revision.state = "READY"
        db.commit()


@pytest.fixture
def family(tmp_path) -> str:
    """The address of the sizes of a new part with the sizes M6, M8 and M10."""
    return new_family(tmp_path)


def new_family(directory: Path, *names: str, **options) -> str:
    committed = commit_item(
        client,
        item_number=f"SIZES-{uuid.uuid4().hex[:8]}",
        name="Hex bolt",
        files=[("Bolt.FCStd", b"bolt " + uuid.uuid4().bytes)],
    )
    publish(
        committed["revision_id"], package(*(names or ("M6", "M8", "M10")), **options), directory
    )
    return f"/api/v1/items/{committed['item_id']}/revisions/{committed['revision_id']}/sizes"


def sizes(url: str, headers=AUTH) -> dict[str, dict]:
    response = client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    return {size["name"]: size for size in response.json()["sizes"]}


def create(url: str, size: str, headers=AUTH):
    return client.post(f"{url}/items", headers=headers, json={"size": size})


def person(role: str = "designer") -> tuple[uuid.UUID, dict[str, str]]:
    subject = f"sizes-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        user = User(external_subject=subject, display_name="Someone", role=role)
        db.add(user)
        db.commit()
        user_id = user.id
    token = create_access_token(Principal(subject=subject, display_name="Someone", roles=(role,)))
    return user_id, {"Authorization": f"Bearer {token}"}


def read(tmp_path, content: bytes, limit: int = 10**8) -> dict:
    path = tmp_path / "sizes.zip"
    path.write_bytes(content)
    return read_size_family(path, limit)


def test_the_list_of_a_worker_is_read(tmp_path):
    table = read(tmp_path, package("M6", "M8", active="M8"))
    assert (table["active"], table["total"], table["parameters"]) == ("M8", 2, ["Length"])
    first = table["sizes"][0]
    assert first["parameters"] == {"Length": "10 mm"}
    assert first["overall_mm"] == [10.0, 5.0, 5.0]
    assert set(first["files"]) == {"step", "source"}


def test_a_size_that_does_not_rebuild_keeps_its_reason(tmp_path):
    def broken(manifest):
        manifest["sizes"].append(
            {"name": "M99", "error": "Pad failed", "parameters": {}, "files": {}}
        )
        manifest["total"] = 3

    size = read(tmp_path, package("M6", "M8", change=broken))["sizes"][2]
    assert (size["error"], size["files"], size["mass_kg"]) == ("Pad failed", {}, None)


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.update(schemaVersion=2),
        lambda m: m.update(sizes=[]),
        lambda m: m.update(total=1),
        lambda m: m.update(parameters=[{}]),
        lambda m: m["sizes"][0].update(name="M8"),
        lambda m: m["sizes"][0].update(mass_kg=float("nan")),
        lambda m: m["sizes"][0].update(volume_mm3="250"),
        lambda m: m["sizes"][0].update(overall_mm=[1, 2]),
        lambda m: m["sizes"][0].update(parameters={"Unknown": "1"}),
        lambda m: m["sizes"][0]["files"].update(script=m["sizes"][0]["files"]["step"]),
        lambda m: m["sizes"][0]["files"].pop("step"),
        lambda m: m["sizes"][0]["files"]["step"].update(path="../size-0.step"),
        lambda m: m["sizes"][0]["files"]["step"].update(path="size-9.step"),
        lambda m: m["sizes"][0]["files"]["step"].update(path="size-1.step"),
        lambda m: m["sizes"][0]["files"]["step"].update(sha256="0" * 64),
        lambda m: m["sizes"][0]["files"]["step"].update(byte_size=1),
    ],
)
def test_a_wrong_list_is_refused(tmp_path, change):
    with pytest.raises(RuntimeError):
        read(tmp_path, package("M6", "M8", change=change))


def test_a_wrong_package_is_refused(tmp_path):
    for content in (b"PK\x03\x04 nothing", package("M6", extra={"other.txt": b"x"})):
        with pytest.raises(RuntimeError):
            read(tmp_path, content)
    with pytest.raises(RuntimeError, match="size limit"):
        read(tmp_path, package("M6"), limit=20)


def test_search_does_not_read_the_other_sizes():
    assert searchable({"sizeFamily": {"sizes": []}, "partMetadata": {}}) == {"partMetadata": {}}
    assert searchable(None) is None


def test_the_table_shows_the_part_itself_as_its_active_size(family):
    table = sizes(family)
    assert list(table) == ["M6", "M8", "M10"]
    assert table["M6"]["active"] and table["M6"]["item"]["id"] in family
    assert table["M8"]["item"] is None and not table["M8"]["has_item"]
    assert table["M8"]["files"] == ["step", "source"]
    answer = client.get(family, headers=AUTH).json()
    assert (answer["total"], answer["can_create"], answer["not_saved"]) == (3, True, None)
    assert create(family, "M6").status_code == 409


def test_a_part_without_sizes_has_no_table():
    committed = commit_item(
        client,
        item_number=f"ONE-{uuid.uuid4().hex[:8]}",
        name="Plate",
        files=[("Plate.FCStd", b"plate " + uuid.uuid4().bytes)],
    )
    url = f"/api/v1/items/{committed['item_id']}/revisions/{committed['revision_id']}/sizes"
    assert client.get(url, headers=AUTH).status_code == 404
    assert create(url, "M6").status_code == 404


def test_files_of_one_size_are_downloaded(family):
    step = client.get(f"{family}/files/step", headers=AUTH, params={"size": "M8"})
    assert step.status_code == 200 and step.content.startswith(b"step of M8 ")
    assert "M8.step" in step.headers["content-disposition"]
    source = client.get(f"{family}/files/source", headers=AUTH, params={"size": "M8"})
    assert source.content.startswith(b"source of M8 ")
    for role, size in (("step", "M12"), ("script", "M8")):
        missing = client.get(f"{family}/files/{role}", headers=AUTH, params={"size": size})
        assert missing.status_code in {404, 422}


def test_a_size_becomes_an_item_with_its_own_file(family):
    made = create(family, "M8")
    assert made.status_code == 201, made.text
    item = made.json()
    assert item["name"] == "Hex bolt M8"
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(item["revision_id"]))
        assert (revision.revision_code, revision.cad_system) == ("A", "FreeCAD")
        assert revision.native_format == "FCStd"
        # The CAD worker makes its preview and files like those of any other Item.
        assert revision.state == "PROCESSING"
        files = current_artifact_files(db, revision.id)
        assert [file.original_filename for file in files] == ["Hex bolt M8.FCStd"]
    table = sizes(family)
    assert table["M8"]["item"]["item_number"] == item["item_number"]
    again = create(family, "M8")
    assert again.status_code == 409 and item["item_number"] in again.json()["detail"]
    links = client.get(
        f"/api/v1/items/{item['id']}/revisions/{item['revision_id']}/relationships", headers=AUTH
    ).json()
    assert [link["note"] for link in links] == ["Size: M8"]


def test_an_item_made_from_a_size_knows_the_others(family, tmp_path):
    item = create(family, "M8").json()
    publish(item["revision_id"], package("M6", "M8", "M10", active="M8"), tmp_path)
    url = f"/api/v1/items/{item['id']}/revisions/{item['revision_id']}/sizes"
    table = sizes(url)
    assert table["M6"]["item"]["id"] in family
    assert table["M8"]["item"]["id"] == item["id"]
    assert not table["M10"]["has_item"]
    third = create(url, "M10").json()
    assert sizes(family)["M10"]["item"]["id"] == third["id"]
    assert third["name"] == "Hex bolt M10"


def test_a_deleted_item_can_be_made_again(family):
    item = create(family, "M8").json()
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(item["id"])).status = "DELETED"
        db.commit()
    assert not sizes(family)["M8"]["has_item"]
    assert create(family, "M8").status_code == 201


def test_only_modelryx_marks_a_size_as_made(family):
    _, designer = person()
    made = create(family, "M8", designer).json()
    links = f"/api/v1/items/{made['id']}/revisions/{made['revision_id']}/relationships"
    mark = {"target_item_id": family.split("/")[4], "relationship_type": "REFERENCE"}
    refused = client.post(links, headers=designer, json={**mark, "note": "Size: M10"})
    assert refused.status_code == 422 and "made from a size" in refused.json()["detail"]
    link = client.get(links, headers=AUTH).json()[0]["id"]
    assert client.delete(f"{links}/{link}", headers=designer).status_code == 409
    table = sizes(family)
    assert table["M8"]["has_item"] and not table["M10"]["has_item"]
    other = client.post(links, headers=designer, json={**mark, "note": "Same supplier"})
    assert other.status_code == 201, other.text
    assert client.delete(f"{links}/{other.json()['id']}", headers=designer).status_code == 204
    # An administrator can correct a wrong mark.
    assert client.delete(f"{links}/{link}", headers=AUTH).status_code == 204
    assert not sizes(family)["M8"]["has_item"]


def test_a_size_without_a_file_says_why(tmp_path):
    def no_source(manifest):
        manifest["notSaved"] = "This file was saved by a newer FreeCAD"
        for size in manifest["sizes"]:
            size["files"] = {}

    def failed(manifest):
        manifest["sizes"].append(
            {"name": "M99", "error": "Pad failed", "parameters": {}, "files": {}}
        )
        manifest["total"] += 1

    url = new_family(tmp_path, "M6", "M8", change=failed)
    assert "Pad failed" in create(url, "M99").json()["detail"]
    with pytest.raises(RuntimeError):  # Files that the list does not name.
        read(tmp_path, package("M6", change=no_source))
    assert create(url, "M7").status_code == 404


def test_only_people_who_make_items_can_make_sizes(family):
    _, reader = person("reader")
    assert create(family, "M8", reader).status_code == 403
    assert client.get(family, headers=reader).json()["can_create"] is False
    assert create(family, "M8", person()[1]).status_code == 201


def test_the_new_item_is_in_the_project_of_the_part(family):
    member, member_headers = person()
    outsider, outsider_headers = person()
    item_id = uuid.UUID(family.split("/")[4])
    with SessionLocal() as db:
        mine = Project(key=f"S{uuid.uuid4().hex[:8]}".upper(), name="Bolts")
        other = Project(key=f"S{uuid.uuid4().hex[:8]}".upper(), name="Others")
        db.add_all([other, mine])
        db.flush()
        db.add_all(
            [
                ItemProject(item_id=item_id, project_id=other.id),
                ItemProject(item_id=item_id, project_id=mine.id),
                ProjectMember(project_id=mine.id, user_id=member),
            ]
        )
        db.get(Item, item_id).created_by = member
        db.commit()
        project_id = mine.id
    assert client.get(family, headers=outsider_headers).status_code == 404
    assert create(family, "M8", outsider_headers).status_code == 404
    made = create(family, "M8", member_headers)
    assert made.status_code == 201, made.text
    with SessionLocal() as db:
        found = db.scalars(
            select(ItemProject.project_id).where(
                ItemProject.item_id == uuid.UUID(made.json()["id"])
            )
        ).all()
        assert found == [project_id]


def test_the_same_file_in_another_item_stops_the_size(tmp_path):
    url = new_family(tmp_path)
    content = client.get(f"{url}/files/source", headers=AUTH, params={"size": "M8"}).content
    duplicate = commit_item(
        client,
        item_number=f"DUP-{uuid.uuid4().hex[:8]}",
        name="Bolt that exists",
        files=[("M8.FCStd", content)],
    )
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(duplicate["revision_id"])).state = "READY"
        db.commit()
    refused = create(url, "M8")
    assert refused.status_code == 409
    assert "duplicate" in refused.json()["detail"].lower()
    # It leaves nothing behind among the person's uploads.
    with SessionLocal() as db:
        last = db.scalar(select(StagingSession).order_by(StagingSession.created_at.desc()).limit(1))
        assert last.status == "CANCELLED"


@pytest.mark.parametrize("error", [HTTPException(409, "Number taken"), RuntimeError("Disk full")])
def test_an_attempt_that_failed_is_not_tried_again_later(family, monkeypatch, error):
    def fail(*_args):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr("modelryx.api.sizes.process_staging_workflow", fail)
        if isinstance(error, HTTPException):
            assert "Number taken" in create(family, "M8").json()["detail"]
        else:
            with pytest.raises(RuntimeError):
                create(family, "M8")
    with SessionLocal() as db:
        last = db.scalar(select(StagingSession).order_by(StagingSession.created_at.desc()).limit(1))
        # The general worker takes up attempts that are still marked as running.
        assert (last.status, last.result_json["workflow"]["state"]) == ("CANCELLED", "FAILED")
    assert create(family, "M8").status_code == 201


def test_a_damaged_package_makes_no_item(family, tmp_path):
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(family.split("/")[6]))
        table = json.loads(json.dumps(revision.derived_metadata_json))
        for size in table["sizeFamily"]["sizes"]:
            size["files"]["source"]["sha256"] = "0" * 64
        revision.derived_metadata_json = table
        db.commit()
    refused = create(family, "M8")
    assert refused.status_code == 409 and "damaged" in refused.json()["detail"]
    assert not sizes(family)["M8"]["has_item"]


def test_two_requests_at_once_make_one_item(family):
    answers = []

    def ask():
        answers.append(create(family, "M10").status_code)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == [201, 409]
