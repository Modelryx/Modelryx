"""The list of the Library as an Excel or CSV file."""

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api import item_list_export
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, ItemClassification, ItemProject, PartClass, Project
from modelryx.services.table_export import Column, Table, write_table
from sqlalchemy import select
from test_ai_feedback import identity
from test_bom_export import _records, _sheets
from test_engineering_search_api import _phase22_item

client = TestClient(app)
CHANGED = datetime(2026, 12, 24, 22, 30, tzinfo=timezone(timedelta(hours=-5)))


class Shelf:
    """A released bolt, a bracket without a known mass, and an assembly."""

    def __init__(self):
        self.token = uuid.uuid4().hex[:10]
        self.bolt = self.add("1E5", "=Bolt", material="Steel 8.8", mass_kg=0.0125,
                             lifecycle_state="RELEASED", cad_system="Inventor Professional",
                             updated_at=CHANGED)
        self.bracket = self.add("2", "Größe 螺栓", mass_kg=None, material=None)
        self.box = self.add("3", "Box", item_type="ASSEMBLY", material="Steel of a part")
        with SessionLocal() as db:
            screws = PartClass(code=f"F-{uuid.uuid4().hex[:12]}", name="Screw")
            db.add(screws)
            db.flush()
            db.add(ItemClassification(
                item_id=uuid.UUID(self.bolt), class_id=screws.id, standard_status="PREFERRED"
            ))
            db.commit()

    def add(self, number, name, **fields):
        return _phase22_item(name, "For the shelf", {}, part_number=f"{self.token}-{number}",
                             **fields)

    def post(self, *, headers=AUTH, filters=None, **payload):
        pattern = {"item_number_regex": f"^{self.token}-"}
        return client.post(
            "/api/v1/search/export",
            headers=headers,
            json={"filters": {**pattern, **(filters or {})}, **payload},
        )

    def sheets(self, **payload):
        response = self.post(**payload)
        assert response.status_code == 200, response.text
        return _sheets(response.content)

    def names(self, **payload):
        return [row["Name"] for row in _records(self.sheets(**payload)["Library"])]


@pytest.fixture
def shelf():
    return Shelf()


def test_the_columns_of_a_list(shelf) -> None:
    bolt, bracket, box = _records(shelf.sheets()["Library"])
    # Days since 1900, as Excel counts them, for 03:30 UTC of the next day.
    changed = bolt.pop("Last change (UTC)")
    days = (datetime(2026, 12, 25, 3, 30) - datetime(1899, 12, 30)) / timedelta(days=1)
    assert changed == pytest.approx(days)
    assert bolt == {
        "Item number": f"{shelf.token}-1E5",
        "Name": "=Bolt",
        "Type": "Part",
        "Revision": "A",
        "State": "Released",
        "CAD system": "Autodesk Inventor",
        "Item status": "Active",
        "Class": "Screw",
        "Standard status": "Preferred",
        "Material": "Steel 8.8",
        "Mass (kg)": 0.0125,
        "Description": "For the shelf",
    }
    # Unknown is empty, never 0.
    assert (bracket["Name"], bracket["Mass (kg)"], bracket["Class"]) == ("Größe 螺栓", None, None)
    assert (box["Type"], box["Material"]) == ("Assembly", None)


def test_the_list_has_all_pages_in_the_order_of_the_screen(shelf) -> None:
    by_name = [{"field": "name", "direction": "asc"}]
    assert shelf.names(sort=by_name, limit=1, offset=2) == ["=Bolt", "Box", "Größe 螺栓"]
    by_name[0]["direction"] = "desc"
    assert shelf.names(sort=by_name) == ["Größe 螺栓", "Box", "=Bolt"]
    assert shelf.names(filters={"item_types": ["ASSEMBLY"]}) == ["Box"]
    assert shelf.names(filters={"item_types": []}) == []


def test_the_file_says_what_was_searched(shelf) -> None:
    about = dict(shelf.sheets(
        text={"terms": ["shelf"]},
        filters={"item_types": ["PART"], "cad_systems": ["FreeCAD", None], "item_statuses": []},
        sort=[{"field": "cad_system", "direction": "asc"}],
    )["About this file"])
    assert about["Search and filters"].splitlines() == [
        "Text: shelf",
        f"Item number regex: ^{shelf.token}-",
        "Item types: PART",
        "CAD systems: FreeCAD, (blank)",
        "Item statuses: none",
    ]
    assert (about["Order"], about["Items"]) == ("CAD system, ascending", 0)
    about = dict(shelf.sheets()["About this file"])
    assert about["Order"] == "Item number, ascending"
    assert (about["Items"], about["Items without a known mass"]) == (3, 1)
    assert about["Exported by"] == "Local Engineer"


def test_a_csv_list(shelf) -> None:
    response = shelf.post(format="csv")
    today = datetime.now(UTC).date()
    assert response.headers["content-disposition"] == f'attachment; filename="Library_{today}.csv"'
    rows = _records(list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")))))
    assert (rows[0]["Name"], rows[0]["Last change (UTC)"]) == ("'=Bolt", "2026-12-25 03:30")


def test_a_list_only_has_what_its_reader_may_see(shelf) -> None:
    reader = identity("reader")[2]
    assert len(shelf.names(headers=reader)) == 3
    with SessionLocal() as db:
        owner = db.get(Item, uuid.UUID(shelf.box)).created_by
        key = uuid.uuid4().hex[:12].upper()
        project = Project(key=key, name=f"Secret {key}", created_by=owner)
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=uuid.UUID(shelf.box), project_id=project.id))
        db.commit()
    assert shelf.names(headers=reader) == ["=Bolt", "Größe 螺栓"]
    assert shelf.post(headers={}).status_code == 401


def test_a_list_export_is_in_the_audit_log(shelf) -> None:
    request_id = uuid.uuid4().hex
    shelf.post(headers={**AUTH, "X-Request-ID": request_id}, format="csv")
    with SessionLocal() as db:
        entry = db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "item_list.export")
            .order_by(AuditLog.occurred_at.desc())
        ).first()
        assert (entry.entity_type, entry.entity_id) == ("item_list", None)
        assert entry.details_json == {"format": "csv", "lines": 3}


def test_a_list_that_is_too_long(shelf, monkeypatch) -> None:
    monkeypatch.setattr(item_list_export, "MAX_ITEMS", 2)
    refused = shelf.post()
    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "This list has 3 items, and a file can have 2. Filter it more."
    )
    assert len(shelf.names(filters={"item_types": ["PART"]})) == 2


def test_a_moment_is_written_in_utc() -> None:
    table = Table("T", [Column("A")], [[CHANGED]])
    assert write_table(table, "csv").decode("utf-8-sig") == "A\r\n2026-12-25 03:30\r\n"
