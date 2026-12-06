import uuid

from modelryx.comparison import service
from modelryx.models import ArtifactFile, Revision


def _fillet(name: str, radius: int) -> dict:
    return {
        "type": "FILLET",
        "name": name,
        "persistent_id": "shared-id",
        "properties": {"radius_mm": radius},
    }


def _feature_revision(features: dict) -> Revision:
    return Revision(derived_metadata_json={"features": {"source": "history", **features}})


def test_feature_matching_requires_unique_ids_and_preserves_duplicate_rows():
    before = _feature_revision({"items": [_fillet("Edge A", 1), _fillet("Edge B", 2)]})
    after = _feature_revision({"items": [_fillet("Edge B", 4), _fillet("Edge A", 3)]})
    changes, result = service._feature_changes(before, after)
    assert result.modified_count == 2
    assert len({row["change_key"] for row in changes}) == 2
    assert all(row["provenance"] == "MATCH_TYPE_AND_NAME" for row in changes)
    assert all(row["old_value"]["name"] == row["new_value"]["name"] for row in changes)

    duplicate = _fillet("Repeated", 1)
    before = _feature_revision({"items": [duplicate, duplicate]})
    after = _feature_revision({"items": [duplicate]})
    changes, result = service._feature_changes(before, after)
    assert result.removed_count == 1
    assert [row["change_type"] for row in changes] == ["REMOVED"]


def test_cross_item_matching_does_not_treat_native_ids_as_shared_identity():
    before = _feature_revision({"items": [_fillet("Edge A", 1)]})
    after = _feature_revision({"items": [_fillet("Edge B", 2)]})
    before.part_id = uuid.uuid4()
    after.part_id = uuid.uuid4()
    changes, _ = service._feature_changes(before, after)
    assert changes[0]["provenance"] == "MATCH_TYPE_ONLY"

    occurrence = {
        "occurrence_key": "part:1",
        "hierarchy_path": "part:1",
        "component_item_id": "component-a",
        "component_revision_id": "revision-a",
        "properties": {"occurrence_ids": ["1"]},
    }
    revised = {**occurrence, "component_item_id": "component-b"}
    changes, result = service._bom_changes([occurrence], [revised], same_item=False)
    assert result.replaced_count == 0
    assert [change["change_type"] for change in changes] == ["REMOVED", "ADDED"]


def test_feature_missing_extraction_falls_back_to_shared_summary():
    before = _feature_revision(
        {"items": [_fillet("Edge A", 1)], "summary": {"fillet_count": 1, "hole_count": 0}}
    )
    after = _feature_revision({"summary": {"fillet_count": 2}})
    changes, result = service._feature_changes(before, after)
    assert result.comparison_level == "SUMMARY"
    assert [row["property_path"] for row in changes] == ["features.summary.fillet_count"]
    assert changes[0]["delta"] == 1
    assert not service._metadata_changes(before, after, "METADATA")

    assert service._feature_changes(before, Revision())[1].comparison_level == "UNAVAILABLE"
    changes, result = service._feature_changes(before, _feature_revision({"items": []}))
    assert result.comparison_level == "INDIVIDUAL"
    assert [row["change_type"] for row in changes] == ["REMOVED"]


def test_drawing_missing_extraction_keeps_the_file_comparison(monkeypatch):
    before = Revision(
        id=uuid.uuid4(),
        derived_metadata_json={
            "drawings": [
                {
                    "stable_id": "Vendor Drawing",
                    "filename": "drawing.pdf",
                    "worker_contract_version": "v1",
                    "sections": [{"stable_id": "note", "text": "Deburr edges"}],
                    "entities": [{"stable_id": "diameter", "type": "DIMENSION", "value": 10}],
                }
            ]
        },
    )
    after = Revision(id=uuid.uuid4(), derived_metadata_json={})
    artifacts = {
        revision.id: [
            ArtifactFile(
                id=uuid.uuid4(),
                kind="DRAWING",
                original_filename="drawing.pdf",
                mime_type="application/pdf",
                sha256=sha256 * 64,
            )
        ]
        for revision, sha256 in ((before, "a"), (after, "b"))
    }
    monkeypatch.setattr(service, "_artifacts", lambda _db, revision_id: artifacts[revision_id])
    changes, result = service._drawing_changes(None, before, after)
    assert result.comparison_level == "FILE"
    assert result.matched_drawing_count == 1
    assert not result.capabilities["text"]
    assert not result.capabilities["structured"]
    assert result.text_change_count == result.structured_change_count == 0
    assert [row["change_type"] for row in changes] == ["MODIFIED"]
    assert changes[0]["property_path"].endswith(".sha256")
    assert not service._metadata_changes(before, after, "METADATA")

    after.derived_metadata_json = {
        "drawings": [
            {
                "stable_id": "Vendor Drawing",
                "filename": "drawing.pdf",
                "worker_contract_version": "v1",
                "sections": [],
                "entities": [],
            }
        ]
    }
    changes, result = service._drawing_changes(None, before, after)
    assert result.comparison_level == "STRUCTURED"
    assert result.text_change_count == result.structured_change_count == 1
    assert [row["change_type"] for row in changes].count("REMOVED") == 2


def test_bom_matching_prefers_native_ids_to_swapped_reference_labels():
    def occurrence(key: str, label: str, native_id: str) -> dict:
        return {
            "occurrence_key": key,
            "hierarchy_path": key,
            "reference_designator": label,
            "component_item_id": "component",
            "component_revision_id": "revision",
            "properties": {"occurrence_ids": [native_id]},
        }

    before = [occurrence("old/a", "L", "a"), occurrence("old/b", "R", "b")]
    after = [occurrence("new/a", "R", "a"), occurrence("new/b", "L", "b")]
    _, result = service._bom_changes(before, after)
    assert [(row.from_occurrence_key, row.to_occurrence_key) for row in result.matches] == [
        ("old/a", "new/a"),
        ("old/b", "new/b"),
    ]
    assert [row.method for row in result.matches] == ["NATIVE_OCCURRENCE_IDS"] * 2
