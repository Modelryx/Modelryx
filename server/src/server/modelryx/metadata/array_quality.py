"""Guard for measurements that may include suppressed elements of an array."""

from typing import Any

from sqlalchemy import func, literal
from sqlalchemy.dialects.postgresql import JSONB

ARRAY_GEOMETRY_CODE = "ARRAY_GEOMETRY_UNVERIFIED"
ARRAY_GEOMETRY_WARNING = (
    "Array geometry or element activity is unverified; combined measurements, mass and array "
    "quantities may include suppressed or uninspected elements."
)
_DIAGNOSTICS = {
    "LINK_ARRAY_ELEMENT_ACTIVITY_UNKNOWN", "LINK_ARRAY_EVIDENCE_TRUNCATED",
    "LINK_ARRAY_EXTRACTION_FAILED", "LINK_ARRAY_SUPPRESSED_GEOMETRY_UNVERIFIED",
}  # fmt: skip


def has_unverified_array_geometry(metadata: dict[str, Any]) -> bool:
    """Whether the document carries the warning ARRAY_GEOMETRY_UNVERIFIED."""
    quality = metadata.get("quality")
    warnings = quality.get("warnings") if isinstance(quality, dict) else None
    return isinstance(warnings, list) and any(
        isinstance(row, dict) and row.get("code") == ARRAY_GEOMETRY_CODE for row in warnings
    )


def array_geometry_unverified(metadata_column):
    """The same as a PostgreSQL predicate."""
    evidence = {"quality": {"warnings": [{"code": ARRAY_GEOMETRY_CODE}]}}
    return func.coalesce(metadata_column.contains(literal(evidence, JSONB)), False)


def v1_array_geometry_unverified(metadata: dict[str, Any]) -> bool:
    """Read the diagnostics and the array evidence that 1.0 kept in its native data."""
    native = metadata.get("native")
    if not isinstance(native, dict):
        return False
    diagnostics = native.get("extraction_diagnostics")
    if isinstance(diagnostics, list) and any(
        isinstance(issue, dict) and issue.get("code") in _DIAGNOSTICS for issue in diagnostics
    ):
        return True
    arrays = native.get("link_arrays")
    if not isinstance(arrays, list):
        return False
    for array in arrays:
        if (
            not isinstance(array, dict)
            or array.get("status") == "unavailable"
            or array.get("truncated")
        ):
            return True
        summary = array.get("suppression_summary")
        if not isinstance(summary, dict) or any(
            isinstance(summary.get(name), bool)
            or not isinstance(summary.get(name), (int, float))
            or summary[name] != 0
            for name in ("unknown_inspected_count", "uninspected_count")
        ):
            return True
    return False
