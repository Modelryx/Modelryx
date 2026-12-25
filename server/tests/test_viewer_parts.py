"""Ask Modelryx finds the parts of a 3D preview and shows them."""

import uuid
from datetime import UTC, datetime

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    BomLine,
    EngineeringChange,
    EngineeringChangeRevision,
    Item,
    ItemProject,
    MetadataExtraction,
    Project,
    ProjectMember,
    Revision,
    RevisionContentSnapshot,
)
from modelryx.services import viewer_parts
from modelryx.services.preview_links import PreviewStructure
from modelryx.services.viewer_parts import PartQuery, ViewerParts, named_parts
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
    parts.has_lines = False
    return parts


def _query(*kinds) -> PartQuery:
    return PartQuery(kinds=tuple(map(tuple, kinds)))


def _named(*names) -> ViewerParts:
    return _structure(
        _item("root", "Machine", node_type="assembly"),
        *(_item(f"p{number}", name, "root") for number, name in enumerate(names)),
    )


def _found(parts: ViewerParts, message: str) -> list[str]:
    return [part.name for part in parts.find(_query(*named_parts(message))).parts]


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
    assert [part.id for part in parts.find(_query(["bolt"])).parts] == ["unit", "solid"]
    assert not parts.find(_query(["origin001"])).parts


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


def _step(ids, do="select", selected=False):
    return {"ids": ids, "selected": selected, "do": do}


def _cut(axis, through=None):
    return {"axis": axis, "through": through, "position": None, "move": None, "flip": False}


def _view(assembly, ids=None, do="select", **changes):
    """One change of the 3D view. What is not named stays as it is."""
    return [
        {
            "type": "SET_VIEW",
            "snapshot_id": str(assembly.snapshot),
            "show_all": False,
            "parts": [_step(ids, do)] if ids else [],
            "section": None,
            "explosion": None,
            "color_by": None,
            "look_from": None,
            "fit": False,
            "clashes": None,
            "cad_view": None,
            "pmi": None,
            **changes,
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
        "Some parts that are there: Housing, Bolt-1, Shaft unit, Not in the preview. "
        "The 3D view stays as it is."
    )
    # What was found is shown, and the rest is said.
    body = _ask("Highlight bearings and the housing", assembly.box_item, assembly.box)
    assert body["actions"] == _view(assembly, ["occ-1"])
    assert body["answer"].endswith('I found no part that matches "bearings".')


def test_only_so_many_parts_are_sent(assembly, monkeypatch) -> None:
    monkeypatch.setattr("modelryx.assistant.viewer_answers.MAX_PARTS", 2)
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
    assert _ask("Isolate bearings", *ids[0])["actions"][0]["parts"] == [
        _step(["a"], "isolate")
    ]
    assert _ask("Highlight the rib", *ids[1], is_assembly=False)["actions"][0]["parts"] == [
        _step(["rib"])
    ]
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
    assert body["actions"][0]["parts"] == [_step(["n", "b"])]
    assert body["answer"] == (
        "2 components were added or changed since assembly revision A: Nut-1 and Bolt-2."
    )
    body = _ask("Isolate the changed components", item_id, revision_id)
    assert body["actions"][0]["parts"][0]["do"] == "isolate"


# ------------------------------------------------------------- changes of the view


def _answer(assembly, message, **options):
    return _ask(message, assembly.box_item, assembly.box, **options)


@pytest.mark.parametrize(
    "message, changes, answer",
    [
        (
            "Cut along X",
            {"section": _cut("x")},
            "cut across X through the middle",
        ),
        ("Remove the cut", {"section": "off"}, "without a cut"),
        ("Explode it", {"explosion": 0.5}, "exploded by 50%"),
        ("Put it together", {"explosion": 0.0}, "assembled"),
        ("Color by release state", {"color_by": "release"}, "colored by release state"),
        ("Show the CAD colors", {"color_by": "cad"}, "with the colors of the CAD file"),
        ("Look from the top", {"look_from": "top"}, "seen from the top"),
        ("Fit all", {"fit": True}, "fitted to the window"),
        ("Show everything", {"show_all": True}, "everything visible"),
        (
            "Explode it fully and color by material",
            {"explosion": 1.0, "color_by": "material"},
            "exploded by 100%, colored by material",
        ),
    ],
)
def test_the_view_changes_without_naming_parts(assembly, message, changes, answer) -> None:
    body = _answer(assembly, message)
    assert body["intent"] == "VIEWER_CHANGE"
    assert body["actions"] == _view(assembly, **changes)
    assert body["answer"] == f"3D view: {answer}."


def test_a_cut_goes_through_a_part(assembly) -> None:
    body = _answer(assembly, "Cut through the shaft unit along y")
    through = {"ids": ["p4"], "selected": False}
    assert body["actions"] == _view(assembly, section=_cut("y", through))
    assert body["answer"] == (
        '1 part matches "shaft unit": Shaft unit. 3D view: cut across Y through the part.'
    )
    body = _answer(assembly, "Cut through the gearwheel")
    assert body["actions"] == []
    assert body["answer"].endswith("The 3D view stays as it is.")


def test_several_requests_are_one_step(assembly) -> None:
    body = _answer(assembly, "Highlight the bolts, hide the housing and look from the top")
    assert body["actions"] == _view(
        assembly,
        parts=[_step(["p2", "p3", "p5"]), _step(["occ-1"], "hide")],
        look_from="top",
    )
    assert body["answer"] == (
        '3 parts match "bolts": Bolt-1 (2×) and Bolt-2. They are selected. '
        '1 part matches "housing": Housing. It is hidden. 3D view: seen from the top.'
    )
    # What is not found does not stop the rest.
    body = _answer(assembly, "Isolate the gearwheels and look from the top")
    assert body["actions"] == _view(assembly, look_from="top")
    assert 'I found no part that matches "gearwheels"' in body["answer"]


def test_the_page_knows_what_is_selected(assembly) -> None:
    body = _answer(assembly, "Hide these")
    assert body["actions"] == _view(assembly, parts=[_step([], "hide", selected=True)])


def test_follow_ups_about_the_view_do_not_repeat_the_last_question(assembly) -> None:
    pointer = {"item_id": str(assembly.box_item), "revision_id": str(assembly.box)}
    context = {"item": pointer, "assembly": pointer}

    def ask(message, conversation=None):
        response = client.post(
            "/api/v1/ai/assistant/messages",
            headers=AUTH,
            json={"message": message, "context": context, "conversation_id": conversation},
        )
        assert response.status_code == 201, response.text
        return response.json()

    first = ask("Which released assemblies use this revision?")
    body = ask("Now highlight the parts that are released", first["conversation_id"])
    assert body["intent"] == "VIEWER_CHANGE" and body["follow_up"] is None


# ------------------------------------------------------------------ data about parts


def test_parts_are_found_by_their_state(assembly) -> None:
    body = _answer(assembly, "Which parts are not released?")
    assert body["intent"] == "VIEWER_CHANGE"
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"])
    assert body["answer"] == (
        "3 parts are not released: Bolt-1 (2×) and Bolt-2. "
        "The same is true of the subassembly Shaft unit, "
        "not shown as a whole because the parts inside can differ."
    )
    body = _answer(assembly, "Isolate the released parts")
    assert body["actions"] == _view(assembly, ["occ-1"], "isolate")
    assert "Not in the preview is in the parts list" in body["answer"]
    # As a standard part, the bolt is obsolete.
    body = _answer(assembly, "Hide the obsolete parts")
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"], "hide")
    assert _answer(assembly, "Highlight the obsolete housing")["actions"] == []
    body = _answer(assembly, "Are there superseded parts?")
    assert body["actions"] == []
    assert body["answer"] == (
        "I found no single part that is superseded. The 3D view stays as it is."
    )


def test_parts_are_found_by_material_and_class() -> None:
    assembly = Assembly()
    with SessionLocal() as db:
        for revision_id, material in (
            (assembly.bolt, "Stainless Steel 1.4301"),
            (assembly.housing, "Aluminum 6061"),
            # An assembly is not made of the material that its file names.
            (assembly.unit, "Steel"),
        ):
            db.add(
                MetadataExtraction(
                    revision_id=revision_id,
                    schema_version="1.0",
                    worker_type="test",
                    worker_version="1",
                    source_system="test",
                    status="READY",
                    extracted_at=datetime.now(UTC),
                    metadata_json={},
                    derived_json={},
                    kind="PART",
                    material=material,
                )
            )
        db.commit()
    bolts = ["p2", "p3", "p5"]
    body = _answer(assembly, "Show everything made of steel")
    assert body["actions"] == _view(assembly, bolts)
    assert body["answer"] == '3 parts are made of "steel": Bolt-1 (2×) and Bolt-2.'
    for message in ("Highlight the steel parts", "Highlight the steel bolts"):
        assert _answer(assembly, message)["actions"] == _view(assembly, bolts), message
    for message in ("Highlight parts made of aluminium", "Highlight the aluminum parts"):
        assert _answer(assembly, message)["actions"] == _view(assembly, ["occ-1"]), message
    assert _answer(assembly, "Which parts have no material?")["actions"] == []
    # The housing has no class.
    body = _answer(assembly, "Highlight the parts without a class")
    assert body["actions"] == _view(assembly, ["occ-1"])


def test_materials_in_the_3d_file_do_not_need_a_parts_list() -> None:
    parts = _structure(
        _item("root", "Machine", node_type="assembly"),
        {**_item("a", "Block", "root"), "material": "S235 Steel"},
        _item("b", "Frame", "root"),
        {**_item("b1", "Tube", "b", "body"), "properties": {"material": "Steel"}},
        {**_item("c", "Cover", "root"), "material": "ByLayer"},
    )

    def found(query):
        return [part.id for part in parts.find(query).parts]

    assert found(PartQuery(materials=("steel",))) == ["a", "b1"]
    assert found(PartQuery(no_material=True)) == ["c"]


def test_parts_of_an_engineering_change() -> None:
    assembly = Assembly()
    number = f"ECO-7E57{uuid.uuid4().hex[:12].upper()}"
    with SessionLocal() as db:
        bolt = db.get(Revision, assembly.bolt)
        change = EngineeringChange(
            number=number,
            title="Longer bolts",
            reason="Test",
            priority="NORMAL",
            owner_id=bolt.created_by,
            created_by=bolt.created_by,
        )
        db.add(change)
        db.flush()
        db.add(
            EngineeringChangeRevision(
                change_id=change.id,
                item_id=bolt.part_id,
                after_revision_id=bolt.id,
                impact="Test",
            )
        )
        db.commit()
    for name in (number, number.lower(), number[:14]):
        body = _answer(assembly, f"Show what {name} affects")
        assert body["actions"] == _view(assembly, ["p2", "p3", "p5"]), name
        assert body["answer"] == (
            f'3 parts are in {number} "Longer bolts": Bolt-1 (2×) and Bolt-2.'
        )
    body = _answer(assembly, "Show what ECO-0000FFFF0000FFFF affects")
    assert body["actions"] == []
    assert body["answer"].startswith(
        "I found no engineering change ECO-0000FFFF0000FFFF that you can read."
    )
    # Readers of parts do not read changes.
    body = _answer(assembly, f"Show what {number} affects", headers=identity("reader")[2])
    assert body["actions"] == []
    assert "Longer bolts" not in body["answer"]


def test_a_change_with_a_hidden_item_does_not_exist() -> None:
    assembly = Assembly()
    number = f"ECO-7E58{uuid.uuid4().hex[:12].upper()}"
    member_id, _, _ = identity("designer")
    outsider = identity("designer")[2]
    with SessionLocal() as db:
        bolt = db.get(Revision, assembly.bolt)
        secret, secret_revision = _node(db)
        project = Project(
            key=f"P-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=bolt.created_by
        )
        change = EngineeringChange(
            number=number,
            title="Secret change",
            reason="Test",
            priority="NORMAL",
            owner_id=bolt.created_by,
            created_by=bolt.created_by,
        )
        db.add_all([project, change])
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=member_id))
        db.add(ItemProject(item_id=secret.id, project_id=project.id))
        for revision in (bolt, secret_revision):
            db.add(
                EngineeringChangeRevision(
                    change_id=change.id,
                    item_id=revision.part_id,
                    after_revision_id=revision.id,
                    impact="Test",
                )
            )
        db.commit()
    body = _answer(assembly, f"Show what {number} affects", headers=outsider)
    assert body["actions"] == []
    assert body["answer"].startswith(f"I found no engineering change {number}")


def test_what_cannot_be_told_is_said() -> None:
    with SessionLocal() as db:
        empty, empty_revision = _node(db, assembly=True)
        bare, bare_revision = _node(db, assembly=True)
        part, part_revision = _node(db)
        for revision in (empty_revision, part_revision):
            snapshot = db.scalar(
                select(RevisionContentSnapshot.id).where(
                    RevisionContentSnapshot.revision_id == revision.id
                )
            )
            _preview(
                db,
                revision,
                snapshot,
                [_item("root", "Imported", node_type="assembly"), _item("a", "Shaft", "root")],
            )
        db.commit()
        imported = (empty.id, empty_revision.id)
        without_model = (bare.id, bare_revision.id)
        single = (part.id, part_revision.id)
    body = _ask("Which parts are not released?", *imported)
    assert body["answer"].startswith("This assembly has no parts list in Modelryx")
    assert body["actions"] == []
    body = _ask("Color by material", *without_model)
    assert body["answer"] == "This revision has no 3D preview, so there is no view to change."
    assert body["actions"] == []
    body = _ask("Highlight the obsolete parts", *single, is_assembly=False)
    assert body["actions"] == []


# ---------------------------------------------------------------------- clash check


def test_the_clash_check_is_started_and_its_result_left_to_the_page(assembly) -> None:
    body = _answer(assembly, "Check for clashes")
    assert body["intent"] == "VIEWER_CHANGE"
    assert body["actions"] == _view(assembly, clashes={"first": None, "second": None})
    assert body["answer"] == (
        "The clash check compares all visible parts. It finds parts that take up the same space, "
        "not parts that only touch. The result is shown below."
    )
    body = _answer(assembly, "Does the housing touch the shaft unit?")
    first, second = ({"ids": ids, "selected": False} for ids in (["occ-1"], ["p4"]))
    assert body["actions"] == _view(assembly, clashes={"first": first, "second": second})
    assert "compares them with each other" in body["answer"]
    body = _answer(assembly, "Hide the housing and check this for clashes")
    assert body["actions"] == _view(
        assembly,
        parts=[_step(["occ-1"], "hide")],
        clashes={"first": {"ids": [], "selected": True}, "second": None},
    )


def test_a_clash_check_needs_both_sides(assembly) -> None:
    body = _answer(assembly, "Does the housing overlap the gearwheel?")
    assert body["actions"] == []
    assert 'I found no part that matches "gearwheel"' in body["answer"]
    assert body["answer"].endswith("The 3D view stays as it is.")
