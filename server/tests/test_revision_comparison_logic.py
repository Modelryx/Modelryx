import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from modelryx.comparison import explanations, service
from modelryx.comparison.models import (
    ComparisonChangeResponse,
    ComparisonDomainResponse,
)
from modelryx.models import ArtifactFile, Revision, RevisionComparison


def _fillet(name: str, radius: int) -> dict:
    return {
        "type": "FILLET",
        "name": name,
        "persistent_id": "shared-id",
        "properties": {"radius_mm": radius},
    }


def test_saved_comparison_returns_recorded_snapshots_without_resolving_latest():
    item_id = uuid.uuid4()
    before = Revision(id=uuid.uuid4(), part_id=item_id, revision_code="A")
    after = Revision(id=uuid.uuid4(), part_id=item_id, revision_code="B")
    saved = RevisionComparison(
        id=uuid.uuid4(),
        item_id=item_id,
        from_revision_id=before.id,
        to_revision_id=after.id,
        status="COMPLETED",
        comparison_engine_version="test",
        metadata_schema_version="test",
        rules_version="test",
        requested_domains_json=[],
        summary_json={},
        created_at=datetime.now(UTC),
    )
    db = Mock()
    db.get.side_effect = lambda _model, revision_id: {before.id: before, after.id: after}[
        revision_id
    ]
    db.scalars.return_value = []
    assert service.comparison_response(db, saved).from_snapshot_id is None

    before_snapshot, after_snapshot = uuid.uuid4(), uuid.uuid4()
    saved.summary_json[service.CONTENT_SNAPSHOTS_KEY] = [str(before_snapshot), str(after_snapshot)]
    result = service.comparison_response(db, saved)
    assert (result.from_snapshot_id, result.to_snapshot_id) == (before_snapshot, after_snapshot)
    assert (result.from_revision_code, result.to_revision_code) == ("A", "B")
    assert service.CONTENT_SNAPSHOTS_KEY not in result.summary


@pytest.mark.parametrize(
    "focus,provider_unavailable,wrong_category",
    [
        (None, False, False),
        (None, True, False),
        ("BOM", False, False),
        ("BOM", False, True),
        ("DRAWING", False, False),
        ("GEOMETRY", False, False),
    ],
)
def test_comparison_only_uses_verified_changes_even_with_provider_output(
    monkeypatch, focus, provider_unavailable, wrong_category
):
    change = ComparisonChangeResponse(
        id=uuid.uuid4(),
        change_key="mass",
        change_type="MODIFIED",
        property_path="mass_kg",
        old_value=1,
        new_value=2,
        unit="kg",
        delta=1,
        percent_change=100,
        significance="MODERATE",
        categories=[],
        confidence=1,
        provenance="EXACT_METADATA",
        metadata={},
    )
    domain = ComparisonDomainResponse(
        id=uuid.uuid4(),
        domain="PHYSICAL_PROPERTIES",
        status="COMPLETED",
        engine_version="test",
        result={},
        result_hash="test",
        change_count=1,
        warnings=[],
        error_detail=None,
        changes=[change],
    )
    bom_change = change.model_copy(
        update={
            "id": uuid.uuid4(),
            "change_key": "bom:bracket",
            "property_path": "bom.bracket",
            "unit": None,
        }
    )
    bom = domain.model_copy(update={"id": uuid.uuid4(), "domain": "BOM", "changes": [bom_change]})
    drawing = domain.model_copy(
        update={
            "id": uuid.uuid4(),
            "domain": "DRAWING",
            "status": "UNSUPPORTED",
            "changes": [],
            "change_count": 0,
            "warnings": ["Drawing extraction unavailable."],
        }
    )
    comparison = RevisionComparison(id=uuid.uuid4(), comparison_engine_version="test")
    monkeypatch.setattr(explanations, "authorize_comparison", Mock())
    monkeypatch.setattr(
        explanations,
        "comparison_response",
        Mock(return_value=SimpleNamespace(domains=[domain, bom, drawing])),
    )
    monkeypatch.setattr(explanations, "_result_hash", Mock(return_value="test"))
    lookup = Mock(side_effect=AssertionError("comparison-only work must skip knowledge retrieval"))
    monkeypatch.setattr(explanations, "_evidence", lookup)
    monkeypatch.setattr(
        explanations, "AiGateway", Mock(return_value=SimpleNamespace(chat_enabled=True))
    )
    monkeypatch.setattr(
        explanations, "user_for_principal", Mock(return_value=SimpleNamespace(id=uuid.uuid4()))
    )
    generate = Mock(
        return_value={
            "summary": "Generated summary",
            "facts": [],
            "cause": {"text": "No cause", "recorded": False, "source_ids": []},
            "advisory": [],
        }
    )
    if provider_unavailable:
        generate.side_effect = HTTPException(503, "Provider unavailable")
    if wrong_category:
        generate.return_value["facts"] = [{"text": "Unrelated mass", "change_keys": ["mass"]}]
    monkeypatch.setattr(explanations, "_ai_output", generate)

    db = Mock()
    db.scalar.return_value = None
    if focus == "GEOMETRY":
        with pytest.raises(HTTPException, match="outside the saved comparison") as rejected:
            explanations.explain_comparison(
                db,
                object(),
                SimpleNamespace(ai_chat_model="test"),
                comparison,
                "QUICK",
                domain=focus,
            )
        assert rejected.value.status_code == 422
        generate.assert_not_called()
        lookup.assert_not_called()
        return

    saved = explanations.explain_comparison(
        db,
        object(),
        SimpleNamespace(ai_chat_model="test"),
        comparison,
        "QUICK",
        comparison_only=focus is None,
        domain=focus,
    )
    saved.id = uuid.uuid4()
    response = explanations.explanation_response(saved)
    assert response.domain == focus
    if focus == "DRAWING":
        assert response.mode == "DETERMINISTIC"
        assert response.domain_status == "UNSUPPORTED"
        assert response.verified_change_keys == []
        assert "Drawing extraction unavailable." in response.warnings
        generate.assert_not_called()
    else:
        expected_mode = "DETERMINISTIC" if provider_unavailable or wrong_category else "AI"
        keys = [bom_change.change_key] if focus else [change.change_key, bom_change.change_key]
        assert response.mode == expected_mode
        assert response.verified_change_keys == keys
        payload = generate.call_args.args[1]
        assert [entry["change_key"] for entry in payload["changes"]] == keys
        assert [row["domain"] for row in payload["domain_states"]] == (
            [focus] if focus else [domain.domain, bom.domain, drawing.domain]
        )
        assert payload["evidence"] == []
        if wrong_category:
            assert all("mass" not in fact.change_keys for fact in response.facts)
            assert any("citation validation" in warning for warning in response.warnings)
    lookup.assert_not_called()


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
