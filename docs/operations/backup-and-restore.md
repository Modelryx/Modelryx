# Backup and restore

A Modelryx installation keeps its state in two Compose volumes that only make sense together:
`postgres-data` holds metadata (items, revisions, file records with their SHA-256 hashes, audit
history) and `object-data` holds the files those records point to. A database restored without
the matching files, or the other way round, produces records whose downloads and previews fail.

[`scripts/modelryx_backup.py`](../../scripts/modelryx_backup.py) captures and restores both as one
backup. It needs Python 3.11+ on the host and `docker compose`, and runs from the repository
checkout that holds the stack's `compose.yaml` and `.env`.

## What a backup contains

```text
backups/modelryx-backup-20261208T164707Z/
  manifest.json      format version, time, schema revision, row count per table,
                     size and SHA-256 of both archives, number of stored files
  database.dump      pg_dump custom format of the modelryx database
  objects.tar.gz     the object-data volume (without host-local scratch in .work and .previews)
```

It does not contain `.env`. Keep `.env` (or at least `POSTGRES_PASSWORD`,
`MODELRYX_JWT_SECRET`, `MODELRYX_INTERNAL_WORKER_KEY` and the bootstrap administrator settings)
in your secret store. A restore works with new secrets too: the database password is set by the
new stack, users sign in again after a JWT secret change, and workers need the new worker key.

STEP and external worker job volumes are not backed up. They only hold in-flight conversion jobs.
Processing jobs that were running at backup time are restored as they were; the general worker's
usual abandoned-job recovery re-queues or fails them, as after any worker restart.

A backup holds every user's data and password hashes. The script creates it readable by the
current user only; store and copy it with the same care as the database.

## Take a backup

```powershell
python scripts/modelryx_backup.py backup
python scripts/modelryx_backup.py backup --output-dir D:\modelryx-backups
```

The script stops `api` and `general-worker` (whichever are running), takes `pg_dump` and archives
the object volume, then starts them again. That quiesced window is what makes the two parts agree:
nothing can commit a file record or write a file while either part is being captured. The window
lasts for the dump and the archive, so it grows with the data; the manifest records how long it
was (`quiesced_seconds`). Plan backups for a time when a short API outage is acceptable; clients
see connection errors during the window. A stack that is fully stopped can be
backed up too: the script starts `db` for the dump and stops it afterwards.

Pass `--project-name` before the command when the stack uses a Compose project name other than
the one Compose resolves from `.env`, for example
`python scripts/modelryx_backup.py --project-name modelryx-clone-test backup`.

Copy finished backups off the host. A backup in `backups/` on the same disk does not survive the
loss of that disk.

## Restore

A restore goes only into an **empty** stack: no tables in the database and no files in the object
volume. The script checks this and refuses otherwise; it never drops or overwrites data. For a
real recovery on a new host:

1. Check out the Modelryx release you run (or a newer one) and put its `.env` in place.
2. Make sure the stack has never been started there, or that its volumes are new. On an existing
   host whose data you are replacing, remove the old volumes yourself after confirming you no
   longer need them (`docker compose down -v` deletes **both** volumes).
3. Restore:

   ```powershell
   python scripts/modelryx_backup.py restore backups\modelryx-backup-20261208T164707Z
   ```

   The script checks both archives against the manifest before changing anything, starts only
   `db`, restores the database in a single transaction, compares every table's row count with the
   manifest, and then unpacks the object archive with the application's file ownership.
4. Start the stack: `docker compose up -d`. As on every start, `initialize-db` runs
   `python -m modelryx.migrate`, so a backup taken on an older release, including one from before
   migrations existed, is upgraded to the current schema. See
   [database schema creation and upgrades](database-migrations.md).
5. Verify the running stack:

   ```powershell
   python scripts/modelryx_backup.py verify
   ```

`verify` runs `python -m modelryx.services.restore_check` in the API container. It checks that
every verified file record has its object with the recorded size and SHA-256, that
`/health/ready` passes, and then, for a sample of recent records (`--sample`, default 20), that
source and derived files download with their recorded hash, that revision previews are served
with the stored GLB and preview metadata, and that item history is readable. It authenticates as
an existing administrator with a token signed by the container's own JWT secret, so it needs no
password; the downloads it makes appear in the audit log. It prints a JSON report and exits with
status 1 when any check fails. Hashing every stored object reads all of `object-data`, so `verify`
takes longer as the data grows.

## Restore drill

A backup is only known to work once it has been restored. `drill` does that without touching the
live stack:

```powershell
python scripts/modelryx_backup.py drill                      # take a backup, then drill it
python scripts/modelryx_backup.py drill --backup backups\modelryx-backup-20261208T164707Z
```

It restores into a separate Compose project, `modelryx-restore-drill`, that publishes no host ports
and so runs beside the live stack, starts its API (which applies migrations), runs the same checks
as `verify`, and deletes the drill project and its volumes. The report is printed and saved next
to the backup as `restore-drill-<time>.json`. Use `--keep` to leave the drill stack running for
inspection, and remove it afterwards with
`docker compose -p modelryx-restore-drill down -v`. The first drill builds images for the drill
project, so it takes longer than later ones.

Run a drill after the first backup on a new installation, after upgrades, and on a regular
schedule. It needs enough free disk for a second copy of the data.

## Installations using S3

When files are kept in a bucket ([object-storage.md](object-storage.md)), this script refuses to run
`backup` and `restore`. It cannot stop the bucket from changing while it dumps PostgreSQL, and it
cannot restore a bucket. Protect an S3 installation this way instead:

- Enable **bucket versioning** and a lifecycle rule that keeps noncurrent versions for at least
  your recovery window. Uploaded objects are never overwritten in place, so versions mainly
  protect against deletes.
- Replicate the bucket to another region or account, or copy it on a schedule, so the backup does
  not share the bucket's failure domain or credentials.
- Take PostgreSQL backups (`pg_dump -Fc`, or your provider's point-in-time recovery) **after**
  noting the time, so every object the database names already existed when it was taken.
- After restoring PostgreSQL, restore object versions from that time if needed, then run
  `python -m modelryx.services.restore_check` in the API container. It confirms that every object
  the database names exists with its recorded size and SHA-256.

`verify` still works with S3, because it only runs those post-restore checks.

## Limits

- Backups are full copies; there is no incremental or point-in-time recovery.
- Storage is the local object volume only. Installations with `MODELRYX_STORAGE_BACKEND=s3`
  are refused; see below.
- The API is unavailable during the backup window.
