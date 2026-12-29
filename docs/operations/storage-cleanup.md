# Storage clean-up

Some stored files are no longer used by anything: files of cancelled uploads, files of deleted
Items that other Items shared, and second copies of a file that was already stored. Modelryx does
not delete them by itself. Run the clean-up from time to time, for example once a month, or when
the disk fills up.

## See what would be deleted

```bash
docker compose --profile maintenance run --rm reconcile
```

This changes nothing. The first line has the totals. After it, the command lists every `missing`
file, which a record needs but which is not in the storage, and every `orphaned` file, which
nothing uses. Restore missing files from a [backup](backup-and-restore.md).

## Delete what is not used

Take a [backup](backup-and-restore.md) first. Then run:

```bash
docker compose --profile maintenance run --rm reconcile python -m modelryx.services.reconcile --delete
```

Modelryx can stay on. The command:

- cancels additional files that were uploaded or started more than an hour ago
  (`MODELRYX_UPLOAD_EXPIRY_SECONDS`) and never saved, so **ask people to save their work first**;
- deletes files of cancelled uploads, and of uploads where an existing part was used instead;
- deletes shared content when no file refers to it any more;
- keeps every other unused file for a day (`MODELRYX_ORPHAN_GRACE_SECONDS`);
- keeps unfinished uploads on the check-in page, and new parts until they expire.

A record is always removed before its file. If the command stops halfway, run it again.
