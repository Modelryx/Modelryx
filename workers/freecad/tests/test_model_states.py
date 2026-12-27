"""Which configurations of a document can be chosen, and how a choice is applied."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from model_states import apply_model_state, model_states


class Obj(SimpleNamespace):
    def __init__(self, name, type_id="Part::Box", enums=None, expressions=(), **text):
        enums = enums or {}
        super().__init__(
            Name=name, TypeId=type_id, ExpressionEngine=list(expressions),
            PropertiesList=[*enums, *text], _enums=enums,
            **{key: options[0] for key, options in enums.items()}, **text,
        )

    def getTypeIdOfProperty(self, name):
        return "App::PropertyEnumeration" if name in self._enums else "App::PropertyString"

    def getEnumerationsOfProperty(self, name):
        return self._enums[name]


def document(*objects):
    return SimpleNamespace(
        Objects=list(objects), getObject={obj.Name: obj for obj in objects}.get
    )


SIZES = ["Small", "Large"]


@pytest.mark.parametrize(
    "objects",
    [
        # By name, by the options that FreeCAD's dialog takes from the table, and by the table.
        [Obj("Part", enums={"Configuration": SIZES})],
        [Obj("Part", enums={"Size": SIZES}, expressions=[(".Size.Enum", "T.cells[<<A2:|>>]")])],
        [
            Obj("Part", enums={"Size": SIZES}),
            Obj("T", "Spreadsheet::Sheet", expressions=[
                (".cells.Bind.B1.ZZ1", "tuple(.cells; <<B>> + str(hiddenref(Part.Size) + 2))"),
            ]),
        ],
    ],
)
def test_configurations_are_found(objects):
    doc = document(*objects)
    assert model_states(doc) == (SIZES, "Small")
    assert apply_model_state(doc, "Large") is True
    assert model_states(doc) == (SIZES, "Large")
    assert apply_model_state(doc, "Large") is False


@pytest.mark.parametrize(
    "obj",
    [
        Obj("Hole", enums={"ThreadType": ["None", "ISO"]}),
        Obj("Part", Configuration="free text"),
        Obj("Copy", "App::Link", enums={"Configuration": SIZES}),
        Obj("Part", enums={"Configuration": SIZES}, expressions=[("Configuration", "T.A1")]),
        Obj("Part", enums={"Configuration": ["Same", "Same"]}),
    ],
)
def test_other_properties_are_no_configurations(obj):
    assert model_states(document(obj)) == ([], None)


def test_several_tables_are_combined():
    doc = document(
        Obj("B", enums={"Configuration": ["Steel", "Brass"]}),
        Obj("A", enums={"Configuration": SIZES}),
    )
    names, active = model_states(doc)
    assert names == ["Small / Steel", "Small / Brass", "Large / Steel", "Large / Brass"]
    assert active == "Small / Steel"
    apply_model_state(doc, "Large / Brass")
    assert (doc.getObject("A").Configuration, doc.getObject("B").Configuration) == (
        "Large", "Brass",
    )


def test_too_many_combinations_are_not_offered():
    many = [str(value) for value in range(20)]
    doc = document(*(Obj(name, enums={"Configuration": many}) for name in "AB"))
    assert model_states(doc) == ([], None)


def test_unusable_names_are_left_out():
    doc = document(Obj("Part", enums={"Configuration": ["Good", " padded", "x" * 129, "a\nb"]}))
    assert model_states(doc) == (["Good"], "Good")


def test_unknown_name_lists_the_choices():
    doc = document(Obj("Part", enums={"Configuration": SIZES}))
    with pytest.raises(ValueError, match="no configuration 'large'. It has: Small, Large"):
        apply_model_state(doc, "large")
    with pytest.raises(ValueError, match="no configurations to choose from"):
        apply_model_state(document(Obj("Part")), "Large")
