"""Vector comparisons for embeddings of any size (AI-09).

Embedding columns have no fixed size, so every comparison names the size it compares at:
rows of another size are filtered out (``same_size``) and both sides are cast to that size.
This also matches the partial HNSW indexes (``ix_<table>_embedding_<N>_hnsw``), which are
on ``embedding::vector(N)`` for ``vector_dims(embedding) = N``. Sizes above 2,000 compare as
``halfvec``, the largest type pgvector's HNSW index accepts (up to 4,000).
"""

from pgvector.sqlalchemy import HALFVEC, VECTOR
from sqlalchemy import bindparam, cast, func
from sqlalchemy.sql.elements import ColumnElement

MAX_VECTOR_INDEX_DIMENSIONS = 2000
MAX_DIMENSIONS = 4000


def vector_type(dimensions: int):
    if not 1 <= dimensions <= MAX_DIMENSIONS:
        raise ValueError(f"embedding size must be between 1 and {MAX_DIMENSIONS}")
    return VECTOR(dimensions) if dimensions <= MAX_VECTOR_INDEX_DIMENSIONS else HALFVEC(dimensions)


def same_size(column, dimensions: int) -> ColumnElement[bool]:
    return func.vector_dims(column) == dimensions


def sized(column, dimensions: int):
    return cast(column, vector_type(dimensions))


def cosine_distance(column, other, dimensions: int):
    """Cosine distance at one size; ``other`` is another column or a list of floats."""
    if isinstance(other, (list, tuple)):
        other = bindparam(None, list(other), type_=VECTOR(dimensions))
    return sized(column, dimensions).cosine_distance(sized(other, dimensions))


def index_sql(table: str, dimensions: int) -> str:
    """CREATE INDEX statement for one embedding size, the same shape as the 1,536 index."""
    if table not in {"ai_documents", "knowledge_chunks"}:
        raise ValueError("unknown embedding table")
    kind = "vector" if dimensions <= MAX_VECTOR_INDEX_DIMENSIONS else "halfvec"
    vector_type(dimensions)
    return (
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_{table}_embedding_{dimensions}_hnsw "
        f"ON {table} USING hnsw ((embedding::{kind}({dimensions})) {kind}_cosine_ops) "
        f"WHERE vector_dims(embedding) = {dimensions}"
    )
