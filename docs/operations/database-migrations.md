# Database schema creation and upgrades

Modelryx manages its PostgreSQL schema with [Alembic](https://alembic.sqlalchemy.org/)
migrations shipped inside the server package. One command creates the schema for a new
installation and upgrades an existing one:

```bash
python -m modelryx.migrate
```

The command:

- creates the pgvector extension, every table and index, and the default numbering template
  in an empty database;
- applies every migration newer than the database's recorded revision;
- adopts an installation created before migrations existed (see below);
- verifies that the resulting schema matches the application models.

It runs in a single transaction under a PostgreSQL advisory lock. Concurrent runs wait for each
other, and a failed migration or verification rolls back completely, leaving the database as it
was. The command never drops an unrecognized database or resets data.

`python -m modelryx.initialize_database` remains as an alias for existing scripts.

## Docker Compose

The one-shot `initialize-db` service runs `python -m modelryx.migrate`. The API and processing
workers start only after it succeeds, so a normal start both creates and upgrades the schema:

```bash
docker compose up --build -d
```

### Upgrading an existing installation

1. Back up the database and object storage together. Built-in backup and restore are not part
   of this release, so use your own PostgreSQL dump and volume copy, and confirm you can restore
   them before upgrading production data.
2. Stop writers so no request runs against a half-upgraded schema:

   ```bash
   docker compose stop api general-worker
   ```

3. Update the checkout or images, then apply migrations explicitly and read the output:

   ```bash
   docker compose build initialize-db api general-worker
   docker compose run --rm initialize-db
   ```

   The log names the revisions it applied, for example `Database upgraded from 0001 to 0002`.
4. Start the application:

   ```bash
   docker compose up -d
   ```

`/health/ready` returns `503 {"status": "schema_outdated"}` while the database revision differs
from the revision the running server expects. To check without changing anything:

```bash
docker compose run --rm initialize-db python -m modelryx.migrate --check
```

It prints the installed and newest revisions and exits with status 1 when they differ.

Downgrades are not supported. If an upgrade must be undone, restore the backup taken in step 1
and run the previous release.

## Local Python

Use PostgreSQL with pgvector on the database host. The configured role must be able to create
the extension and application tables. Install the worker SDK and server packages, configure
`MODELRYX_DATABASE_URL`, and run from `server/`:

```bash
python -m modelryx.migrate
```

Plain `postgresql://` URLs use the installed psycopg 3 driver.

## Installations created before migrations

Before migrations were added, `initialize_database` created the schema directly and
recorded a fingerprint in the `database_schema` table. The first migration, `0001`, is a baseline
that creates exactly that schema. When `modelryx.migrate` finds such a database with the
baseline fingerprint and table set, it records revision `0001` without touching any data, then
applies later migrations.

A pre-migration database from before engineering change management has an older fingerprint
and is refused. Bring it to the baseline first with a build whose newest revision is still `0001`
(any `main` commit before the AI capacity ledger revision `0002`), which ships the one-off
`upgrade_change_management` command, then upgrade with the current release:

```bash
# With the older build:
docker compose run --rm --no-deps initialize-db python -m modelryx.upgrade_change_management
docker compose run --rm initialize-db
# Then with the current build:
docker compose run --rm initialize-db
```

The command was removed in revision `0002` because it builds tables from the current models,
which only matched the baseline until then.

Any other non-empty database without Alembic's `alembic_version` table is refused unchanged.

## Schema ownership

SQLAlchemy models under `server/src/server/modelryx/models` describe the current schema, and
`modelryx/models/indexes.py` registers its expression, partial, GIN and HNSW indexes. Migrations
under `modelryx/migrations/versions` are the only supported way to change a deployed database.
Developers add a migration with every model change; see
[database migrations](../development/database-migrations.md). Manual database edits are not a
supported schema-management workflow.

## Verification

```bash
docker compose -p modelryx-check --env-file .env.example --profile test run --build --rm test
```

The test profile migrates a separate `modelryx_test` database before pytest.
`tests/test_migrations.py` checks that a migrated database is identical to the models, that
pre-migration installations are adopted with their data, and that failures roll back. CI also
creates a database with the previous commit and upgrades it with the new one
(`scripts/check_migration_upgrade.sh`).
