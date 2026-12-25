"""Importing parts lists into the standard part library, and the hints to reuse its parts."""

import hashlib
import io
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.insights import revision_insights
from modelryx.core.auth import principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    Item,
    ItemCadName,
    ItemClassification,
    PartClassAttribute,
    Revision,
    User,
)
from modelryx.services.classification import ClassificationError
from modelryx.services.standard_part_import import cell_value, suggest_columns
from modelryx.services.standard_reuse import name_key
from modelryx.services.table_export import Column, Table, write_table
from modelryx.services.table_import import MAX_ROWS, TableError, read_table
from sqlalchemy import select
from test_classification import (  # noqa: F401 -- fixtures
    _attribute,
    _class,
    _put,
    people,
    screws,
    token,
)

client = TestClient(app)
COLUMNS = {
    "item_number": 0,
    "name": 1,
    "attribute:thread": 2,
    "attribute:length": 3,
    "attribute:material": 4,
    "cad_name": 5,
}


# --- reading files ----------------------------------------------------------


def test_reads_the_excel_files_that_modelryx_writes():
    table = Table(
        "Parts",
        [Column("Number"), Column("Length")],
        [["00123", 20], ["=1+1", 2.5], [None, None], ["ÄÖ", None]],
    )
    read = read_table(write_table(table, "xlsx"), "parts.xlsx")
    assert read.columns == ["Number", "Length"]
    assert read.rows == [["00123", 20], ["=1+1", 2.5], ["ÄÖ", None]]
    # The row numbers are those that Excel shows.
    assert read.lines == [2, 3, 5]


@pytest.mark.parametrize(
    ("content", "rows"),
    [
        ("Name;Length\r\nScrew;20,5\r\n".encode("cp1252"), [["Screw", "20,5"]]),
        ("Näme\tLänge\nSchraube\t20\n".encode("utf-16"), [["Schraube", "20"]]),
        ('\ufeffName,Note\n"Screw, long","two\nlines"\n'.encode(), [["Screw, long", "two lines"]]),
        ("Name;Länge\nMutter;Größe 5\n".encode("cp1252"), [["Mutter", "Größe 5"]]),
    ],
)
def test_reads_csv_files_of_different_regions(content, rows):
    assert read_table(content, "parts.csv").rows == rows


def _bomb() -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as book:
        book.writestr("xl/workbook.xml", '<!DOCTYPE x [<!ENTITY a "aa">]><x>&a;</x>')
    return stream.getvalue()


@pytest.mark.parametrize(
    ("content", "name", "message"),
    [
        (b"", "a.csv", "empty"),
        (b"Name\n", "a.csv", "at least one more row"),
        (b"PK\x03\x04broken", "a.xlsx", "cannot be read"),
        (b"\xd0\xcf\x11\xe0old", "a.xls", "cannot be read"),
        (_bomb(), "a.xlsx", "cannot be read"),
        (b"Name\n" + b"x\n" * (MAX_ROWS + 1), "a.csv", "Split it"),
    ],
)
def test_files_that_cannot_be_read_say_why(content, name, message):
    with pytest.raises(TableError, match=message):
        read_table(content, name)


def _definition(data_type, **extra):
    return PartClassAttribute(
        key="length", label="Length", data_type=data_type, allowed_values=[], **extra
    )


def test_cells_are_read_with_decimal_commas_and_the_right_unit():
    length = _definition("NUMBER", unit="mm")
    assert cell_value(length, "20,5") == 20.5
    assert cell_value(length, "20 mm") == 20
    assert cell_value(length, 20.0) == 20
    assert cell_value(_definition("TEXT"), 912) == "912"
    assert cell_value(_definition("BOOLEAN"), "Yes") is True
    for wrong in ("2 in", "1,000", "long"):
        with pytest.raises(ClassificationError):
            cell_value(length, wrong)


def test_columns_are_recognized_by_their_titles():
    found = suggest_columns(
        ["Part Number", "LENGTH [mm]", "Designation", "File Name", "Other"],
        [_definition("NUMBER", unit="mm")],
    )
    assert found == {"item_number": 0, "attribute:length": 1, "name": 2, "cad_name": 3}


def test_cad_names_ignore_case_punctuation_and_file_ending():
    assert name_key("ISO 4762 - M6 × 20.ipt") == name_key("iso_4762 m6x20") == "iso 4762 m6x20"
    assert name_key("Bolt.prt.12") == "bolt"
    assert name_key("M2.5x10") != name_key("M25x10")


# --- importing --------------------------------------------------------------


def _import(headers, class_id, rows, create=True, columns=COLUMNS, cad_system="Inventor"):
    return client.post(
        "/api/v1/classification/import",
        headers=headers,
        json={
            "class_id": class_id,
            "columns": columns,
            "rows": rows,
            "lines": list(range(2, len(rows) + 2)),
            "cad_system": cad_system,
            "create": create,
        },
    )


def _row(token, suffix, thread="M6", length=20, material="Steel 8.8", cad=None):  # noqa: F811
    return [f"{token}-{suffix}", f"{token} part {thread}x{length}", thread, length, material, cad]


def test_file_is_read_and_its_columns_are_suggested(people, screws):  # noqa: F811
    response = client.post(
        "/api/v1/classification/import/read",
        params={"class_id": screws[1]["id"], "filename": "screws.csv"},
        headers=people["designer"],
        content=b"Part number;Name;Thread;Length [mm]\nS-1;Screw;M6;20\nS-2;Screw;M6;25\n",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["suggested"] == {
        "item_number": 0,
        "name": 1,
        "attribute:thread": 2,
        "attribute:length": 3,
    }
    assert body["columns"][3] == {"title": "Length [mm]", "examples": ["20", "25"]}
    assert body["lines"] == [2, 3]


def test_preview_writes_nothing_and_reports_each_row(people, screws, token):  # noqa: F811
    rows = [
        _row(token, "1"),
        _row(token, "2"),
        _row(token, "3", thread="M7"),
        _row(token, "4", length="10 in"),
        [f"{token}-5", None, "M5", 10, "Steel", None],
        [f"{token} 6", "Screw", "M5", 10, "Steel", None],
        _row(token, "7", material=None, length=30),
    ]
    response = _import(people["designer"], screws[1]["id"], rows, create=False)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["new"], body["existing"], body["errors"]) == (2, 0, 5)
    messages = [row["message"] for row in body["rows"]]
    assert messages[0] == ""
    assert messages[1] == "The same part as in row 2"
    assert "must be one of" in messages[2]
    assert "is not in mm" in messages[3]
    assert messages[4] == "The name is missing"
    assert "can only have" in messages[5]
    assert messages[6] == "Missing: Material"
    with SessionLocal() as db:
        assert not db.scalar(select(Item.id).where(Item.part_number.like(f"{token}%")))


def test_imported_parts_can_be_found_and_approved_by_others(people, screws, token):  # noqa: F811
    screw = screws[1]
    created = _import(people["designer"], screw["id"], [_row(token, "1", cad="ISO 4762 M6x20.ipt")])
    assert created.status_code == 200, created.text
    row = created.json()["rows"][0]
    item_id = row["item_id"]

    # No CAD file and no status yet, but not only for the person who imported it.
    for role in ("reader", "reviewer"):
        assert client.get(f"/api/v1/items/{item_id}", headers=people[role]).status_code == 200
    query = {"class_id": screw["id"], "standard_only": False, "text": "iso 4762"}
    found = client.post(
        "/api/v1/classification/library/search", headers=people["reader"], json=query
    ).json()
    assert [hit["item_id"] for hit in found["items"]] == [item_id]
    assert found["items"][0]["standard_status"] is None
    assert found["items"][0]["revision_id"] is None

    detail = client.get(f"/api/v1/items/{item_id}/classification", headers=people["reviewer"])
    assert detail.json()["cad_names"] == [{"cad_system": "Inventor", "name": "ISO 4762 M6x20.ipt"}]
    approved = _put(
        people["reviewer"],
        item_id,
        {
            "class_id": screw["id"],
            "attribute_values": row["values"],
            "standard_status": "PREFERRED",
        },
    )
    assert approved.status_code == 200, approved.text
    removed = client.delete(
        f"/api/v1/items/{item_id}/classification", headers=people["administrator"]
    )
    assert removed.status_code == 409
    with SessionLocal() as db:
        actions = set(
            db.scalars(select(AuditLog.action).where(AuditLog.entity_id == uuid.UUID(item_id)))
        )
    assert {"item.created", "classification.item.updated"} <= actions


def test_another_cad_system_adds_its_name_to_the_same_part(people, screws, token):  # noqa: F811
    screw = screws[1]["id"]
    first = _import(people["designer"], screw, [_row(token, "1", cad="Inventor name")]).json()
    item_id = first["rows"][0]["item_id"]
    again = _row(token, "OTHER", material="steel 8.8", cad="hex_screw-6.sldprt")
    for expected in (1, 0):
        body = _import(people["designer"], screw, [again], cad_system="SOLIDWORKS").json()
        assert (body["new"], body["existing"], body["cad_names"]) == (0, 1, expected)
        assert body["rows"][0]["item_id"] == item_id
    with SessionLocal() as db:
        names = db.scalars(select(ItemCadName).where(ItemCadName.item_id == uuid.UUID(item_id)))
        assert {name.cad_system for name in names} == {"Inventor", "SOLIDWORKS"}
    # Another material is another part, and a used number is an error.
    body = _import(
        people["designer"],
        screw,
        [_row(token, "2", material="A2-70"), _row(token, "1", material="A4-80")],
    ).json()
    assert [row["result"] for row in body["rows"]] == ["new", "error"]
    assert "already used" in body["rows"][1]["message"]


def test_import_needs_a_designer_a_name_and_an_active_class(people, screws, token):  # noqa: F811
    screw = screws[1]["id"]
    rows = [_row(token, "1")]
    assert _import(people["reader"], screw, rows).status_code == 403
    assert _import(people["reviewer"], screw, rows).status_code == 403
    assert _import(people["designer"], screw, rows, columns={"item_number": 0}).status_code == 422
    unknown = {"name": 1, "attribute:colour": 2}
    assert _import(people["designer"], screw, rows, columns=unknown).status_code == 422
    assert _import(people["designer"], str(uuid.uuid4()), rows).status_code == 422


# --- the first CAD file -----------------------------------------------------


def test_first_cad_file_becomes_the_first_revision(people, screws, token):  # noqa: F811
    rows = [[*_row(token, "1"), "From the list"]]
    columns = {**COLUMNS, "description": 6}
    created = _import(people["administrator"], screws[1]["id"], rows, columns=columns).json()
    item_id = created["rows"][0]["item_id"]
    headers = people["designer"]
    content = f"solid {token}".encode()

    def stage():
        response = client.post(
            "/api/v1/staging",
            headers=headers,
            json={
                "client_staging_id": str(uuid.uuid4()),
                "operation": "CREATE_REVISION",
                "item_id": item_id,
                "files": [
                    {
                        "logical_path": "Screw.FCStd",
                        "filename": "Screw.FCStd",
                        "byte_size": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "mime_type": "application/octet-stream",
                    }
                ],
            },
        )
        return response

    created = stage()
    assert created.status_code == 201, created.text
    staging = created.json()
    file = staging["files"][0]
    uploaded = client.put(
        file["upload_url"],
        headers={**headers, "Content-Type": "application/octet-stream"},
        content=content,
    )
    assert uploaded.status_code == 200, uploaded.text
    proposal = client.put(
        f"/api/v1/staging/{staging['id']}/proposal",
        headers=headers,
        json={
            "expected_snapshot_version": staging["snapshot_version"],
            "operation": "CREATE_REVISION",
            "destination": {"item_id": item_id, "revision_id": None},
            "item": {"item_number": f"{token}-1", "name": "Screw", "item_type": "PART"},
            "revision": {"revision_code": "A", "cad_system": "FreeCAD", "native_format": "FCStd"},
            "artifacts": [
                {
                    "client_artifact_id": str(uuid.uuid4()),
                    "artifact_type": "CAD_MODEL",
                    "name": "Screw",
                    "classification": "AUTHORITATIVE",
                    "relation_type": "SPECIFICATION",
                    "is_primary": True,
                    "files": [
                        {
                            "staged_file_id": file["id"],
                            "reference_name": "MODEL",
                            "role": "PRIMARY",
                        }
                    ],
                }
            ],
            "identity_decisions": [{"staged_file_id": file["id"], "decision": "CREATE_NEW"}],
            "bom": [],
        },
    )
    assert proposal.status_code == 200, proposal.text
    version = proposal.json()["snapshot_version"]
    checked = client.post(f"/api/v1/staging/{staging['id']}/validate", headers=headers)
    assert checked.status_code == 200, checked.text
    ready = client.post(
        f"/api/v1/staging/{staging['id']}/ready",
        headers=headers,
        json={"expected_snapshot_version": version},
    )
    assert ready.status_code == 200, ready.text
    committed = client.post(
        f"/api/v1/uploads/{staging['id']}/commit",
        headers=headers,
        json={"snapshot_version": version, "commit_id": str(uuid.uuid4())},
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["item_id"] == item_id
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(item_id))
        assert str(item.current_revision_id) == committed.json()["revision_id"]
        assert item.description == "From the list"
        assert db.get(ItemClassification, item.id).attribute_values["thread"] == "M6"
    # Now there is a revision, so a second "first" one is refused.
    assert stage().status_code == 409


# --- reuse hints ------------------------------------------------------------


def _uploaded(token, name, part_number=None):  # noqa: F811
    with SessionLocal() as db:
        owner = db.scalar(select(User.id).limit(1))
        item = Item(
            part_number=part_number or f"{token}-NEW-{uuid.uuid4().hex[:6]}",
            name=name,
            created_by=owner,
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system="Inventor",
            native_format="IPT",
            metadata_json={},
            search_text="",
            state="READY",
            created_by=owner,
        )
        db.add(revision)
        db.flush()
        item.current_revision_id = revision.id
        db.commit()
        return str(item.id), str(revision.id)


def _hint(headers, ids):
    response = client.get(f"/api/v1/ai/items/{ids[0]}/revisions/{ids[1]}/insights", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    hints = [row for row in body["insights"] if row["code"] == "STANDARD_PART_EXISTS"]
    return (hints[0] if hints else None), body["checks"]["standard_parts"]


@pytest.fixture
def library(people, screws, token):  # noqa: F811
    """Two sizes; the M6x20 is preferred, and the M6x25 has no status."""
    rows = [
        _row(token, "20", cad=f"{token} Zyl 6-20.ipt"),
        _row(token, "25", length=25, cad=f"{token} Zyl 6-25.ipt"),
    ]
    body = _import(people["designer"], screws[1]["id"], rows).json()
    first = body["rows"][0]
    response = _put(
        people["reviewer"],
        first["item_id"],
        {
            "class_id": screws[1]["id"],
            "attribute_values": first["values"],
            "standard_status": "PREFERRED",
        },
    )
    assert response.status_code == 200, response.text
    return first["item_id"]


def test_hint_for_the_name_of_a_cad_library(people, token, library):  # noqa: F811
    ids = _uploaded(token, f"{token.lower()}_zyl 6-20")
    hint, state = _hint(people["reader"], ids)
    assert state == "checked"
    assert hint["related"] == [
        {
            "item_id": library,
            "revision_id": None,
            "item_number": f"{token}-20",
            "revision_code": None,
        }
    ]
    assert "a preferred standard part known as" in hint["message"]
    assert "in Inventor" in hint["message"]
    # The other size is in the library, but nobody recommended it.
    assert _hint(people["reader"], _uploaded(token, f"{token} Zyl 6-25"))[0] is None
    # The standard part itself, and the assistant, which can only link revisions.
    with SessionLocal() as db:
        item, revision = (
            db.get(model, uuid.UUID(key)) for model, key in zip((Item, Revision), ids, strict=True)
        )
        principal = principal_for_user(db.get(User, item.created_by))
        report = revision_insights(db, principal, item, revision)
        assert any(insight.code == "STANDARD_PART_EXISTS" for insight in report.insights)


def test_hint_for_the_same_sizes(people, screws, token, library):  # noqa: F811
    screw = screws[1]["id"]

    def classified(values):
        ids = _uploaded(token, "Something")
        response = _put(
            people["designer"], ids[0], {"class_id": screw, "attribute_values": values}
        )
        assert response.status_code == 200, response.text
        return _hint(people["reader"], ids)[0]

    same = classified({"thread": "M6", "length": 20, "material": "STEEL 8.8"})
    assert "same Material (Steel 8.8), Length (20 mm) and Thread (M6)" in same["message"]
    other = classified({"thread": "M6", "length": 20, "material": "Brass"})
    assert "differs in Material (Steel 8.8, this part has Brass)" in other["message"]
    unknown = classified({"thread": "M6", "length": 20})
    assert "Not known for this part: Material" in unknown["message"]
    # Another size, a size without a recommended part, or an unknown size.
    assert classified({"thread": "M5", "length": 20}) is None
    assert classified({"thread": "M6", "length": 25}) is None
    assert classified({"thread": "M6"}) is None


def test_hint_from_the_name_of_an_unclassified_part(people, token):  # noqa: F811
    admin = people["administrator-only"]
    name = f"Zapfen{token.lower()}"
    part_class = _class(admin, f"{token}.ZAPF", name)
    _attribute(admin, part_class["id"], "diameter", "NUMBER", unit="mm", required=True)
    _attribute(admin, part_class["id"], "length", "NUMBER", unit="mm", required=True)
    columns = {"item_number": 0, "name": 1, "attribute:diameter": 2, "attribute:length": 3}
    body = _import(
        people["designer"], part_class["id"], [[f"{token}-Z", "Pin", 6, 20]], columns=columns
    ).json()
    row = body["rows"][0]
    status = {"standard_status": "APPROVED", "attribute_values": row["values"]}
    response = _put(people["reviewer"], row["item_id"], {"class_id": part_class["id"], **status})
    assert response.status_code == 200, response.text
    hint, _ = _hint(people["reader"], _uploaded(token, f"{name} M6x20"))
    assert "an approved standard part with the same" in hint["message"]
    assert _hint(people["reader"], _uploaded(token, f"{name} M6x30"))[0] is None
    assert _hint(people["reader"], _uploaded(token, "Bracket"))[1] == "no_class"
