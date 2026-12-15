"""Embeddings of any dimension (AI-09).

``ai_documents.embedding`` and ``knowledge_chunks.embedding`` were ``vector(1536)``, which
tied every installation to one model size. They become plain ``vector`` columns, so each
embedding space keeps the size its model produces (every query already filters to one space).

An HNSW index needs a fixed size, so the two indexes become partial expression indexes for
1,536 dimensions, the size every existing vector has. Installations that move to another size
create the matching index with ``python -m modelryx.vector_indexes ensure --dimensions N``.

Downgrade clears vectors whose size is not 1,536 (they cannot be stored in the old columns;
reindexing restores them from the configured provider) and restores the old indexes.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("ai_documents", "knowledge_chunks")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_embedding_hnsw")
        op.execute(f"ALTER TABLE {table} ALTER COLUMN embedding TYPE vector")
        op.execute(
            f"CREATE INDEX ix_{table}_embedding_1536_hnsw ON {table} "
            "USING hnsw ((embedding::vector(1536)) vector_cosine_ops) "
            "WHERE vector_dims(embedding) = 1536"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_embedding_1536_hnsw")
        op.execute(
            f"UPDATE {table} SET embedding = NULL "
            "WHERE embedding IS NOT NULL AND vector_dims(embedding) <> 1536"
        )
        op.execute(f"ALTER TABLE {table} ALTER COLUMN embedding TYPE vector(1536)")
        op.execute(
            f"CREATE INDEX ix_{table}_embedding_hnsw ON {table} "
            "USING hnsw (embedding vector_cosine_ops)"
        )
