from modelryx.core.db import SessionLocal
from modelryx.metadata.array_quality import (
    array_geometry_unverified,
    has_unverified_array_geometry,
    v1_array_geometry_unverified,
)
from part_metadata_samples import from_v1
from sqlalchemy import cast, literal, select
from sqlalchemy.dialects.postgresql import JSONB


def test_the_warning_of_the_document_marks_unverified_geometry() -> None:
    verified = {"suppression_summary": {"unknown_inspected_count": 0, "uninspected_count": 0}}
    unverified = {"status": "unavailable"}
    assert has_unverified_array_geometry(from_v1({"native": {"link_arrays": [unverified]}}))
    assert not has_unverified_array_geometry(from_v1({"native": {"link_arrays": [verified]}}))


def test_unknown_array_activity_is_conservative_for_missing_and_invalid_counts() -> None:
    for array in (
        {"status": "unavailable"},
        {"suppression_summary": {}},
        {"suppression_summary": {"unknown_inspected_count": "0", "uninspected_count": 0}},
        {"suppression_summary": {"unknown_inspected_count": 0, "uninspected_count": 1}},
    ):
        assert v1_array_geometry_unverified({"native": {"link_arrays": [array]}})
    verified = {"suppression_summary": {"unknown_inspected_count": 0, "uninspected_count": 0}}
    assert not v1_array_geometry_unverified({"native": {"link_arrays": [verified]}})


def test_sql_quality_guard_finds_the_same_warning() -> None:
    warned = from_v1({"native": {"link_arrays": [{"status": "unavailable"}]}})
    with SessionLocal() as db:
        for metadata, expected in ((warned, True), (from_v1({}), False), ({}, False)):
            document = cast(literal(metadata, JSONB), JSONB)
            assert db.scalar(select(array_geometry_unverified(document))) is expected
