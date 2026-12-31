"""Importing a list of items with their properties from Excel or CSV."""

import csv
import io
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, ItemClassification, ItemNumberTemplate, ItemProject
from modelryx.services.table_export import Column, Table, write_table
from modelryx.services.table_import import read_table
from sqlalchemy import delete, func, select, update
from test_classification import (  # noqa: F401 -- fixtures
    _class,
    _item,
    _put,
    people,
    screws,
    token,
)

client = TestClient(app)
COLUMNS = {
    "item_number": 0,
    "name": 1,
    "item_type": 2,
    "class": 3,
    "attribute:length": 4,
    "attribute:material": 5,
    "description": 6,
}


# Without the properties that only the classes of the ``screws`` fixture have.
PLAIN = {key: index for key, index in COLUMNS.items() if not key.startswith("attribute:")}


def _import(headers, rows, create=True, columns=COLUMNS, **options):
    return client.post(
        "/api/v1/items/import",
        headers=headers,
        json={
            "columns": columns,
            "rows": rows,
            "lines": list(range(2, len(rows) + 2)),
            "create": create,
            **options,
        },
    )


def _row(number, name="Screw", kind=None, class_=None, length=None, material=None, text=None):
    return [number, name, kind, class_, length, material, text]


def _library(headers, text):
    response = client.post(
        "/api/v1/search",
        headers=headers,
        json={"entity_type": "item", "filters": {"item_number_regex": text}, "limit": 100},
    )
    assert response.status_code == 200, response.text
    return {row["item_number"]: row for row in response.json()["results"]}


def _values(item_id):
    with SessionLocal() as db:
        row = db.get(ItemClassification, uuid.UUID(item_id))
        return row and row.attribute_values


def test_file_is_read_and_its_columns_are_suggested(people, screws):  # noqa: F811
    response = client.post(
        "/api/v1/items/import/read",
        params={"filename": "parts.csv"},
        headers=people["designer"],
        content=b"Part No.;Description;Name;Type;Class;Length [mm];Buyer\nP-1;d;n;Part;;20;Ann\n",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["suggested"] == {
        "item_number": 0,
        "description": 1,
        "name": 2,
        "item_type": 3,
        "class": 4,
        "attribute:length": 5,
    }
    assert {"key": "length", "label": "Length", "unit": "mm"} in body["attributes"]
    assert body["columns"][6] == {"title": "Buyer", "examples": ["Ann"]}
    refused = client.post(
        "/api/v1/items/import/read",
        params={"filename": "parts.csv"},
        headers=people["reader"],
        content=b"Name\nx\n",
    )
    assert refused.status_code == 403


def test_preview_reports_each_row_and_writes_nothing(people, screws, token):  # noqa: F811
    screw = screws[1]["code"]
    rows = [
        _row(f"{token}-1", class_=screw, length="20,5 mm", material="Steel"),
        _row(f"{token}-1".lower()),
        _row(f"{token} 3"),
        _row(f"{token}-4", name=None),
        _row(f"{token}-5", kind="Drawing"),
        _row(f"{token}-6", class_="No such class"),
        _row(f"{token}-7", class_=screw, length="2 in"),
        _row(f"{token}-8", kind="Assembly", length=5),
        _row(f"AUTO-{token}"),
    ]
    body = _import(people["designer"], rows, create=False).json()
    assert (body["new"], body["updated"], body["unchanged"], body["errors"]) == (2, 0, 0, 7)
    messages = [row["message"] for row in body["rows"]]
    assert messages[0] == "Missing: Thread"
    assert messages[1] == "The same item number as in row 2"
    assert "can only have" in messages[2]
    assert messages[3] == "The name is missing"
    assert "Part or Assembly" in messages[4]
    assert messages[5] == 'There is no class "No such class"'
    assert "is not in mm" in messages[6]
    assert messages[7] == "Left out, since the item has no class: Length"
    assert "reserved" in messages[8]
    assert body["rows"][0]["class_name"] == "Screw"
    with SessionLocal() as db:
        assert not db.scalar(select(Item.id).where(Item.part_number.like(f"%{token}%")))


def test_imported_items_are_in_the_library_for_everybody(people, screws, token):  # noqa: F811
    rows = [
        _row(f"{token}-1", class_=screws[1]["code"], length=20, material="Steel", text="A screw"),
        _row(f"{token}-2", name="Gearbox", kind="Assembly"),
    ]
    created = _import(people["designer"], rows)
    assert created.status_code == 200, created.text
    ids = {row["item_number"]: row["item_id"] for row in created.json()["rows"]}
    assert _values(ids[f"{token}-1"]) == {"length": 20, "material": "Steel"}
    for role in ("reader", "administrator", "designer"):
        found = _library(people[role], token)
        assert set(found) == set(ids), role
        assert found[f"{token}-1"]["revision_id"] is None
        assert found[f"{token}-2"]["item_type"] == "ASSEMBLY"
        for item_id in ids.values():
            assert client.get(f"/api/v1/items/{item_id}", headers=people[role]).status_code == 200
        listed = client.get(
            "/api/v1/items", params={"item_number_regex": token}, headers=people[role]
        ).json()
        assert listed["total"] == 2
    # Unlike a part of the standard library, it stays visible without its class.
    removed = client.delete(
        f"/api/v1/items/{ids[f'{token}-1']}/classification", headers=people["designer"]
    )
    assert removed.status_code == 204
    assert f"{token}-1" in _library(people["reader"], token)
    queue = client.get(
        "/api/v1/classification/suggestions", params={"text": token}, headers=people["designer"]
    ).json()
    assert queue["total"] == 2
    with SessionLocal() as db:
        actions = db.scalars(
            select(AuditLog.action).where(AuditLog.entity_id == uuid.UUID(ids[f"{token}-2"]))
        )
        assert "item.created" in set(actions)


def test_a_known_number_changes_only_what_the_file_has(people, screws, token):  # noqa: F811
    screw = screws[1]["code"]
    first = [_row(f"{token}-1", class_=screw, length=20, material="Steel", text="Old text")]
    item_id = _import(people["designer"], first).json()["rows"][0]["item_id"]
    again = [_row(f"{token}-1", name="Bolt", length=25)]

    body = _import(people["designer"], again).json()
    assert (body["updated"], body["unchanged"]) == (0, 1)
    assert body["rows"][0]["message"] == "Already in Modelryx"

    body = _import(people["designer"], again, create=False, update_existing=True).json()
    assert body["rows"][0]["changes"] == [
        {"label": "Name", "before": "Screw", "after": "Bolt"},
        {"label": "Length", "before": 20, "after": 25},
    ]
    assert _values(item_id)["length"] == 20

    assert _import(people["designer"], again, update_existing=True).json()["updated"] == 1
    assert _values(item_id) == {"length": 25, "material": "Steel"}
    item = client.get(f"/api/v1/items/{item_id}", headers=people["reader"]).json()
    assert (item["name"], item["description"]) == ("Bolt", "Old text")
    # The second time there is nothing left to change.
    body = _import(people["designer"], again, update_existing=True).json()
    assert (body["updated"], body["unchanged"]) == (0, 1)
    wrong = [_row(f"{token}-1", kind="Assembly")]
    body = _import(people["designer"], wrong, update_existing=True).json()
    assert "is a part in Modelryx" in body["rows"][0]["message"]


def test_another_class_keeps_the_values_that_fit(people, screws, token):  # noqa: F811
    fastener, screw = screws
    first = [_row(f"{token}-1", class_=screw["code"], length=20, material="Steel")]
    item_id = _import(people["designer"], first).json()["rows"][0]["item_id"]
    body = _import(
        people["designer"], [_row(f"{token}-1", class_=fastener["code"])], update_existing=True
    ).json()
    assert body["rows"][0]["changes"] == [
        {"label": "Class", "before": "Screw", "after": "Fastener"},
        {"label": "Length", "before": 20, "after": None},
    ]
    assert _values(item_id) == {"material": "Steel"}


def test_classes_are_found_by_name_and_path(people, screws, token):  # noqa: F811
    admin = people["administrator-only"]
    left = _class(admin, f"{token}.L", f"{token} Left")
    right = _class(admin, f"{token}.R", f"{token} Right")
    _class(admin, f"{token}.LP", f"{token} Plate", left["id"])
    _class(admin, f"{token}.RP", f"{token} Plate", right["id"])
    rows = [
        _row(f"{token}-1", class_=f"{token} left"),
        _row(f"{token}-2", class_=f"{token} Plate"),
        _row(f"{token}-3", class_=f"{token} Right > {token} Plate"),
        _row(f"{token}-4"),
    ]
    body = _import(people["designer"], rows, create=False, class_id=left["id"]).json()
    results = [(row["result"], row["class_name"]) for row in body["rows"]]
    assert results[0] == ("new", f"{token} Left")
    assert f"{token}.LP, {token}.RP" in body["rows"][1]["message"]
    assert results[2] == ("new", f"{token} Plate")
    assert results[3] == ("new", f"{token} Left")


def test_standard_parts_are_changed_by_reviewers_only(people, screws, token):  # noqa: F811
    screw = screws[1]
    first = [_row(f"{token}-1", class_=screw["code"], length=20, material="Steel")]
    item_id = _import(people["designer"], first).json()["rows"][0]["item_id"]
    values = {"length": 20, "material": "Steel", "thread": "M6"}
    approved = _put(
        people["administrator"],
        item_id,
        {
            "class_id": screw["id"],
            "attribute_values": values,
            "standard_status": "PREFERRED",
        },
    )
    assert approved.status_code == 200, approved.text
    change = [_row(f"{token}-1", length=30)]
    body = _import(people["designer"], change, update_existing=True).json()
    assert "standard part" in body["rows"][0]["message"]
    assert _values(item_id) == values
    assert _import(people["administrator"], change, update_existing=True).json()["updated"] == 1
    assert _values(item_id) == {**values, "length": 30}


def test_items_of_other_projects_stay_hidden(people, token):  # noqa: F811
    admin = people["administrator"]
    project = client.post(
        "/api/v1/projects", headers=admin, json={"key": token, "name": token}
    ).json()
    rows = [_row(f"{token}-1", name="Secret")]
    denied = _import(people["designer"], rows, project_id=project["id"], columns=PLAIN)
    assert denied.status_code == 404
    created = _import(admin, rows, project_id=project["id"], columns=PLAIN).json()
    with SessionLocal() as db:
        item_id = uuid.UUID(created["rows"][0]["item_id"])
        assert db.scalar(select(ItemProject.project_id).where(ItemProject.item_id == item_id))
    assert _library(people["designer"], token) == {}
    body = _import(people["designer"], rows, False, PLAIN, update_existing=True).json()
    assert body["rows"][0]["message"] == (
        f"Item number {token}-1 is already used for another item"
    )
    assert body["rows"][0]["item_id"] is None


def test_archived_items_are_not_changed(people, token):  # noqa: F811
    rows = [_row(f"{token}-1")]
    item_id = _import(people["designer"], rows, columns=PLAIN).json()["rows"][0]["item_id"]
    deleted = client.delete(f"/api/v1/items/{item_id}", headers=people["administrator"])
    assert deleted.status_code == 204
    body = _import(people["designer"], rows, columns=PLAIN, update_existing=True).json()
    assert "archived" in body["rows"][0]["message"]


def test_missing_numbers_come_from_the_template(people, token):  # noqa: F811
    with SessionLocal() as db:
        selected = list(
            db.scalars(select(ItemNumberTemplate.id).where(ItemNumberTemplate.is_selected))
        )
        db.execute(update(ItemNumberTemplate).values(is_selected=False))
        db.commit()
    try:
        body = _import(people["designer"], [_row(None)], columns=PLAIN, create=False).json()
        assert "no numbering template" in body["rows"][0]["message"]
        with SessionLocal() as db:
            template = ItemNumberTemplate(
                name=token,
                part_pattern=token + "-{sequence:04d}",
                assembly_pattern=token + "-A{sequence:04d}",
                is_selected=True,
            )
            db.add(template)
            db.commit()
        rows = [_row(None), _row(f"{token}-0002"), _row(None), _row(None, kind="ASSEMBLY")]
        body = _import(people["designer"], rows, columns=PLAIN).json()
        numbers = [row["item_number"] for row in body["rows"]]
        assert numbers == [f"{token}-{end}" for end in ("0001", "0002", "0003", "A0001")]
    finally:
        with SessionLocal() as db:
            db.execute(update(ItemNumberTemplate).values(is_selected=False))
            db.execute(
                update(ItemNumberTemplate)
                .where(ItemNumberTemplate.id.in_(selected))
                .values(is_selected=True)
            )
            db.execute(delete(ItemNumberTemplate).where(ItemNumberTemplate.name == token))
            db.commit()


@pytest.mark.parametrize("format_", ["xlsx", "csv"])
def test_an_exported_list_can_be_changed_and_imported(people, screws, token, format_):  # noqa: F811
    class_ = _class(people["administrator-only"], f"{token}.X", f"{token} Exported")
    rows = [
        _row(f"{token}-1", "=1+1", None, class_["code"], None, None, "+ two parts"),
        _row(f"{token}-2", "Gearbox", "Assembly"),
    ]
    _import(people["designer"], rows)
    exported = client.post(
        "/api/v1/search/export",
        headers=people["designer"],
        json={"filters": {"item_number_regex": token}, "format": format_},
    )
    assert exported.status_code == 200, exported.text

    def send(content):
        read = client.post(
            "/api/v1/items/import/read",
            params={"filename": f"Library.{format_}"},
            headers=people["designer"],
            content=content,
        ).json()
        return _import(
            people["designer"],
            read["rows"],
            columns=read["suggested"],
            create=False,
            update_existing=True,
        ).json()

    body = send(exported.content)
    assert [row["result"] for row in body["rows"]] == ["unchanged", "unchanged"], body
    assert body["rows"][0]["class_name"] == f"{token} Exported"


def test_reads_the_apostrophe_of_exported_csv_files():
    table = Table("Parts", [Column("Name")], [["=1+1"], ["'quoted'"], ["O'Neil"]])
    read = read_table(write_table(table, "csv"), "a.csv")
    assert [row[0] for row in read.rows] == ["=1+1", "'quoted'", "O'Neil"]
    assert next(csv.reader(io.StringIO("'=1+1"))) == ["'=1+1"]


def test_line_breaks_of_a_description_are_kept(people, token):  # noqa: F811
    item_id = _item(token)
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(item_id))
        item.description = "First line\nsecond line"
        number = item.part_number
        db.commit()
    rows = [_row(number, name="Socket screw", text="First line second line")]
    body = _import(people["designer"], rows, update_existing=True, columns=PLAIN).json()
    assert body["rows"][0]["result"] == "unchanged"


def test_requests_that_cannot_work_are_refused(people, token):  # noqa: F811
    rows = [_row(f"{token}-1")]
    assert _import(people["reader"], rows, columns=PLAIN).status_code == 403
    unknown = {"item_number": 0, "attribute:nothing_like_it": 1}
    assert _import(people["designer"], rows, columns=unknown).status_code == 422
    assert _import(people["designer"], rows, columns={"description": 6}).status_code == 422
    unknown = str(uuid.uuid4())
    assert _import(people["designer"], rows, columns=PLAIN, class_id=unknown).status_code == 422


def test_thousands_of_items_are_imported_in_one_request(people, screws, token):  # noqa: F811
    screw = screws[1]["code"]
    rows = [
        _row(f"{token}-{index}", class_=screw, length=index, material="Steel")
        for index in range(1, 3001)
    ]
    started = time.monotonic()
    body = _import(people["designer"], rows).json()
    assert body["new"] == 3000
    # About 2 seconds; the limit only catches work that grows with the square of the rows.
    assert time.monotonic() - started < 30
    with SessionLocal() as db:
        count = select(func.count()).select_from(Item).where(Item.part_number.like(f"{token}-%"))
        assert db.scalar(count) == 3000
