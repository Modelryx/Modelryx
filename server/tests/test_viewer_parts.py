"""Ask Modelryx finds the parts of a 3D preview and shows them."""

import uuid

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    BomLine,
    Item,
    ItemProject,
    Project,
    ProjectMember,
    Revision,
    RevisionContentSnapshot,
)
from modelryx.services import viewer_parts
from modelryx.services.preview_links import PreviewStructure
from modelryx.services.viewer_parts import ViewerParts, named_parts
from sqlalchemy import select
from test_ai_feedback import identity
from test_assembly_feature_search import _line, _node
from test_part_data import Assembly, _item, _preview

client = TestClient(app)


def _structure(*items) -> ViewerParts:
    """The parts of a model without a parts list."""
    parts = ViewerParts.__new__(ViewerParts)
    parts._parts = viewer_parts._model_parts(PreviewStructure(list(items)))
    parts._by_line = {}
    return parts


def _named(*names) -> ViewerParts:
    return _structure(
        _item("root", "Machine", node_type="assembly"),
        *(_item(f"p{number}", name, "root") for number, name in enumerate(names)),
    )


def _found(parts: ViewerParts, message: str) -> list[str]:
    return [part.name for part in parts.find(named_parts(message)).parts]


@pytest.mark.parametrize(
    "message, kinds",
    [
        ("Highlight all bearings", [["bearings"]]),
        ("Please show me the lock nuts", [["lock", "nuts"]]),
        ("Isolate bolts, washers and lock nuts", [["bolts"], ["washers"], ["lock", "nuts"]]),
        ("highlight BRK-200", [["brk-200"]]),
        ("Isolate the Lagerböcke", [["lagerböcke"]]),
        ("Highlight 螺栓", [["螺栓"]]),
        ("Isolate", []),
        ("Show me all the parts of this assembly in the 3D view", []),
    ],
)
def test_words_that_name_parts(message, kinds) -> None:
    assert named_parts(message) == kinds


@pytest.mark.parametrize(
    "message, expected",
    [
        ("isolate pins", ["Pin", "Pin-2", "Pin003"]),
        ("isolate pinions", ["Pinion"]),
        ("isolate bolts", ["HexBolt", "Bolt M8x20"]),
        ("isolate m8", ["Bolt M8x20"]),
        ("isolate bolts or pinion", ["HexBolt", "Bolt M8x20", "Pinion"]),
        ("isolate bodies", ["Pump body"]),
        ("isolate bushes", ["Bush"]),
        ("isolate brass", ["Brass ring"]),
        ("isolate BRK-20", ["BRK-20"]),
        # Nothing is called that as a word, so parts of words count.
        ("isolate hous", ["Housing"]),
        ("isolate gears", []),
    ],
)
def test_whole_words_win_over_parts_of_words(message, expected) -> None:
    parts = _named(
        *("Pin", "Pin-2", "Pin003", "Pinion", "HexBolt", "Bolt M8x20", "Pump body", "Bush"),
        *("Brass ring", "BRK-20", "BRK-200", "Housing"),
    )
    assert sorted(_found(parts, message)) == sorted(expected)


def test_only_what_can_be_shown_is_found() -> None:
    parts = _structure(
        _item("root", "Bolt machine", node_type="assembly"),
        _item("unit", "Bolt unit", "root", "assembly"),
        # Shown with the unit that it is in.
        _item("inner", "Bolt inside", "unit"),
        _item("block", "Block", "root"),
        _item("solid", "Bolt solid", "block", "body"),
        _item("cut", "Bolt hole", "block", "feature"),
        _item("joint", "Bolt joint", "root", "joint"),
        _item("copy", "Bolt inside", "joint"),
        _item("origin", "Origin001", "root"),
        {"occurrenceId": "nameless", "parentOccurrenceId": "root"},
        _item("x" * (viewer_parts.MAX_ID + 1), "Bolt with a long ID", "root"),
        "not an item",
    )
    assert [part.id for part in parts.find([["bolt"]]).parts] == ["unit", "solid"]
    assert not parts.find([["origin001"]]).parts


def test_examples_name_different_parts() -> None:
    assert _named("Bolt-1", "Bolt-2", "Base", "Pin001", "Pin002").examples() == [
        "Bolt-1",
        "Base",
        "Pin001",
    ]


@pytest.fixture(scope="module")
def assembly():
    return Assembly()


def _ask(message, item_id, revision_id, *, headers=AUTH, is_assembly=True):
    pointer = {"item_id": str(item_id), "revision_id": str(revision_id)}
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=headers,
        json={
            "message": message,
            "context": {"item": pointer, **({"assembly": pointer} if is_assembly else {})},
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _view(assembly, ids, do="select"):
    return [
        {
            "type": "SET_VIEW",
            "snapshot_id": str(assembly.snapshot),
            "parts": {"ids": ids, "do": do},
        }
    ]


def test_parts_are_found_by_name_and_inside_subassemblies(assembly) -> None:
    body = _ask("Isolate all bolts", assembly.box_item, assembly.box)
    assert body["intent"] == "VIEWER_ISOLATE"
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"], "isolate")
    assert body["answer"] == '3 parts match "bolts": Bolt-1 (2×) and Bolt-2.'
    # All of them are the same item.
    assert [row["item_number"] for row in body["references"]] == [assembly.numbers[assembly.bolt]]


def test_a_subassembly_counts_as_one(assembly) -> None:
    body = _ask("Highlight the shaft unit and bolts", assembly.box_item, assembly.box)
    assert body["actions"] == _view(assembly, ["p4", "p2", "p3"])
    assert body["answer"].startswith('3 parts match "shaft unit" or "bolts"')


def test_parts_are_found_by_what_the_parts_list_knows(assembly) -> None:
    bolts = ["p2", "p3", "p5"]
    number = assembly.numbers[assembly.bolt]
    for name in (number, "screws", "fasteners"):
        body = _ask(f"Highlight {name}", assembly.box_item, assembly.box)
        assert body["actions"] == _view(assembly, bolts), name


def test_parts_outside_the_model_are_named(assembly) -> None:
    number = assembly.numbers[assembly.housing]
    body = _ask(f"Highlight {number}", assembly.box_item, assembly.box)
    assert body["actions"] == _view(assembly, ["occ-1"])
    assert body["answer"].startswith("2 parts match")
    assert "Not in the preview is in the parts list, but not clearly" in body["answer"]
    # The file name of the assembly is part of every key and says nothing about a part.
    body = _ask("Highlight gearbox.sldasm", assembly.box_item, assembly.box)
    assert body["actions"] == []


def test_without_a_match_nothing_changes(assembly) -> None:
    body = _ask("Highlight all bearings", assembly.box_item, assembly.box)
    assert body["intent"] == "VIEWER_HIGHLIGHT"
    assert body["actions"] == [] and body["references"] == []
    assert body["answer"].startswith('I found no part that matches "bearings"')
    # Bolt-2 is like Bolt-1, and what has no 3D part comes last.
    assert body["answer"].endswith(
        "Some parts that are there: Housing, Bolt-1, Shaft unit, Not in the preview."
    )
    # What was found is shown, and the rest is said.
    body = _ask("Highlight bearings and the housing", assembly.box_item, assembly.box)
    assert body["actions"] == _view(assembly, ["occ-1"])
    assert body["answer"].endswith('I found no part that matches "bearings".')


def test_only_so_many_parts_are_sent(assembly, monkeypatch) -> None:
    monkeypatch.setattr("modelryx.assistant.service.MAX_PARTS", 2)
    body = _ask("Highlight bolts", assembly.box_item, assembly.box)
    assert body["actions"] == _view(assembly, ["p2", "p3"])
    assert body["answer"].endswith("The 3D view gets the first 2 of them.")


def test_a_closed_parts_list_leaves_the_names_of_the_model() -> None:
    assembly = Assembly()
    member_id, _, _ = identity("reader")
    outsider = identity("reader")[2]
    with SessionLocal() as db:
        admin = db.get(Revision, assembly.box).created_by
        project = Project(
            key=f"P-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=admin
        )
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=member_id))
        db.add(ItemProject(item_id=assembly.unit_item, project_id=project.id))
        db.commit()
        project_id = project.id
    body = _ask("Highlight bolts", assembly.box_item, assembly.box, headers=outsider)
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"])
    # Item numbers come from the closed list.
    assert body["references"] == []
    number = assembly.numbers[assembly.bolt]
    body = _ask(f"Highlight {number}", assembly.box_item, assembly.box, headers=outsider)
    assert body["actions"] == []
    with SessionLocal() as db:
        db.add(ItemProject(item_id=assembly.box_item, project_id=project_id))
        db.commit()
    pointer = {"item_id": str(assembly.box_item), "revision_id": str(assembly.box)}
    refused = client.post(
        "/api/v1/ai/assistant/messages",
        headers=outsider,
        json={"message": "Highlight bolts", "context": {"item": pointer, "assembly": pointer}},
    )
    assert refused.status_code == 404
    assert "Bolt" not in refused.text


def test_models_without_a_parts_list_and_single_parts() -> None:
    with SessionLocal() as db:
        empty, empty_revision = _node(db, assembly=True)
        part, part_revision = _node(db)
        bare, bare_revision = _node(db)
        for revision, items in (
            (
                empty_revision,
                [
                    _item("root", "Imported", node_type="assembly"),
                    _item("a", "Bearing 6204", "root"),
                    _item("b", "Shaft", "root"),
                ],
            ),
            (
                part_revision,
                [
                    _item("root", "Weldment"),
                    _item("rib", "Rib", "root", "body"),
                    _item("plate", "Plate", "root", "body"),
                ],
            ),
        ):
            snapshot = db.scalar(
                select(RevisionContentSnapshot.id).where(
                    RevisionContentSnapshot.revision_id == revision.id
                )
            )
            _preview(db, revision, snapshot, items)
        db.commit()
        ids = [
            (row.id, revision.id)
            for row, revision in (
                (empty, empty_revision),
                (part, part_revision),
                (bare, bare_revision),
            )
        ]
    assert _ask("Isolate bearings", *ids[0])["actions"][0]["parts"] == {
        "ids": ["a"],
        "do": "isolate",
    }
    assert _ask("Highlight the rib", *ids[1], is_assembly=False)["actions"][0]["parts"] == {
        "ids": ["rib"],
        "do": "select",
    }
    without = _ask("Highlight the rib", *ids[2], is_assembly=False)
    assert without["intent"] == "GUIDANCE"
    assert without["answer"].startswith("This revision has no 3D preview")


def test_modified_components_are_compared_in_their_place() -> None:
    with SessionLocal() as db:
        box, first = _node(db, assembly=True)
        _, second = _node(db, assembly=True, item=box, code="B")
        unit, unit_revision = _node(db, assembly=True)
        _, bolt = _node(db)
        nut, old_nut = _node(db)
        _, new_nut = _node(db, item=nut, code="B")

        def line(parent, child, key, name) -> BomLine:
            row = _line(db, parent, child, 1)
            row.occurrence_key, row.reference_designator = key, name
            return row

        # The same key in the subassembly is another part.
        line(unit_revision, bolt, "1", "Bolt-1")
        line(first, old_nut, "1", "Nut-1")
        line(first, unit_revision, "2", "Unit")
        line(second, new_nut, "1", "Nut-1")
        line(second, unit_revision, "2", "Unit")
        line(second, bolt, "3", "Bolt-2")
        snapshot = db.scalar(
            select(RevisionContentSnapshot.id).where(
                RevisionContentSnapshot.revision_id == second.id
            )
        )
        _preview(
            db,
            second,
            snapshot,
            [
                _item("root", "Box", node_type="assembly"),
                _item("n", "Nut-1", "root"),
                _item("u", "Unit", "root", "assembly"),
                _item("ub", "Bolt-1", "u"),
                _item("b", "Bolt-2", "root"),
            ],
        )
        db.commit()
        item_id, revision_id = box.id, second.id
        assert db.get(Item, item_id).part_type == "ASSEMBLY"
    body = _ask("Highlight modified components", item_id, revision_id)
    assert body["intent"] == "VIEWER_MODIFIED_COMPONENTS"
    assert body["actions"][0]["parts"] == {"ids": ["n", "b"], "do": "select"}
    assert body["answer"] == (
        "2 components were added or changed since assembly revision A: Nut-1 and Bolt-2."
    )
    body = _ask("Isolate the changed components", item_id, revision_id)
    assert body["actions"][0]["parts"]["do"] == "isolate"
