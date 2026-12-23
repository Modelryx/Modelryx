"""Links between the lines of a parts list and the parts of a 3D preview."""

from types import SimpleNamespace

from modelryx.services.preview_links import PreviewLinks, link_preview


def line(line_id, key="", name=None, source=None, children=()):
    return SimpleNamespace(
        id=line_id,
        occurrence_key=key or line_id,
        source_reference=source,
        reference_designator=name,
        children=list(children),
    )


def item(preview_id, name=None, parent=None, node_type="part", **more):
    return {
        "occurrenceId": preview_id,
        "name": name,
        "nodeType": node_type,
        **({"parentOccurrenceId": parent} if parent else {}),
        **more,
    }


def test_a_solidworks_id_is_found_behind_the_name_of_the_parent_file() -> None:
    links = link_preview(
        [
            line("sides", "car.sldasm::occurrence-23", "car_sides-2", "car_sides.sldprt"),
            line("roof", "car.sldasm::occurrence-9e", "car_roof-1", "car_roof.sldprt"),
        ],
        [
            item("root", "car", node_type="assembly"),
            item("occurrence-9e", "car_roof-1", "root"),
            item("occurrence-23", "car_sides-2", "root"),
        ],
    )
    assert links == PreviewLinks({"sides": "occurrence-23", "roof": "occurrence-9e"})


def test_a_freecad_part_is_linked_by_its_label() -> None:
    """The structure of a real assembly: joints repeat the part that they hold."""
    links = link_preview(
        [
            line("plate", "a.FCStd::Mounting_Plate.LinkedObject", "Plate-1"),
            line("one", "a.FCStd::Spacer.LinkedObject", "SPACER-1"),
            line("two", "a.FCStd::Spacer001.LinkedObject", "SPACER-2"),
        ],
        [
            item("doc", "A", node_type="assembly"),
            item("asm", "Assembly", "doc", "assembly"),
            item("joints", "Joints", "asm", "assembly"),
            item("grounded", "GroundedJoint", "joints", "joint"),
            item("again", "Plate-1", "grounded"),
            item("p", "Plate-1", "asm"),
            item("s1", "SPACER-1", "asm"),
            item("s2", "SPACER-2", "asm"),
            item("feature", "SPACER-1", "p", "feature"),
        ],
    )
    assert links.matches == {"plate": "p", "one": "s1", "two": "s2"}
    assert links.by_name == ["plate", "one", "two"]
    assert links.ambiguous == links.unmapped == []


def test_names_that_do_not_tell_parts_apart_are_not_used() -> None:
    items = [
        item("root", "Asm", node_type="assembly"),
        item("1", "Bolt", "root"),
        item("2", "Bolt", "root"),
        item("3", "Nut", "root"),
    ]
    one_line = link_preview([line("bolt", name="Bolt"), line("nut", name="Nut")], items)
    assert one_line.matches == {"nut": "3"}
    assert one_line.ambiguous == ["bolt"]
    two_lines = link_preview([line("a", name="Nut"), line("b", name="Nut")], items)
    assert two_lines.matches == {}
    assert two_lines.ambiguous == ["a", "b"]


def test_an_id_counts_more_than_a_name() -> None:
    links = link_preview(
        [line("a", "asm::x1", "Bolt"), line("b", "asm::gone", "Bolt-2")],
        [item("x1", "Bolt-2"), item("x2", "Bolt"), item("x3", "Bolt-2")],
    )
    # x1 belongs to the first line already, so its name does not stand in the way.
    assert links.matches == {"a": "x1", "b": "x3"}
    assert links.by_name == ["b"]


def test_a_part_inside_another_component_is_at_another_place() -> None:
    items = [
        item("root", "Gearbox", node_type="assembly"),
        item("sub", "Shaft unit", "root", "assembly"),
        item("inner", "Bolt-1", "sub"),
        item("outer", "Bolt-1", "root"),
    ]
    inner = line("inner line", name="Bolt-1")
    links = link_preview(
        [line("bolt", name="Bolt-1"), line("unit", name="Shaft unit", children=[inner])], items
    )
    assert links.matches == {"bolt": "outer", "unit": "sub", "inner line": "inner"}
    # Without a part of its own, the outer line must not take the inner bolt.
    links = link_preview(
        [line("bolt", name="Bolt-1"), line("unit", name="Shaft unit")], items[:-1]
    )
    assert links.matches == {"unit": "sub"}
    assert links.unmapped == ["bolt"]


def test_lines_below_a_missing_subassembly_are_not_linked() -> None:
    links = link_preview(
        [line("unit", name="Unit", children=[line("bolt", name="Bolt-1")])],
        [item("root", "Asm", node_type="assembly"), item("b", "Bolt-1", "root")],
    )
    assert links.matches == {}
    assert links.unmapped == ["unit", "bolt"]


def test_the_assembly_is_not_one_of_its_own_parts() -> None:
    links = link_preview(
        [line("a", name="Pump")],
        [item("root", "Pump", node_type="assembly"), item("p", "Pump", "root")],
    )
    assert links.matches == {"a": "p"}
    # A preview of one shape has nothing but this shape.
    assert link_preview([line("a", name="Pump")], [item("p", "Pump")]).matches == {"a": "p"}


def test_previews_without_names_or_with_broken_structure_give_no_links() -> None:
    lines = [line("a", "p.asm::PTU_PART", "PTU_PART"), line("b", "p.asm::PTU_PART [2]", None)]
    unnamed = [{"occurrenceId": "root"}, {"occurrenceId": "root/1", "parentOccurrenceId": "root"}]
    assert link_preview(lines, unnamed).unmapped == ["a", "b"]
    for broken in (None, {}, [None, 3, {"name": "PTU_PART"}, {"occurrenceId": 7}]):
        assert link_preview(lines, broken).unmapped == ["a", "b"]
    loop = [item("x", "PTU_PART", "y"), item("y", "Other", "x")]
    assert link_preview(lines, loop).matches == {"a": "x"}
    twice = [item("x", "PTU_PART"), item("x", "PTU_PART")]
    assert link_preview(lines, twice).ambiguous == ["a"]
