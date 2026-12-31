# CAD worker security

This describes the implemented worker boundary. Application JWT authentication is separate
from worker authentication. Worker requests do not use signed payload/timestamp HMAC headers.

## Credentials and transport

Protected CAD/geometry endpoints and the server's heartbeat endpoint require a key in
`X-Modelryx-Worker-Key`:

```text
X-Modelryx-Worker-Key: <key>
```

Each worker and each direction has its own key, so a compromised worker host holds only the
keys that host needs. It cannot call other workers with the server's keys, and it cannot report
heartbeats for another worker type.

| Direction | Server setting | Worker setting |
| --- | --- | --- |
| Server to STEP worker | `MODELRYX_STEP_WORKER_KEY` | in the STEP worker's `MODELRYX_WORKER_API_KEYS` (Compose wires this) |
| CAD worker host to STEP worker (preview conversion) | none | one key per host in `MODELRYX_STEP_WORKER_CLIENT_KEYS`; the Windows workers send it as `StepWorker__ApiKey` |
| Server to an external CAD worker | `MODELRYX_CAD_WORKER_KEYS`, JSON keyed by worker origin | Inventor, AutoCAD, Solid Edge, SolidWorks, NX and Creo `Worker__ApiKey`; FreeCAD and the Python SDK workers `MODELRYX_WORKER_API_KEYS` |
| STEP worker heartbeats to the server | `MODELRYX_STEP_HEARTBEAT_KEY` | `MODELRYX_WORKER_HEARTBEAT_KEY` (Compose wires this) |
| Other worker heartbeats to the server | `MODELRYX_WORKER_HEARTBEAT_KEYS`, JSON keyed by worker type | the worker's heartbeat key setting |

For example:

```text
MODELRYX_STEP_WORKER_KEY=<key 1>
MODELRYX_STEP_HEARTBEAT_KEY=<key 2>
MODELRYX_STEP_WORKER_CLIENT_KEYS=<key 3, the Inventor host's StepWorker__ApiKey>
MODELRYX_CAD_WORKER_KEYS={"http://inventor-host:5091":"<key 4, Inventor's Worker__ApiKey>"}
MODELRYX_WORKER_HEARTBEAT_KEYS={"INVENTOR":"<key 5>"}
```

Only the Inventor agent sends heartbeats among the Windows workers. AutoCAD, Solid Edge,
SolidWorks, NX and Creo are called by the server and call the STEP worker, so each needs only
`Worker__ApiKey` and `StepWorker__ApiKey`. Their default ports are:

| Worker | Default port | Example origin from Docker Desktop |
| --- | --- | --- |
| Inventor | 5091 | `http://host.docker.internal:5091` |
| AutoCAD | 5080 | `http://host.docker.internal:5080` |
| Solid Edge | 5092 | `http://host.docker.internal:5092` |
| SolidWorks | 5093 | `http://host.docker.internal:5093` |
| NX | 5094 | `http://host.docker.internal:5094` |
| Creo | 5095 | `http://host.docker.internal:5095` |

On Windows, `scripts/configure-project.ps1 -CadWorkers solidedge,autocad` (any of `inventor`,
`autocad`, `solidedge`, `solidworks`, `nx`, `creo`) generates these keys: it fills the server settings
in `.env` and writes each worker's lines to `.worker-keys/<worker>.env` (git-ignored) to copy
into that worker's `.env`. Use `-CadWorkerHost` when workers are not on the Docker Desktop
host. Rerunning keeps existing keys.

The server sends a key only to the worker origin (`scheme://host:port`) it is configured for.
An administrator who registers a new worker URL must add a key for that origin; the server does
not send another worker's key to it. Heartbeat values may be a JSON list, so a new key can be
added before the old one is removed. Worker `MODELRYX_WORKER_API_KEYS` values are
comma-separated for the same reason.

These keys authenticate possession of a secret. They do not encrypt traffic or implement
request signing, timestamp checking or cryptographic replay protection. Use private networks
and TLS for cross-host traffic; TLS termination is an operator responsibility. Worker `/health`
and `/ready` are public; capabilities, jobs and downloads require a key.

Generate independent secrets with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
In production every configured worker key must be a non-placeholder of at least 32 characters,
dedicated keys must all differ, and the server must have a key for the STEP worker. Keep keys out
of logs, browser bundles and committed environment files.

### Upgrading from the shared key

`MODELRYX_INTERNAL_WORKER_KEY` is the earlier single shared key. While it is set, it is still
accepted by every worker and by the heartbeat endpoint, and the server sends it to any worker
that has no dedicated key. An install configured with only that key works as before. To move to
per-worker keys without downtime:

1. Add the dedicated keys above on the server and on each worker, keeping the shared key.
   Restart each service. Calls switch to dedicated keys as each side picks them up.
2. Check the CAD servers and the status under **Administration > Operations**: every worker
   should be online.
3. Remove `MODELRYX_INTERNAL_WORKER_KEY` from the server, the STEP worker and every worker host
   (Inventor `.env`, FreeCAD `.env`), then restart. A worker you missed now shows as offline or
   unauthorized rather than silently using the shared key.

Application login uses `Authorization: Bearer <JWT>` with the separate JWT secret. Passwords use
PBKDF2-SHA256 hashes. Do not substitute user tokens for worker keys.

## Ownership and authorization

Modelryx authorizes users and owns Items, revisions, immutable snapshots, BOMs and publication.
Independent workers need neither database credentials nor access to the server's object volume.
Local preprocessors run on clients and need no worker key. Their registrations bind trusted
installed executables to worker IDs, CAD systems and formats; install the complete distribution.

Administrators configure worker URLs. Normal format discovery exposes identity/capabilities,
not credentials. Shared DWG/DXF extensions use the selected CAD-system filter. Ambiguous
registrations are errors rather than an arbitrary endpoint choice.

## Input and result validation

The [SDK](../../worker-sdk/README.md) defines hashes, byte limits, safe package paths, request
identity, cancellation and manifests. Use source media types to distinguish native ZIP-based
files from dependency archives. Bound expanded bytes/counts and reject traversal, links and
ambiguous paths. Process native copies in bounded workspaces and disposable processes.

The server checks result identity, requested/allowed roles, hashes, sizes, media types and schemas.
It downloads job-scoped outputs from the configured worker origin without redirects.
Partial success still requires every required output. Idempotent job replay is a lifecycle
feature, not cryptographic replay prevention. Do not publish unfinished outputs.

Compose publishes the API (8000) and STEP worker (8080) on `127.0.0.1` only. Set
`MODELRYX_API_BIND_ADDRESS` or `MODELRYX_STEP_WORKER_BIND_ADDRESS` to a private interface address
when another host must reach them, and put TLS in front; see
[deployment](../operations/deployment.md#frontend-and-networking).

Liveness does not establish licensing or extraction accuracy; readiness checks vary by worker.
Qualify native fixtures and supported runtimes. Report missing data and ambiguous geometry mapping
rather than guessing. Propagate cancellation/timeouts to owned processes and retain bounded logs.

See [deployment](../operations/deployment.md),
[OpenAPI](../../worker-sdk/contract/openapi.yaml), [FreeCAD](../../workers/freecad/README.md) and
[security reporting](../../SECURITY_POLICY.md).
