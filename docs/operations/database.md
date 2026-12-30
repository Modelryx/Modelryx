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

## Connection pools

Every Modelryx process keeps its own connection pool, so fixed per-process sizes multiply as you
add API processes and general worker replicas. Instead, you declare a connection budget for the
whole deployment and how many processes share it; each process derives its pool at startup.

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_DATABASE_MAX_CONNECTIONS` | `80` | Connections all API and general worker processes together may hold. Keep it below PostgreSQL's `max_connections` (100 by default) minus reserved slots, leaving room for migrations, backups, `reconcile` and `psql`. |
| `MODELRYX_API_PROCESSES` | `WEB_CONCURRENCY`, else `1` | API processes across all API replicas (uvicorn workers x replicas). |
| `MODELRYX_GENERAL_WORKER_REPLICAS` | `1` | General worker replicas, for example after `docker compose up --scale general-worker=3`. |
| `MODELRYX_DATABASE_POOL_SIZE` | derived | Optional override of persistent connections per process. |
| `MODELRYX_DATABASE_MAX_OVERFLOW` | derived | Optional override of extra connections per process that close when idle. |
| `MODELRYX_DATABASE_POOL_TIMEOUT` | `30` | Seconds a request waits for a free pooled connection before failing. |
| `MODELRYX_DATABASE_POOL_RECYCLE` | `3600` | Seconds before a pooled connection is replaced. |

How the pools are derived:

- **General worker:** one connection per job slot and refresh slot
  (`MODELRYX_GENERAL_WORKER_CONCURRENCY` + `MODELRYX_GENERAL_WORKER_REFRESH_CONCURRENCY`), plus
  one for the save slot and three for the heartbeat, maintenance and the maintenance leader lock, plus 2
  overflow.
- **API:** the budget left after the general workers, split evenly across API processes, between
  4 and 40 connections each (40 is the request thread pool). Half are persistent, half overflow.
- **AI admission:** with `MODELRYX_AI_PROVIDER_LIMITS_ENABLED=true`, each process may open up to 8
  short-lived connections outside the pool (API) or one per slot (general worker, up to 8). They
  are counted in the budget.
- **Tools** (`reconcile`, migrations and checks) use a pool of 2 plus 3 overflow, outside the budget.

With the defaults (one API process, one general worker with 2 job slots and 1 refresh slot) the
API gets 20 + 20 connections, the worker 7 + 2, and the planned peak is 60 of the 80 budget. With
four API processes each gets 4 + 5.

When you set the pool size or overflow explicitly, those values apply to every API and general
worker process, as before this change.

At startup the API and each general worker log one `database_pool` line with their pool, the
planned peak and what the server allows. They log `database_pool_over_budget` when the planned
peak exceeds the budget or the budget exceeds what PostgreSQL allows; the process still starts.
Check a configuration before rolling it out:

```powershell
docker compose run --rm api python -m modelryx.core.db_pool
```

It prints the plan, the server's `max_connections`, reserved and in-use connections, and any
warnings. Add `--offline` to skip the database. When you add API processes or worker replicas,
update `MODELRYX_API_PROCESSES` and `MODELRYX_GENERAL_WORKER_REPLICAS` on every service so each
process sizes its pool for the same total. If you need more connections than PostgreSQL allows,
raise its `max_connections` (and memory) or put PgBouncer in transaction mode in front of it.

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
