# Object storage

Modelryx keeps native CAD files, attachments and derived outputs (GLB, previews, bundles) in an
object store. PostgreSQL holds the keys, sizes and SHA-256 hashes that describe them. Two backends
are available:

| `MODELRYX_STORAGE_BACKEND` | Where files live | When to use it |
| --- | --- | --- |
| `local` (default) | The `object-data` volume at `MODELRYX_STORAGE_ROOT` | One host, simplest setup, covered by `scripts/modelryx_backup.py` |
| `s3` | An existing private S3-compatible bucket | API and workers on separate hosts, or durable storage managed outside the host |

Every API and worker process must use the same backend and bucket.

## Host-local scratch

With either backend, each host also keeps some scratch space under `MODELRYX_WORK_ROOT`. By default
that is `<MODELRYX_STORAGE_ROOT>/.work`. It holds:

- resumable upload parts, until the upload completes and is published to the store, and
- the preview package cache.

None of this is authoritative, and backups skip it. Resumable upload parts belong to the API host
that received them. If you run several API replicas, either route every request for one upload to
the same replica or point `MODELRYX_WORK_ROOT` at a shared filesystem.

## Using S3

1. **Create a private bucket.** Modelryx does not create it. Block public access, enable default
   encryption, and turn on versioning if you want deleted objects to be recoverable.
2. **Grant least-privilege access** to the prefix Modelryx will use:
   `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` and `s3:AbortMultipartUpload` on
   `arn:aws:s3:::<bucket>/<prefix>/*`, and `s3:ListBucket` on the bucket, limited to that prefix.
   Server-side copies need `GetObject` and `PutObject` on the same prefix.
3. **Configure Modelryx** in `.env`:

   ```bash
   MODELRYX_STORAGE_BACKEND=s3
   MODELRYX_S3_BUCKET=modelryx-objects
   MODELRYX_S3_PREFIX=production          # optional; keeps keys under production/
   MODELRYX_S3_REGION=us-east-1
   # For MinIO, Ceph or another S3-compatible service:
   # MODELRYX_S3_ENDPOINT_URL=https://objects.example.internal:9000
   # MODELRYX_S3_ADDRESSING_STYLE=path
   ```

4. **Provide credentials** through the standard AWS chain. An instance or task role is best.
   Otherwise, pass `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` to the `api`,
   `general-worker` and `initialize-db` services with a Compose override file, for example
   `compose.s3.yaml`:

   ```yaml
   services:
     api:
       environment: &aws
         AWS_ACCESS_KEY_ID: ${AWS_ACCESS_KEY_ID:?}
         AWS_SECRET_ACCESS_KEY: ${AWS_SECRET_ACCESS_KEY:?}
     general-worker:
       environment: *aws
     initialize-db:
       environment: *aws
   ```

   Then start with `docker compose -f compose.yaml -f compose.s3.yaml up -d`. Do not put
   credentials in `compose.yaml` or in source control.

The standard server image includes the S3 client. For a source install, use
`pip install './server[s3]'`.

### Smoke-test the bucket before production

Run the smoke test once against your bucket, with the settings the deployment will use, before
you store real files there and again after changing credentials, endpoints or bucket policy.

```bash
# Inside the running API container (it already has the settings and credentials):
docker compose exec api python -m modelryx.services.storage_smoke --multipart-mb 70
# Add the API round trip on a test or staging installation:
docker compose exec api python -m modelryx.services.storage_smoke \
  --api-url http://localhost:8000 --multipart-mb 70
```

It prints a JSON report and exits non-zero if any check fails.

- **Storage checks:** writes only under `<prefix>/smoke-tests/<run>/` and deletes that prefix
  when it finishes, even after a failure. They check:
  - upload, download and SHA-256
  - streamed writes
  - byte ranges
  - server-side copy and listing
  - local copies for tools, and missing objects
  - prefix deletes
  - with `--multipart-mb 70`, a multipart upload, and the time it took
- **API round trip** (`--api-url`): creates a `SMOKE-…` Item, uploads an attachment, confirms the
  bytes in the bucket, then downloads it whole and as a byte range. It then purges the Item,
  checks the download now returns 404, and removes the run's content blob from the bucket. It
  signs in with a short-lived administrator token, so it needs no password. The audit log keeps
  records of the Item, so prefer a test or staging installation for this part.

A failing check names the operation and the S3 error. For example, `AccessDenied` on
`CopyObject` means the policy lacks `s3:GetObject` or `s3:PutObject` for server-side copies.
`NoSuchBucket` usually means the bucket name, region or endpoint is wrong.

The **S3 storage smoke test** GitHub workflow runs the same checks, including the API round trip
against a throwaway database, from Actions:

1. Add the repository secrets `S3_SMOKE_ACCESS_KEY_ID` and `S3_SMOKE_SECRET_ACCESS_KEY`, with
   access limited to the test bucket and prefix.
2. Open *Actions → S3 storage smoke test → Run workflow* and enter the bucket, region, prefix
   and endpoint.

The JSON report is attached to the run.

### Behaviour with S3

- Uploads go to a local scratch file first and are published to the bucket only after their size
  and SHA-256 have been verified. Large files use multipart uploads, and parts are retried
  individually.
- Downloads stream from the bucket through the API, with byte-range support, so clients never
  need bucket credentials or presigned URLs.
- Workers copy the objects they need into their own temporary directory, run the conversion
  locally and publish verified results back to the bucket. CAD editing sessions keep their
  working copy in the bucket under `cad-sessions/<session>/`, and new parts that are not checked in
  yet are under `part-drafts/<draft>/`.
- `GET /api/v1/operations/status` reports `storage_free_bytes` as `null`, because a bucket has no
  fixed capacity.
- `python -m modelryx.services.reconcile` lists the bucket prefix to find orphaned objects. See
  [Storage clean-up](storage-cleanup.md).

## Moving an existing installation from local to S3

Modelryx does not migrate files automatically. Storage keys are the same on both backends, so a
copy of the volume is enough:

1. Run the [smoke test](#smoke-test-the-bucket-before-production) against the bucket, and
   take a backup with `scripts/modelryx_backup.py backup`.
2. Stop the `api` and `general-worker` services.
3. Copy the volume contents to the bucket, excluding scratch, for example:
   `aws s3 sync /var/lib/modelryx/objects s3://<bucket>/<prefix>/ --exclude ".work/*" --exclude ".previews/*"`
4. Switch the configuration to `MODELRYX_STORAGE_BACKEND=s3` and start the stack.
5. Verify every stored object against the database:
   `docker compose exec api python -m modelryx.services.restore_check`. Its `stored_objects`
   check compares each object's size and SHA-256 with the database record.
6. Keep the local volume until you are satisfied. To roll back, switch back to `local` before
   any new uploads arrive. Files uploaded to S3 after the switch exist only in the bucket.

## Backups with S3

`scripts/modelryx_backup.py` captures only the local volume. It refuses to run when the stack uses
`s3`; see [backup-and-restore.md](backup-and-restore.md#installations-using-s3).
