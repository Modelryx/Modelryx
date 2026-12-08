# Writing database migrations

Every change to the SQLAlchemy models that changes the database (a table, column, type,
nullability, default, constraint or index) needs an Alembic migration in the same change.
Operators upgrade with `python -m modelryx.migrate`; see
[database schema creation and upgrades](../operations/database-migrations.md).

## Layout

| Path | Purpose |
| --- | --- |
| `server/src/server/modelryx/migrations/versions/` | Revision scripts, oldest first |
| `server/src/server/modelryx/migrations/env.py` | Alembic environment (reads `MODELRYX_DATABASE_URL`) |
| `server/src/server/modelryx/migrations/baseline.py` | Frozen identity of the `0001` baseline |
| `server/src/server/modelryx/migrate.py` | Operator command: lock, adopt, upgrade, verify |
| `server/alembic.ini` | Configuration for the `alembic` CLI when authoring revisions |

The migrations ship inside the server package, so the Docker image needs no extra files.

## Adding a migration

1. Change the models.
2. Point `MODELRYX_DATABASE_URL` at a development database that is at the current head
   (run `python -m modelryx.migrate` first), then generate a draft from `server/`:

   ```bash
   alembic revision --autogenerate -m "add part finish"
   ```

3. Read and edit the generated file before committing it. Autogenerate is a starting point:
   - it does not detect check-constraint changes, and it cannot tell a rename from a
     drop plus an add, so write those operations by hand;
   - expression indexes (`text(...)` in `models/indexes.py`) need `sa.text(...)` with the same
     SQL the model uses;
   - a new `NOT NULL` column on a populated table needs a server default or a backfill step
     before the constraint is applied;
   - keep data changes (backfills) in the same revision as the schema change that needs them.
4. Implement `downgrade()` where it is safe. Revisions that would destroy data may raise
   instead, as the baseline does; operators roll back by restoring a backup.
5. Run the migration tests against the test database:

   ```bash
   pytest -q tests/test_migrations.py tests/test_database_initialization.py
   ```

`test_migrated_schema_is_identical_to_the_models` compares every column, constraint and index
of a migrated database with one created from the models, so a missing or incomplete migration
fails there and in CI. `python -m modelryx.migrate` performs a similar check after upgrading and
rolls back if the schema does not match.

## Rules

- Never edit a migration after it has been merged; add a new one. In particular, the `0001`
  baseline and `migrations/baseline.py` describe history and must stay as they are.
- Keep the history linear. If two branches each add a revision, rebase one so its
  `down_revision` points at the other (`test_migration_history_is_linear` enforces one head).
- Migrations run in one transaction with the rest of the upgrade. Avoid
  `CREATE INDEX CONCURRENTLY` and other statements that cannot run in a transaction.
- Do not import application models in revision scripts; they describe the current schema,
  not the schema at that revision. Use `op` operations, `sa.table(...)` stubs or SQL.
- The pre-migration `modelryx.upgrade_change_management` command only works while the models
  match the baseline. Its tests are skipped once the first post-baseline revision lands; remove
  the command and those tests at that point.
