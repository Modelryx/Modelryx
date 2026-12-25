"""BOMs as Excel and CSV files, with quantities that were worked out by hand."""

import csv
import io
import re
import uuid
import zipfile
from xml.etree import ElementTree

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api import bom_export
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    BomViewRevision,
    Item,
    ItemClassification,
    ItemProject,
    MetadataExtraction,
    PartClass,
    Project,
    Revision,
    RevisionContentSnapshot,
    RevisionRelease,
)
from modelryx.services.table_export import Column, Table, write_table
from sqlalchemy import select
from test_ai_feedback import identity
from test_assembly_feature_search import _line, _node

client = TestClient(app)
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _sheets(data: bytes) -> dict[str, list[list]]:
    """The cells of each sheet as Excel sees them: texts as str, numbers as float."""
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        strings = [
            "".join(node.text or "" for node in entry.iter(f"{{{NS['s']}}}t"))
            for entry in ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
        ]
        names = [
            sheet.get("name")
            for sheet in ElementTree.fromstring(book.read("xl/workbook.xml")).iter(
                f"{{{NS['s']}}}sheet"
            )
        ]
        result = {}
        for number, name in enumerate(names, start=1):
            root = ElementTree.fromstring(book.read(f"xl/worksheets/sheet{number}.xml"))
            assert root.find(".//s:f", NS) is None, "no cell is a formula"
            rows = []
            for row in root.iterfind(".//s:row", NS):
                cells: dict[int, object] = {}
                for cell in row.iterfind("s:c", NS):
                    column = 0
                    for letter in re.match("[A-Z]+", cell.get("r"))[0]:
                        column = column * 26 + ord(letter) - 64
                    value = cell.findtext("s:v", None, NS)
                    if value is not None:
                        cells[column] = (
                            strings[int(value)] if cell.get("t") == "s" else float(value)
                        )
                rows.append([cells.get(n) for n in range(1, max(cells, default=0) + 1)])
            result[name] = rows
        return result


def _records(rows: list[list]) -> list[dict]:
    head = rows[0]
    return [dict(zip(head, [*row, *[None] * len(head)], strict=False)) for row in rows[1:]]


class Gearbox:
    """
    Gearbox
      housing A x1, housing B x1, bolt x3 and x1, jig x1 (reference)
      unit x2 (assembly)
        bolt x3, washer x1 (suppressed)
        kit x2 (phantom assembly): bolt x1, nut x4
      motor x1 (purchased assembly): rotor x5
      cover x1 (assembly without a BOM)
    """

    def __init__(self):
        with SessionLocal() as db:
            nodes = {}
            for name, assembly in {
                "box": True, "unit": True, "kit": True, "motor": True, "cover": True,
                "housing": False, "bolt": False, "nut": False, "washer": False, "jig": False,
                "rotor": False,
            }.items():  # fmt: skip
                item, revision = _node(db, assembly=assembly)
                item.name = name
                nodes[name] = (item, revision)
            _, housing_b = _node(db, item=nodes["housing"][0], code="B")
            nodes["housing B"] = (nodes["housing"][0], housing_b)
            counter = iter(range(100))

            def line(parent, child, quantity, suppressed=False, **properties):
                row = _line(db, nodes[parent][1], nodes[child][1], quantity)
                row.occurrence_key = f"{child}:{next(counter)}"
                row.sequence = next(counter)
                row.is_suppressed, row.properties_json = suppressed, properties

            line("box", "housing", 1)
            line("box", "unit", 2)
            line("box", "bolt", 3)
            line("box", "bolt", 1)
            line("box", "motor", 1, bom_structure="PURCHASED")
            line("box", "jig", 1, bom_structure="REFERENCE")
            line("box", "cover", 1)
            line("box", "housing B", 1)
            line("unit", "bolt", 3)
            line("unit", "washer", 1, suppressed=True)
            line("unit", "kit", 2, bom_structure="PHANTOM")
            line("kit", "bolt", 1)
            line("kit", "nut", 4)
            line("motor", "rotor", 5)
            fastener = PartClass(code=f"F-{uuid.uuid4().hex[:12]}", name="Screw")
            db.add(fastener)
            db.flush()
            bolt = nodes["bolt"][0]
            bolt.description = "=1+1"
            db.add(
                ItemClassification(
                    item_id=bolt.id, class_id=fastener.id, standard_status="PREFERRED"
                )
            )
            for name, material, mass in (("bolt", "Steel 8.8", 0.0125), ("housing", "Al", 1.5)):
                known = db.scalar(
                    select(MetadataExtraction).where(
                        MetadataExtraction.revision_id == nodes[name][1].id
                    )
                )
                known.material, known.mass_kg = material, mass
            nodes["housing"][1].lifecycle_state = "RELEASED"
            self.items = {name: item.id for name, (item, _) in nodes.items()}
            self.revisions = {name: revision.id for name, (_, revision) in nodes.items()}
            self.number = nodes["box"][0].part_number
            db.commit()

    def release(self):
        """Releases the box, with the BOM that it has now."""
        with SessionLocal() as db:
            box = db.get(Revision, self.revisions["box"])
            snapshot = db.scalar(
                select(RevisionContentSnapshot).where(
                    RevisionContentSnapshot.revision_id == box.id
                )
            )
            pins = {}
            for revision_id in self.revisions.values():
                view = db.scalar(
                    select(BomViewRevision).where(BomViewRevision.revision_id == revision_id)
                )
                pins[str(revision_id)] = {"bom_view_id": str(view.id) if view else None}
            box.lifecycle_state = "RELEASED"
            db.add(
                RevisionRelease(
                    revision_id=box.id,
                    snapshot_id=snapshot.id,
                    evidence_json={"revisions": pins},
                )
            )
            db.commit()

    def get(self, name="box", *, headers=AUTH, **params):
        return client.get(
            f"/api/v1/items/{self.items[name]}/revisions/{self.revisions[name]}/bom/export",
            headers=headers,
            params=params,
        )

    def sheets(self, name="box", **params):
        response = self.get(name, **params)
        assert response.status_code == 200, response.text
        return _sheets(response.content)


@pytest.fixture
def gearbox():
    return Gearbox()


def test_the_parts_list_has_each_part_once_with_its_total(gearbox) -> None:
    sheets = gearbox.sheets()
    rows = _records(sheets["Parts list"])
    assert {(row["Name"], row["Revision"]): row["Total quantity"] for row in rows} == {
        ("housing", "A"): 1,
        ("housing", "B"): 1,
        # 2 units with 3 of its own and 2 x 1 of the kits, and 3 + 1 at the top.
        ("bolt", "A"): 14,
        ("nut", "A"): 16,
        ("motor", "A"): 1,
        # Nobody knows what is in it, so it must not disappear.
        ("cover", "A"): 1,
    }
    bolt = next(row for row in rows if row["Name"] == "bolt")
    assert bolt == {
        "Item number": bolt["Item number"], "Name": "bolt", "Revision": "A", "State": "Working",
        "Total quantity": 14, "Type": "Part", "BOM structure": "Normal", "Material": "Steel 8.8",
        "Mass per piece (kg)": 0.0125, "Total mass (kg)": 0.175, "Class": "Screw",
        "Standard status": "Preferred", "Description": "=1+1",
    }  # fmt: skip
    # A text, although it looks like a number at its start.
    assert bolt["Item number"].startswith("000-GRAPH-")
    states = {(row["Name"], row["Revision"]): row["State"] for row in rows}
    assert states["housing", "A"] == "Released"
    motor = next(row for row in rows if row["Name"] == "motor")
    assert (motor["Type"], motor["BOM structure"]) == ("Assembly", "Purchased")
    assert motor["Mass per piece (kg)"] is None and motor["Total mass (kg)"] is None


def test_the_structure_agrees_with_the_parts_list(gearbox) -> None:
    rows = _records(gearbox.sheets(contents="structure")["Structure"])
    assert [
        (row["Level"], row["Position"], row["Name"], row["Quantity"], row["Total quantity"])
        for row in rows
    ] == [
        (1, "1", "housing", 1, 1),
        (1, "2", "unit", 2, 2),
        (2, "2.1", "bolt", 5, 10),
        (2, "2.2", "nut", 8, 16),
        (1, "3", "bolt", 4, 4),
        (1, "4", "motor", 1, 1),
        (1, "5", "cover", 1, 1),
        (1, "6", "housing", 1, 1),
    ]
    totals: dict = {}
    for row in rows:
        if row["Name"] != "unit":
            key = row["Name"], row["Revision"]
            totals[key] = totals.get(key, 0) + row["Total quantity"]
    parts = _records(gearbox.sheets()["Parts list"])
    assert totals == {(row["Name"], row["Revision"]): row["Total quantity"] for row in parts}


def test_the_direct_components(gearbox) -> None:
    rows = _records(gearbox.sheets(contents="direct")["Direct components"])
    assert [(row["Name"], row["Quantity"]) for row in rows] == [
        ("housing", 1), ("unit", 2), ("bolt", 4), ("motor", 1), ("cover", 1), ("housing", 1),
    ]  # fmt: skip
    # The components of a phantom assembly take its place.
    rows = _records(gearbox.sheets("unit", contents="direct")["Direct components"])
    assert [(row["Name"], row["Quantity"]) for row in rows] == [("bolt", 5), ("nut", 8)]


def test_the_file_says_what_it_is(gearbox) -> None:
    response = gearbox.get(contents="structure")
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{gearbox.number}_A_structure.xlsx"'
    )
    assert response.headers["cache-control"] == "private, no-store"
    about = dict(_sheets(response.content)["About this file"])
    assert about["Assembly"] == f"{gearbox.number} box"
    assert (about["Revision"], about["Version"]) == ("A", 1)
    assert about["State"] == "In work, can still change"
    assert (about["Lines"], about["Left out"]) == (8, "1 reference, 1 suppressed")
    # Housing B, unit, nut, motor and cover.
    assert about["Parts without a known mass"] == 5
    assert about["Exported by"] == "Local Engineer"
    direct = dict(gearbox.sheets(contents="direct")["About this file"])
    assert direct["Left out"] == "1 reference"


def test_each_export_is_in_the_audit_log(gearbox) -> None:
    gearbox.get(format="csv")
    with SessionLocal() as db:
        entry = db.scalar(
            select(AuditLog).where(AuditLog.entity_id == gearbox.revisions["box"])
        )
        assert (entry.action, entry.entity_type) == ("bom.export", "revision")
        assert entry.details_json == {"contents": "parts", "format": "csv", "lines": 6}


def test_a_csv_file(gearbox) -> None:
    response = gearbox.get(format="csv")
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.content.startswith(b"\xef\xbb\xbfItem number,Name,Revision,State,")
    assert b"\r\n" in response.content
    rows = _records(list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")))))
    bolt = next(row for row in rows if row["Name"] == "bolt")
    assert (bolt["Total quantity"], bolt["Total mass (kg)"]) == ("14", "0.175")
    # It cannot run as a formula.
    assert bolt["Description"] == "'=1+1"


def test_a_release_keeps_its_bom(gearbox) -> None:
    gearbox.release()
    with SessionLocal() as db:
        # Later the unit gets one bolt less.
        unit = db.get(Revision, gearbox.revisions["unit"])
        later = RevisionContentSnapshot(
            revision_id=unit.id, sequence=2, commit_id=uuid.uuid4(), created_by=unit.created_by
        )
        db.add(later)
        db.flush()
        db.add(
            BomViewRevision(
                revision_id=unit.id,
                snapshot_id=later.id,
                sequence=2,
                **_view_columns(db, unit),
            )
        )
        db.commit()
    sheets = gearbox.sheets()
    totals = {row["Name"]: row["Total quantity"] for row in _records(sheets["Parts list"])}
    assert (totals["bolt"], totals["nut"]) == (14, 16)
    about = dict(sheets["About this file"])
    assert about["State"] == "Released, with the BOM that was frozen with the release"


def _view_columns(db, revision) -> dict:
    old = db.scalar(select(BomViewRevision).where(BomViewRevision.revision_id == revision.id))
    skipped = {"id", "revision_id", "snapshot_id", "sequence", "created_at"}
    return {
        column.key: getattr(old, column.key)
        for column in BomViewRevision.__table__.columns
        if column.key not in skipped
    }


def test_an_older_version_only_has_its_direct_components(gearbox) -> None:
    with SessionLocal() as db:
        box = db.get(Revision, gearbox.revisions["box"])
        first = db.scalar(
            select(RevisionContentSnapshot.id).where(
                RevisionContentSnapshot.revision_id == box.id
            )
        )
        db.add(
            RevisionContentSnapshot(
                revision_id=box.id, sequence=2, commit_id=uuid.uuid4(), created_by=box.created_by
            )
        )
        db.commit()
    refused = gearbox.get(snapshot_id=str(first))
    assert refused.status_code == 422 and "direct components" in refused.json()["detail"]
    about = dict(gearbox.sheets(contents="direct", snapshot_id=str(first))["About this file"])
    assert (about["Version"], about["State"]) == (1, "An older version")
    assert dict(gearbox.sheets()["About this file"])["Version"] == 2


def test_who_may_export(gearbox) -> None:
    reader = identity("reader")[2]
    assert gearbox.get(headers=reader).status_code == 200
    assert client.get(gearbox.get().request.url).status_code == 401
    with SessionLocal() as db:
        owner = db.get(Item, gearbox.items["nut"]).created_by
        key = uuid.uuid4().hex[:12].upper()
        project = Project(key=key, name=f"Secret {key}", created_by=owner)
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=gearbox.items["nut"], project_id=project.id))
        db.commit()
    # A list without the nut would look complete.
    refused = gearbox.get(headers=reader)
    assert refused.status_code == 403
    assert refused.json()["detail"] == "A referenced component is not authorized"
    assert gearbox.get("nut", headers=reader).status_code == 404


def test_what_cannot_be_exported(gearbox, monkeypatch) -> None:
    assert gearbox.get("bolt").status_code == 409
    assert gearbox.get(contents="everything").status_code == 422
    assert gearbox.get(format="pdf").status_code == 422
    other = f"/api/v1/items/{gearbox.items['bolt']}/revisions/{gearbox.revisions['box']}/bom/export"
    assert client.get(other, headers=AUTH).status_code == 404
    monkeypatch.setattr(bom_export, "MAX_LINES", 5)
    refused = gearbox.get()
    assert refused.status_code == 422 and "more than 5 lines" in refused.json()["detail"]
    # An assembly without a BOM gives an empty list, which says so.
    assert dict(gearbox.sheets("cover")["About this file"])["Lines"] == 0


def test_texts_stay_what_they_are() -> None:
    texts = [
        "00123", "1E5", "=1+1", "+49", "-", "@x", "http://x.example", "Größe 螺栓", "a\x00b\x07",
    ]  # fmt: skip
    table = Table("T", [Column("A"), Column("B")], [[text, -1.5] for text in texts])
    rows = _sheets(write_table(table, "xlsx"))["T"][1:]
    assert rows == [[text.replace("\x00", "").replace("\x07", ""), -1.5] for text in texts]
    lines = list(csv.reader(io.StringIO(write_table(table, "csv").decode("utf-8-sig"))))[1:]
    assert [line[0] for line in lines] == [
        "00123", "1E5", "'=1+1", "'+49", "'-", "'@x", "http://x.example", "Größe 螺栓", "ab",
    ]  # fmt: skip
    # A number may start with a minus.
    assert {line[1] for line in lines} == {"-1.5"}
