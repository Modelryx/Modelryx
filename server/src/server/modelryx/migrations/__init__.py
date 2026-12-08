"""Alembic migration scripts for the Modelryx PostgreSQL schema."""

VERSION_TABLE = "alembic_version"


def include_name(name: str | None, type_: str, parent_names: dict) -> bool:
    """Leave Alembic's own version table out of schema comparisons."""
    return not (type_ == "table" and name == VERSION_TABLE)
