# Deploying Modelryx

Use [compose.yaml](../../compose.yaml) as the actual service definition. The frontend is hosted
separately; additional CAD workers are independently deployed services. See [development](../../DEVELOPMENT.md)
for local setup.

## Environment and data

Copy `.env.example` to `.env` and replace placeholders with independent secrets. Configure
`POSTGRES_PASSWORD`, `MODELRYX_JWT_SECRET`, the worker keys (`MODELRYX_STEP_WORKER_KEY`,
`MODELRYX_STEP_HEARTBEAT_KEY` and one per external worker, or the legacy shared
`MODELRYX_INTERNAL_WORKER_KEY`; see [worker security](../security/worker-security.md)), bootstrap
username and `MODELRYX_BOOTSTRAP_ADMIN_PASSWORD`. Production requires
`MODELRYX_ENVIRONMENT=production`, unique non-placeholder JWT/worker keys of at least 32
characters and an administrator password of at least 16 characters. Set exact allowed frontend origins using `MODELRYX_CORS_ORIGINS` JSON.

`postgres-data` contains metadata; `object-data` contains native and derived files. API and general orchestrator share `/var/lib/modelryx/objects`. STEP/external job volumes retain conversion
jobs according to worker policy. Independent workers need neither database credentials nor
object-volume access. Set `MODELRYX_STORAGE_BACKEND=s3` to keep files in an S3-compatible bucket
instead of the volume, so the API and general worker can run on separate hosts; see
[object-storage.md](object-storage.md).

Limits and times, such as the largest upload and how long a checkout lasts, are optional. They are
listed with their defaults in `.env.example`. Run `docker compose up -d` after a change.

Validate without printing resolved secrets:

```powershell
docker compose config --quiet
```

## Select services

Default startup includes API, database/storage initialization, general orchestrator and STEP:

```powershell
docker compose up -d --build
```

Deploy FreeCAD separately using [the FreeCAD launcher](../../workers/freecad/README.md#1-start-the-worker),
then register its URL under **Administration > Operations**. Docker Desktop can reach a host worker at
`http://host.docker.internal:8090` when started with `-ListenAddress 0.0.0.0`. Other hosts require
a private reachable address/TLS endpoint. Starting a service does not register it.

FreeCAD requires an enabled matching registration or configured external URL. Controlled CAD
editing sessions are disabled. Open CAD File requires a separately installed preprocessor on
each client; all extraction runs on the worker server.

## Multiple servers for one CAD system

In **Administration → Operations**, register each server with its own ID, reachable URL and worker
key. For example, enable `inventor-01` and `inventor-02` at distinct addresses. Register every
server you want to share work, including any previously configured as the default. Enabled
registrations take precedence over the default URL for that CAD system.

Each general-worker process rotates conversion jobs among servers supporting the CAD system,
file extension, document kind and requested model state. It skips offline servers, changed
capabilities and occupied slots before uploading. PostgreSQL enforces each server's advertised
`maxConcurrentJobs` across replicas. Without a valid limit, Modelryx imposes no per-server cap.
If all slots are occupied, the job waits without using a retry. Once an upload starts, that
attempt stays on the selected server. Check `external_cad_dispatch` in the general-worker log
for the job ID and worker ID. STEP and STP files continue to use the built-in STEP route.

### Reading the Operations dashboard

The dashboard refreshes every 30 seconds by default. Choose 15, 30 or 60 seconds, or turn
auto-refresh off. Checks pause while the page is hidden or a server configuration dialog
is open. Select a server to see its last check, check duration and advertised capabilities.

- **Slots** shows active Modelryx reservations across replicas against the worker's advertised
  limit. A dash means the measurement or limit is unavailable. A full worker can still be online.
- **Done · 24h** counts successful native conversions by endpoint in the preceding 24 hours.
  The percentage compares each address with all current addresses for that CAD system,
  including disabled registrations. Filtering the list leaves the percentages unchanged.
  A default URL shared with a registration counts once. The job mix, duration, supported formats
  and downtime can all affect shares.
- **Processing workload** shows pending and running jobs by queue. Waiting jobs are already
  included in pending. Completed and failed counts cover the preceding 24 hours and include
  jobs whose endpoint has since been removed. Queue rows in the server list report the
  latest heartbeat per worker type.
- The top summary includes all current failed job and revision records, overdue approvals
  and native jobs waiting for workers. Check **Needs attention** to find failed probes,
  changed capabilities, conflicting server addresses or degraded heartbeats.

## General worker concurrency

The general worker runs queued work in parallel lanes inside one process:

| Setting | Default | What it controls |
| --- | --- | --- |
| `MODELRYX_GENERAL_WORKER_CONCURRENCY` | `2` (1 to 32) | Job slots. Each slot runs one processing job (STEP, external CAD, assembly bundle) or staging commit at a time. |
| none | `1` | Save slot, for staging commits only. A check-in does not wait while long CAD jobs hold all job slots. |
| `MODELRYX_GENERAL_WORKER_REFRESH_CONCURRENCY` | `1` (0 to 8) | Knowledge index refreshes, in their own lane so a slow AI provider does not hold up processing. `0` leaves refreshes to other replicas. |

Maintenance (abandoned job recovery, checkout and approval notifications, history expiry, refresh
reconciliation) runs on one thread in one replica: the one holding a PostgreSQL advisory lock. If
that replica stops, another takes over within `MODELRYX_MAINTENANCE_CLEANUP_SECONDS`.

To scale out, run more replicas, for example `docker compose up -d --scale general-worker=3`.
Every replica must reach the same object storage (the shared `object-data` volume on one host, or
the S3 backend across hosts). Claims are safe across replicas:

- each job and staging commit is claimed with `SELECT ... FOR UPDATE SKIP LOCKED`, so no two
  slots take the same row;
- jobs of one revision run one at a time, in queue order;
- each process reports every claim it holds in its `PROCESSING` heartbeat row (one row per
  process, listing `running_job_ids` and `running_staging_ids`), and recovery never requeues work
  a live heartbeat reports.

Each worker sizes its database pool from its slots: one connection per slot, including the save slot, plus three for the
heartbeat, maintenance and the maintenance leader lock. When you scale replicas, set
`MODELRYX_GENERAL_WORKER_REPLICAS` to the replica count so the API leaves room for them; see
[connection pools](database.md#connection-pools).
External CAD workers that run one document at a time still do; extra slots then wait on them.

On `docker compose stop` the worker stops claiming and lets running jobs finish until Compose's
stop timeout (10 seconds by default; raise `stop_grace_period` for long jobs). Work cut off there
is requeued by recovery. A processing job or staging commit is requeued once no worker has reported it for
four times `MODELRYX_WORKER_HEARTBEAT_TIMEOUT_SECONDS` (two minutes by default), at the next maintenance
run. It fails when it was lost three times. Other work, and all work while no general worker is running,
waits until it is older than `MODELRYX_PROCESSING_STALE_SECONDS`. A worker that comes back late cannot
change work that was given to another one.

## Frontend and networking

For people on other computers, the simplest setup is the web server in `compose.https.yaml`. It builds the
web app and serves it together with the API at one HTTPS address; see [HTTPS for other computers](https.md).
The rest of this section is for hosting the parts yourself.

In `front/`, run `npm ci` and `npm run build`; serve `dist/` with SPA fallback to `index.html`.
Vite port 5173 is the development server, not production hosting. Users enter the API URL in the
login form. Configure the frontend's exact CORS origin and the Local CAD Agent's allowed origins.
Web app sessions use an HttpOnly cookie, so users must enter the API address with the same host
name they use for the web app (for example both `localhost`, or both `pdm.example.com`). Have the
web server send the security headers in [browser sessions](../security/browser-sessions.md#web-app-host-headers);
`front/deploy/` has nginx and IIS examples.

Terminate HTTPS at an ingress/reverse proxy to API port 8000. Set `MODELRYX_TRUSTED_PROXIES` to
the proxy's address as the API sees it, so sign-in throttling counts each client separately
instead of treating every user as the proxy; see [sign-in protection](../security/sign-in-protection.md).
Worker authentication is a
per-worker `X-Modelryx-Worker-Key` header, not signed requests. Keep workers private and use TLS
across hosts. See [worker security](../security/worker-security.md).

Compose publishes the API, the STEP worker and PostgreSQL on `127.0.0.1` only, so nothing is
reachable from other hosts until you choose to expose it:

| Service | Address and port settings | Default |
| --- | --- | --- |
| API | `MODELRYX_API_BIND_ADDRESS`, `MODELRYX_API_PORT` | `127.0.0.1:8000` |
| STEP worker | `MODELRYX_STEP_WORKER_BIND_ADDRESS`, `MODELRYX_STEP_WORKER_PORT` | `127.0.0.1:8080` |
| PostgreSQL | `MODELRYX_POSTGRES_PORT` | `127.0.0.1:5432` |

Run the reverse proxy on the same host (or set the API address to the proxy's private interface).
An Inventor or other CAD worker host that converts previews through the STEP worker needs it on
a private address: set `MODELRYX_STEP_WORKER_BIND_ADDRESS` to that interface, not `0.0.0.0` on a
public interface, and put TLS in front across untrusted networks. Installs upgraded from a release
that published on `0.0.0.0` must set these addresses to keep remote access working.

## Updates and verification

`initialize-db` runs `python -m modelryx.migrate`: it creates a fresh schema or applies pending
migrations before the API and workers start. Back up first
(`python scripts/modelryx_backup.py backup`, see [backup and restore](backup-and-restore.md)), stop `api` and `general-worker`
during upgrades, and qualify schema changes on isolated copies; do not delete volumes to bypass
migration errors. See [schema creation and upgrades](database-migrations.md).

Rebuild changed API/general-worker code with `docker compose up -d --build api general-worker`.
Recreate containers for environment-only changes; a plain restart does not reload Compose values.
Rebuild workers separately, re-register changed capabilities and update client preprocessors
separately from server DLLs/images.

Check `/health/live`, `/health/ready`, authenticated sign-in, source downloads and representative
previews. Inspect `docker compose ps` and logs. Operations shows configured worker statuses;
FreeCAD upload preflight checks the configured external route. Native qualification is
separate from liveness and cannot be inferred from an ONLINE card alone.

## Operational limitations and monitoring

The database, API, general worker and STEP worker start again after a crash or a restart of the
computer (`restart: unless-stopped`), once Docker itself runs. Services that you stopped stay stopped.

Health probes are configured for the service role in Compose: the API and database
use their readiness checks, and standalone FreeCAD has its own probe. The shared
API/worker images do not define one generic Dockerfile `HEALTHCHECK`, because the
same image can run a long-lived API, a processing worker, or a one-shot command.
Other orchestrators must configure equivalent role-specific supervision and
worker-heartbeat monitoring; a running process alone is not a readiness guarantee.

Back up PostgreSQL and the object volume together with `scripts/modelryx_backup.py`, and prove each
backup with a restore drill; see [backup and restore](backup-and-restore.md).
`docker compose down -v` deletes volumes and is not a normal restart. Monitor capacity, queues, errors and retained-job disk use. Read
worker/SDK limitations before promising publication of every optional native output role.
