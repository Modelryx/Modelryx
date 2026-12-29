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

A backup in `backups/` on the same disk does not survive the loss of that disk. The next section
sets up backups that run every day and put an encrypted copy elsewhere.

## Back up every day

The `run` command does everything without anyone watching: it takes a backup, puts an encrypted copy
into another folder, removes old backups, tests a restore once a month, and reports the result.

1. **Choose a folder for the copies** that does not depend on this computer: a share of another computer
   or NAS, a USB drive, or a folder that a cloud service synchronizes. It must exist. Another disk of
   the same computer only helps when the first disk fails.
2. **Install [age](https://age-encryption.org)**, which encrypts the copies: `winget install FiloSottile.age`,
   or `apt install age`. Then open a new terminal.
3. **Make a key pair**, not in the folder of the copies:

   ```powershell
   age-keygen -o modelryx-backup-key.txt
   ```

   It prints the public key. **Keep the file in a password manager or on paper in a safe place, then delete
   it from this computer.** The server needs only the public key, so someone who takes over the server or the
   copies cannot read them. Without this file, nobody can restore a copy.
4. **Add the settings to `.env`:**

   ```dotenv
   MODELRYX_BACKUP_COPY_DIR=\\nas\modelryx-backups
   MODELRYX_BACKUP_AGE_RECIPIENT=age1...
   ```

5. **Try it, then plan it.** The API stops for a moment, as with every backup. The first run also tests a restore.

   ```powershell
   docker compose up -d --build
   python scripts/modelryx_backup.py run
   python scripts/modelryx_backup.py schedule --time 02:00
   ```

6. **Test the key once:** restore a copy into a throwaway stack, as described under [Restore drill](#restore-drill).

On Windows, `schedule` adds a task for your account to the Task Scheduler. It runs while you are signed in (the
screen may be locked), because Docker Desktop runs only then. If the computer is off or asleep at that time, the task
runs when it is available again. On Linux, `schedule` prints the line for `crontab -e`. Run `schedule` again to change
the time, and `schedule --remove` to stop.

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_BACKUP_DIR` | `backups` | Folder of the backups on this computer. |
| `MODELRYX_BACKUP_KEEP` | `7` | Scheduled backups kept there. |
| `MODELRYX_BACKUP_COPY_DIR` | none | Folder for the second copy. The copies go into a subfolder with the name of the Compose project. |
| `MODELRYX_BACKUP_COPY_KEEP` | `30` | Copies kept there. |
| `MODELRYX_BACKUP_AGE_RECIPIENT` | none | Public key that encrypts the copies. Separate several with a comma; each private key can open the copies. |
| `MODELRYX_BACKUP_COPY_UNENCRYPTED` | `false` | `true` allows copies without encryption, for example on an encrypted drive in a safe. |
| `MODELRYX_BACKUP_DRILL_DAYS` | `30` | Days between restore tests; `0` turns them off. |
| `MODELRYX_BACKUP_ALERT_WEBHOOK` | none | Address that gets a message when a run fails, as JSON with a `text` field (Slack, Mattermost and similar). |

Old backups are removed only after a new one succeeded. Backups taken by hand with `backup` stay until you delete them.
The backups in `MODELRYX_BACKUP_DIR` are not encrypted, like the database beside them.

### See whether it works

**Administration > Operations** shows the last complete backup, its size, the second copy and the last restore test.
Administrators get a notification when a run fails, and one each day when no run was reported for a day and a half.
The messages of all runs are in `backup.log` in the backup folder. Modelryx cannot warn you while the server itself is
off, so look at the page now and then.

### What you can lose, and how long a recovery takes

With one backup a day, a failure can cost the work of up to a day. For less, plan more runs in the Task Scheduler or
crontab. A restore takes about as long as `restore_and_check_seconds` in the newest `restore-drill-<time>.json`, plus the
time to set up a computer with Docker and to build the images.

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

   For an encrypted copy, name the file and your private key:

   ```powershell
   python scripts/modelryx_backup.py restore modelryx-backup-20261208T164707Z.tar.age --identity modelryx-backup-key.txt
   ```

   It is unpacked into a temporary folder, which is deleted afterwards. The script checks both archives against the manifest before changing anything, starts only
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
python scripts/modelryx_backup.py drill --backup <copy>.tar.age --identity modelryx-backup-key.txt
```

It restores into a separate Compose project, `modelryx-restore-drill`, that publishes no host ports
and so runs beside the live stack, starts its API (which applies migrations), runs the same checks
as `verify`, and deletes the drill project and its volumes. The report is printed and saved next
to the backup as `restore-drill-<time>.json`. Use `--keep` to leave the drill stack running for
inspection, and remove it afterwards with
`docker compose -p modelryx-restore-drill down -v`. The first drill builds images for the drill
project, so it takes longer than later ones.

Run a drill after the first backup on a new installation and after upgrades; scheduled backups
do it every month. It needs enough free disk for a second copy of the data.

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
