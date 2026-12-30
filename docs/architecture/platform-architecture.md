# Modelryx platform architecture

This document is the top-level technical map of the current Modelryx platform. It explains the
major deployable components, their ownership boundaries, persistent data, and primary request flows.
Detailed contracts and component setup are linked rather than repeated here.

## Architectural shape

Modelryx is a browser application backed by a modular FastAPI server. PostgreSQL and object storage
hold authoritative product state. Background worker processes execute durable processing jobs.
STEP and FreeCAD workers are shipped with the platform. STEP runs in the same Compose project; FreeCAD and
other CAD workers are deployed as independent services.

```text
                                      optional AI gateway
                                              ^
                                              |
+----------------+      HTTPS/JSON      +-----+----------------------+
| React frontend | <------------------> | Modelryx FastAPI server   |
| and 3D viewer  |                      |                            |
+----------------+                      | auth and authorization     |
                                        | Items and Revisions        |
CAD plug-in / local selector ---------->| staging and publication    |
                                        | search, BOM, approvals, AI |
                                        +------+-------------+-------+
                                               |             |
                                      SQL      |             | files
                                               v             v
                                        +-------------+  +--------------+
                                        | PostgreSQL  |  | Object store |
                                        | + pgvector  |  | abstraction  |
                                        +------+------+  +------+-------+
                                               ^                ^
                                               | claim/jobs     | inputs/outputs
                                        +------+----------------+------+
                                        | Modelryx background workers |
                                        | (general worker)             |
                                        +------+----------------+------+
                                               |                |
                                   HTTP        |                | HTTP
                                               v                v
                                        +-------------+   +-------------------+
                                        | STEP worker |   | Custom CAD workers |
                                        | container   |   | (FreeCAD, etc.)    |
                                        +-------------+   +-------------------+
```

The server is a modular monolith: API modules share one application, domain model, database, and
transaction boundary. CAD execution is distributed because native engines have distinct runtime,
licensing, operating-system, and failure-isolation requirements.

## Repository and component map

| Directory | Runtime responsibility |
| --- | --- |
| `front/` | React/Vite browser UI, authenticated API client, PDF preview, and Three.js-based viewer |
| `server/` | FastAPI application, SQLAlchemy models, schema initialization, domain services, orchestration, and background processing |
| `workers/freecad/` | Separate FreeCAD preprocessor and external native extraction server |
| `workers/step/` | Standalone authenticated STEP geometry and metadata service |
| `worker-sdk/` | Native worker HTTP contract, manifest validation and conformance probe |
| `local_cad_agent/` | Native file dialog, CAD-system selection and installed client preprocessor dispatch |
| `scripts/` | Project configuration, verification and public export utilities |
| `docs/` | Cross-component current architecture, integrations, product specifications |

Component-specific build and installation instructions belong in each component's `README.md` or
integration guide. Cross-component decisions belong under `docs/architecture`.

## Frontend

The frontend is a TypeScript/React single-page application. It owns presentation state and user
interaction, including authentication, Item and Revision workflows, staging and uploads,
administration, search, PDF preview, and 3D viewing.

The frontend does not connect to PostgreSQL, object storage paths, or native CAD worker endpoints.
It submits through Modelryx and uses URLs issued by the API for bounded content operations.

## Modelryx server

The FastAPI application is the platform's authority and public application boundary. API modules
under `server/src/server/modelryx/api` expose versioned routes. Domain and orchestration logic lives
under `services`, `cad`, `metadata`, `duplicate_detection`, `engineering_search`, `knowledge`,
`comparison`, `bom_analysis`, `validation`, and `actions`.

The server owns:

- identity, authentication, roles, authorization, and record access;
- Item and Revision identity, numbering, lifecycle, checkout, and approval;
- Artifact lineage, content snapshots, attachments, downloads, and retention;
- upload staging, validation, duplicate decisions, and atomic commit;
- processing-job creation, worker dispatch, result validation, and publication;
- authoritative BOM and relationship records;
- metadata extraction history, comparison, search indexes, and audit events;
- optional AI retrieval, assistant orchestration, and controlled action confirmation.

API handlers coordinate request validation and authorization, then call domain services. Native CAD
SDK behavior and vendor object models do not belong in the server.

## Background execution

Processing jobs are durable database records rather than in-memory web requests. Worker processes
claim compatible jobs, update stages and heartbeats, read verified inputs, call the appropriate
converter or CAD service, validate outputs, and publish results.

The Compose deployment uses `general-worker` to orchestrate STEP and external CAD services. Each
general worker process runs several job slots, a slot for check-ins only, a separate knowledge refresh
lane and one maintenance thread; several replicas can share the database. Claims use `SKIP LOCKED`, jobs of one
revision never run at the same time, and only the replica holding an advisory lock runs
maintenance. See [general worker concurrency](../operations/deployment.md#general-worker-concurrency).
FreeCAD runs in a separate HTTP service with its own native runtime. The database coordinates durable work and
recovery; there is no separate Redis or message-broker dependency in the current deployment. Job
claiming, idempotency, timeouts, and reconciliation must remain safe under multiple workers and
process restarts. A worker that lost its claim, for example after a network failure, cannot change
the job any more: it must check the claim (`hold_job_claim`) before it saves progress or results.

## CAD and geometry services

There are two primary integration shapes:

1. FreeCAD is an independently deployed HTTP worker with a separate local preprocessor.
2. The STEP worker is an authenticated HTTP conversion service with durable job journals.

Additional CAD workers can be developed following the [worker integration guide](../workers/new-cad-worker-guide.md).

Modelryx selects a service, provides an immutable source or dependency package, and validates the
result. Workers extract native evidence and generate representations; only Modelryx publishes
Artifacts, metadata and managed BOM records. Generic external publication retains native
component evidence for operator review; it does not automatically create component Items.

## Persistence

### PostgreSQL

PostgreSQL is the system of record for users, configuration, Items, Revisions, Artifacts and their
relations, content snapshots, processing jobs, metadata records, BOM data, approvals, checkouts,
audit events, search documents, and AI/knowledge records. Alembic migrations create fresh schemas
and upgrade existing ones (`python -m modelryx.migrate`), verifying the result against the models.
Downgrades are not supported; recovery relies on an operator backup.

The development image includes pgvector for vector-backed engineering search when embeddings are
configured. Structured and lexical search continue to work without an external AI provider.

### Object storage abstraction

Large file content is stored outside relational tables through the server's object-storage
abstraction, `StorageProvider` in `server/src/server/modelryx/services/storage.py`, obtained with
`get_storage(settings)`. The default Compose deployment uses a shared local volume. Database rows
store content identity, hashes, sizes, state, and storage keys; callers must not construct
filesystem paths from database values or from `settings.storage_root`.

- Objects are read and written as streams (`open_read`, `open_write`, `put_file`, `copy`).
  Publication is atomic: readers see the previous object or the complete new one.
- HTTP downloads use `file_response`, which answers single byte-range requests on every backend.
- `MODELRYX_STORAGE_BACKEND` selects the backend: `local` (the shared volume) or `s3`
  (`S3ObjectStorage`, an existing private bucket). See
  [object storage](../operations/object-storage.md).
- Tools that need a file on disk (converters, archive writers, external worker uploads) use
  `local_file` for a read-only view or `download_to` for a private copy in their own scratch
  directory, and publish results back with `put_file`.
- CAD session workspaces are objects under `cad-sessions/<session>/`. The API copies the
  source there, the worker downloads it, runs the edit locally and publishes the verified
  results under the same prefix, and the API commits them from storage.
- New parts from a form are objects under `part-drafts/<draft>/` until they expire. They have a queue of
  their own (`part_drafts`), because a processing job always belongs to a revision. The check-in copies the
  file to a staging upload.
- Host-local scratch (resumable upload parts, the preview package cache) lives under the work
  root, `MODELRYX_WORK_ROOT`. It defaults to the hidden `.work` directory inside a local object
  store and is never listed as an object. Resumable upload parts are host-local, so several API
  replicas need a shared work root or sticky routing per upload.

`LocalStorageProvider` is the only class that maps storage keys to filesystem paths.

Content becomes readable only after verification. SHA-256, byte size, state, ownership, and
revision snapshot membership are validated independently of the physical storage backend.

### Worker-local storage

FreeCAD and STEP services may retain temporary job workspaces and diagnostics according
to bounded retention policies. Worker-local state is operational state, not authoritative Modelryx
product data.

## Core product model

```text
Item
  └─ Revision
       └─ Revision content snapshot
            └─ Revision–Artifact relations
                 └─ Artifact
                      └─ verified file content

Item or Revision
  └─ attachment / Additional File
       └─ immutable versions

Revision
  ├─ metadata extractions
  ├─ BOM views and relationships
  ├─ processing jobs
  ├─ approvals and comparison
  ├─ Generated representations
  └─ controlled CAD edit sessions
```

An Item provides stable business identity. A Revision represents engineering configuration.
Content snapshots preserve immutable committed file membership. Artifacts represent typed,
lineage-aware engineering content; attachments represent ancillary Item- or Revision-scoped files.

For data model details, see the
[PartMetadata v1](partmetadata-v1.md).

## Primary flows

### Upload and commit

1. The frontend selects a root document and gathers required dependencies where applicable.
2. The API creates a staging session and bounded upload targets.
3. Uploaded bytes are verified by size and SHA-256.
4. The server classifies content, runs validation and duplicate review, and reserves identity only
   at the appropriate workflow stage.
5. Commit transactionally creates or updates the Item, Revision, content snapshot, and Artifact
   relations.
6. Compatible processing jobs are queued after the authoritative source commit.

### CAD processing and publication

1. A background worker claims a compatible processing job.
2. It materializes the committed source snapshot and chooses the configured CAD route.
3. Native or neutral processing produces typed outputs and diagnostics.
4. The worker verifies results; Modelryx validates schemas, hashes, and expected roles.
5. Publication records derived Artifacts, metadata, previews, component relationships, and BOM
   evidence idempotently.

### Controlled CAD edits

Designers can change a dimension, the material or a drawing value from Modelryx. An edit session works on a
private copy of the CAD file: the worker applies the confirmed plan and Modelryx verifies the result. The
revision changes only when the designer saves the reviewed result as a new version or revision.
Editing is on by default (`MODELRYX_CAD_EDITING_ENABLED`) and is offered only for files that a registered
worker advertises editing for. See [controlled CAD editing](../workers/cad-editing.md).

### Change and approval

Checkout protects an editing scope. A commit creates a new immutable content state rather than
mutating an older snapshot. Every way to save content makes its version with `create_content_version` in
`services/revision_content.py`, which refuses released revisions and carries the BOM to a new revision. Add
rules for saved content there. Approval requests, decisions, release policy, and audit events remain in
Modelryx regardless of which CAD system produced the files.

See the [worker integration guide](../workers/new-cad-worker-guide.md) for details on extending Modelryx with additional CAD workers.

### Search and AI

For AI architecture details, see [AI subsystem overview](../ai/overview.md).

## Security and trust boundaries

- Browsers and CAD plug-ins authenticate to Modelryx, never directly to worker hosts.
- Each worker and each direction has its own key; user JWTs are not worker credentials. The earlier
  single shared key (`MODELRYX_INTERNAL_WORKER_KEY`) still works while it is set. See
  [CAD worker security](../security/worker-security.md).
- Every API operation performs authorization against managed Item and Revision visibility.
- File names, archives, CAD metadata, worker diagnostics, and AI output are untrusted input.
- Packages reject traversal, absolute paths, duplicate normalized entries, and configured limits.
- Native applications work on temporary copies and cannot publish directly to product storage.
- Secrets and unrestricted workstation paths are excluded from durable worker results.
- Audit events record security- and lifecycle-relevant operations.

## Deployment topology

The root `compose.yaml` defines PostgreSQL, database initialization, storage initialization, the FastAPI service,
the general worker and the STEP worker. FreeCAD and other CAD workers are independent services, reached
through registered or configured URLs. The preprocessors run on the users' computers.

Operators can change TLS termination, secret delivery, process scheduling and network topology.
By default the API and general worker share a local object volume. With
`MODELRYX_STORAGE_BACKEND=s3` they share an S3-compatible bucket instead and can run on separate
hosts. Deployments must preserve the ownership, authentication, validation, immutability, and
idempotency boundaries described here.

## Architectural invariants

1. Modelryx is the only authority that publishes product records.
2. Committed engineering content is immutable; change creates a new snapshot or Revision state.
3. Database metadata and file content are verified and correlated, never assumed consistent.
4. CAD-specific logic stays behind worker boundaries.
5. Background work is durable, restart-safe, observable, and idempotent.
6. Optional AI services can enrich or propose, but cannot bypass domain authorization and validation.
7. Current architecture documents describe implemented behavior; historical plans and proposals must be labeled separately.

## Related documents

- [Documentation index](../README.md)
- [CAD processing framework](cad-processing-framework.md)
- [PartMetadata v1 specification](partmetadata-v1.md)
- [Operations and recovery](../operations/deployment.md)
- [Troubleshooting and local startup](../../DEVELOPMENT.md)
