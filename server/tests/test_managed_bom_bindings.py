import uuid
from types import SimpleNamespace

from modelryx.services.bom_cycles import unresolved_native_occurrences
from part_metadata_samples import from_v1


def stored(components: list[dict]) -> list[dict]:
    """The components as Modelryx keeps them."""
    metadata = from_v1(
        {
            "identity": {"kind": "assembly"},
            "assembly": {
                "is_assembly": True,
                "components": [{"name": "Part", "quantity": 1, **row} for row in components],
            },
        }
    )
    return metadata["assembly"]["components"]


def test_promoted_and_repeated_native_contexts_match_one_managed_definition_bom():
    root, sub, part, root_view, sub_view = (uuid.uuid4() for _ in range(5))
    views = {root: root_view, sub: sub_view}
    lines = {
        root_view: [
            SimpleNamespace(occurrence_key=key, child_revision_id=child)
            for key, child in (("sub-slot-1", sub), ("sub-slot-2", sub), ("promoted-slot", part))
        ],
        sub_view: [SimpleNamespace(occurrence_key="child-slot", child_revision_id=part)],
    }

    def identity(statement):
        return next(
            value for value in statement.compile().params.values() if isinstance(value, uuid.UUID)
        )

    db = SimpleNamespace(
        scalar=lambda statement: views.get(identity(statement)),
        scalars=lambda statement: lines.get(identity(statement), []),
    )
    components = [
        {"occurrence_id": "native-sub-1", "bom_occurrence_key": "sub-slot-1"},
        {"occurrence_id": "native-sub-2", "bom_occurrence_key": "sub-slot-2"},
        {
            "occurrence_id": "native-child-1",
            "parent_occurrence_id": "native-sub-1",
            "bom_occurrence_key": "child-slot",
        },
        {
            "occurrence_id": "native-child-2",
            "parent_occurrence_id": "native-sub-2",
            "bom_occurrence_key": "child-slot",
        },
        {"occurrence_id": "promoted-wrapper", "is_bom_occurrence": False},
        {
            "occurrence_id": "promoted-child",
            "parent_occurrence_id": "promoted-wrapper",
            "bom_parent_occurrence_id": None,
            "bom_occurrence_key": "promoted-slot",
        },
        {"occurrence_id": "excluded-component", "is_bom_occurrence": False},
    ]
    assert not unresolved_native_occurrences(db, root, stored(components))
    components[3]["bom_occurrence_key"] = "unresolved-slot"
    assert unresolved_native_occurrences(db, root, stored(components))
    components[3]["bom_occurrence_key"] = "child-slot"
    components[-2]["bom_parent_occurrence_id"] = "promoted-wrapper"
    assert unresolved_native_occurrences(db, root, stored(components))


def test_legacy_native_occurrence_contract_remains_supported():
    root, part, view = (uuid.uuid4() for _ in range(3))
    db = SimpleNamespace(
        scalar=lambda statement: view if root in statement.compile().params.values() else None,
        scalars=lambda _: [
            SimpleNamespace(occurrence_key="old-native-key", child_revision_id=part)
        ],
    )
    assert not unresolved_native_occurrences(
        db, root, stored([{"occurrence_id": "old-native-key"}])
    )
    assert unresolved_native_occurrences(db, root, stored([{"occurrence_id": "missing"}]))
    db.scalars = lambda _: [
        SimpleNamespace(occurrence_key="old-native-key", child_revision_id=None)
    ]
    assert unresolved_native_occurrences(
        db, root, stored([{"occurrence_id": "old-native-key"}])
    )


def test_explicit_legacy_aliases_preserve_existing_bom_keys_and_reject_conflicts():
    root, part, other, view = (uuid.uuid4() for _ in range(4))
    lines = [SimpleNamespace(occurrence_key="old-parent::native-key", child_revision_id=part)]
    db = SimpleNamespace(
        scalar=lambda statement: view if root in statement.compile().params.values() else None,
        scalars=lambda _: lines,
    )
    component = {
        "occurrence_id": "native-key",
        "bom_occurrence_key": "stable-slot",
        "bom_occurrence_aliases": ["old-parent::native-key"],
    }
    assert not unresolved_native_occurrences(db, root, stored([component]))
    lines.append(SimpleNamespace(occurrence_key="stable-slot", child_revision_id=other))
    assert unresolved_native_occurrences(db, root, stored([component]))
