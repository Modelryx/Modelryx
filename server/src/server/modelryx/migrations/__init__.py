"""Alembic migration scripts for the Modelryx PostgreSQL schema."""

import re

VERSION_TABLE = "alembic_version"


EXTRA_VECTOR_INDEX = re.compile(r"ix_(?:ai_documents|knowledge_chunks)_embedding_(?!1536_)\d+_hnsw")


def include_name(name: str | None, type_: str, parent_names: dict) -> bool:
    """Leave Alembic's own version table, and vector indexes an administrator created for
    another embedding size (``modelryx.vector_indexes``), out of schema comparisons."""
    if type_ == "index" and name and EXTRA_VECTOR_INDEX.fullmatch(name):
        return False
    return not (type_ == "table" and name == VERSION_TABLE)
