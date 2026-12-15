"""Create or list the HNSW vector indexes for an embedding size (AI-09).

Usage:
    python -m modelryx.vector_indexes list
    python -m modelryx.vector_indexes ensure --dimensions 1024

Every embedding size works without its index (searches then scan the rows of that size), so
create the index before or after building an index generation at a new size. 1,536 is
created by the migrations. Indexes are built CONCURRENTLY, so search keeps working.
"""

import argparse
import sys

from sqlalchemy import text

from modelryx.core.db import engine
from modelryx.services.vectors import MAX_DIMENSIONS, index_sql

TABLES = ("ai_documents", "knowledge_chunks")


def existing_indexes(connection) -> list[str]:
    return list(
        connection.execute(
            text(
                "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema() "
                "AND indexname ~ '^ix_(ai_documents|knowledge_chunks)_embedding_[0-9]+_hnsw$' "
                "ORDER BY indexname"
            )
        ).scalars()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m modelryx.vector_indexes")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List the vector indexes by embedding size")
    ensure = commands.add_parser("ensure", help="Create the indexes for one embedding size")
    ensure.add_argument("--dimensions", type=int, required=True)
    args = parser.parse_args(argv)

    if args.command == "list":
        with engine.connect() as connection:
            for name in existing_indexes(connection):
                print(name)
        return 0
    if not 1 <= args.dimensions <= MAX_DIMENSIONS:
        print(f"--dimensions must be between 1 and {MAX_DIMENSIONS}", file=sys.stderr)
        return 2
    # CREATE INDEX CONCURRENTLY cannot run inside a transaction block.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        for table in TABLES:
            connection.execute(text(index_sql(table, args.dimensions)))
            print(f"ix_{table}_embedding_{args.dimensions}_hnsw ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
