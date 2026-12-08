# Database reference

Compose uses PostgreSQL **17** with pgvector. SQLAlchemy models under
`server/src/server/modelryx/models` are authoritative for tables, indexes and constraints.
This document does not duplicate SQL definitions that can drift from those models.

## Schema creation and upgrades

`python -m modelryx.migrate` creates the schema in an empty database and applies Alembic
migrations to an existing one, then verifies the result against the models. It refuses an
unrecognized database and never drops or resets data. See
[database schema creation and upgrades](database-migrations.md) for the upgrade procedure and
[writing database migrations](../development/database-migrations.md) before changing models.

The Compose service is `db`, application database/user are `modelryx`, and the connection setting
is `MODELRYX_DATABASE_URL`. Compose uses `POSTGRES_PASSWORD` for the database and URL interpolation.
Host Python uses the mapped localhost port, not container hostname `db`.

```powershell
docker compose exec db psql -U modelryx -d modelryx
```

Use PostgreSQL inspection (`\dt`, `\d`) or SQLAlchemy metadata for current definitions. Do not
create tables from old copied DDL. Keep real connection strings in ignored environment files.

## Domain boundaries

- Users/roles identify authenticated principals. Usernames are external subjects; password hashes
  use PBKDF2-SHA256, with lockout/authentication-version state.
- Items identify engineering records; revisions carry lifecycle/configuration state. Immutable
  content snapshots bind authoritative/derived artifacts to content history.
- Artifacts/files/revision relations retain hashes, storage keys, byte counts and generator lineage.
  File bytes live outside PostgreSQL.
- Managed BOM views/lines retain child revision identity, occurrences, quantities and placement.
  Native CAD component evidence does not automatically create managed relationships.
- Processing jobs/heartbeats track orchestration. Independent HTTP workers have separate job
  journals and no Modelryx database access.
- Checkouts, approvals, audit, validation, search and optional AI/index records have their own
  mapped entities; use the models/OpenAPI schemas for exact fields.

Application storage uses `LocalStorageProvider`, with metadata in PostgreSQL and files in
`object-data`. Back up and restore both together; see [backup and restore](backup-and-restore.md).
The optional S3 helper is not a selectable application storage backend.

## Tests

The test database is `modelryx_test`. Tests require test mode and reject the application database.
Test Compose reset services intentionally reset their isolated schema. Use a separate project as
shown in [testing](../development/testing.md). Migration tests and the CI upgrade job cover
upgrades from the previous commit; qualify production upgrades on a restored copy as well.
