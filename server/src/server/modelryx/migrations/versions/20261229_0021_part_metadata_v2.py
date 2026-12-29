"""Convert the stored PartMetadata documents from 1.0 to 2.0.

Search columns are filled again from the converted documents. A document that no longer fits its
contract stays as it is, and is converted when its CAD file is processed again.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-29
"""

import logging
from collections.abc import Callable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from modelryx.metadata.derived import build_derived_metadata
from modelryx.metadata.reading import accept_part_metadata
from modelryx.metadata.service import extraction_values

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

BATCH = 50
JSON_COLUMNS = ("metadata_json", "derived_json", "warnings_json")
# The columns as they are at this revision. Later code may fill others too.
VALUE_COLUMNS = (
    "schema_version", "material", "bbox_x_mm", "bbox_y_mm", "bbox_z_mm", "bbox_min_mm",
    "bbox_mid_mm", "bbox_max_mm", "volume_mm3", "surface_area_mm2", "mass_kg", "density_kg_m3",
    "hole_diameter_min_mm", "hole_diameter_max_mm", "drawing_count", "tolerance_count",
    "instance_count", "solid_count", "face_count", "edge_count", "hole_count", "fillet_count",
    "chamfer_count", "extrusion_count", "revolution_count", "pocket_count", "pattern_count",
    "thread_count",
)  # fmt: skip

extractions = sa.table(
    "metadata_extractions",
    sa.column("id"),
    *(sa.column(name, JSONB(none_as_null=True)) for name in JSON_COLUMNS),
    *(sa.column(name) for name in VALUE_COLUMNS),
)
revisions = sa.table(
    "revisions",
    sa.column("id"),
    sa.column("metadata_json", JSONB),
    sa.column("derived_metadata_json", JSONB),
)
staging = sa.table("staging_sessions", sa.column("id"), sa.column("metadata_json", JSONB))


def _is_v1(document: Any) -> bool:
    return (
        isinstance(document, dict)
        and document.get("schema") == "modelryx.part-metadata"
        and document.get("schema_version") == "1.0"
    )


def _v1_in(column: sa.ColumnElement) -> sa.ColumnElement:
    return column.contains({"schema": "modelryx.part-metadata", "schema_version": "1.0"})


def _extraction(row: sa.Row) -> dict[str, Any]:
    metadata = accept_part_metadata(row.metadata_json)
    values = extraction_values(metadata, build_derived_metadata(metadata))
    if values["instance_count"] is None and metadata["identity"]["kind"] == "assembly":
        # 1.0 could report the number of components without listing them.
        values["instance_count"] = row.instance_count
    return {name: values[name] for name in (*JSON_COLUMNS, *VALUE_COLUMNS)}


def _revision(row: sa.Row) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if _is_v1(row.metadata_json):
        values["metadata_json"] = accept_part_metadata(row.metadata_json)
    derived = row.derived_metadata_json
    if isinstance(derived, dict) and _is_v1(derived.get("partMetadata")):
        values["derived_metadata_json"] = {
            **derived,
            "partMetadata": accept_part_metadata(derived["partMetadata"]),
        }
    return values


def _staging(row: sa.Row) -> dict[str, Any]:
    return {"metadata_json": accept_part_metadata(row.metadata_json)}


def _convert(
    table: sa.TableClause,
    columns: Sequence[sa.ColumnElement],
    wanted: sa.ColumnElement,
    convert: Callable[[sa.Row], dict[str, Any]],
) -> None:
    """Go through the table in the order of its ids, a batch at a time."""
    bind = op.get_bind()
    last = None
    converted = kept = 0
    while True:
        query = sa.select(table.c.id, *columns).where(wanted).order_by(table.c.id).limit(BATCH)
        if last is not None:
            query = query.where(table.c.id > last)
        rows = bind.execute(query).all()
        if not rows:
            break
        last = rows[-1].id
        for row in rows:
            try:
                values = convert(row)
            except ValueError as error:
                kept += 1
                logger.warning(
                    "%s %s keeps its old PartMetadata: %s", table.name, row.id, str(error)[:300]
                )
                continue
            bind.execute(sa.update(table).where(table.c.id == row.id).values(**values))
            converted += 1
    if converted or kept:
        logger.info(
            "Converted the PartMetadata of %s %s; %s kept the old form",
            converted, table.name, kept,
        )  # fmt: skip


def upgrade() -> None:
    _convert(
        extractions,
        (extractions.c.metadata_json, extractions.c.instance_count),
        _v1_in(extractions.c.metadata_json),
        _extraction,
    )
    _convert(
        revisions,
        (revisions.c.metadata_json, revisions.c.derived_metadata_json),
        sa.or_(
            _v1_in(revisions.c.metadata_json),
            _v1_in(revisions.c.derived_metadata_json["partMetadata"]),
        ),
        _revision,
    )
    _convert(staging, (staging.c.metadata_json,), _v1_in(staging.c.metadata_json), _staging)


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.select(
            sa.exists().where(
                extractions.c.metadata_json.contains({"schema": "modelryx.part-metadata"}),
                extractions.c.schema_version.like("2.%"),
            )
        )
    ):
        raise RuntimeError(
            "Cannot downgrade below 0021: the stored PartMetadata documents are version 2.0. "
            "Restore a backup taken before the upgrade instead."
        )
