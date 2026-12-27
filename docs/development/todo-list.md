# Project todo list

## Project review and priorities

Reviewed on 2026-11-20 through targeted source and documentation inspection of
the API, persistence, processing, storage, authentication, AI, frontend, and CI.
This is a prioritized development backlog, not a full security audit or a claim
that runtime qualification has passed. Existing capabilities are identified below
so follow-up work extends them rather than implementing parallel systems.

P1 means a reliability, data-protection, or release-qualification priority before
wider production use. P2 means the next capability or scalability increment.
Items are proposed and have no committed delivery dates. Acceptance criteria are
targets, not measured results. Existing AI learning and CAD annotation proposals
are retained after the project-wide additions.

| ID | Priority | Enhancement | Main reason |
| --- | --- | --- | --- |
| FE-01 | P1 | Data-preserving schema upgrades | Alembic baseline and upgrade path exist; privileges, preflight and populated-fixture upgrades remain |
| FE-02 | P1 | Coordinated backup and verified recovery | Daily backups with encrypted copies, retention, alerts and restore tests exist; reconciling restored jobs and S3 remain |
| FE-03 | P1 | AI history visibility, retention, and embedding compatibility | Stored answers and vectors need source/access/version safeguards |
| FE-04 | P1 | Shared admission limits and capacity protection | Existing per-request limits do not allocate capacity across users |
| FE-05 | P1 | Reproducible release qualification | Some search release gates remain external; browser workflows need qualification |
| FE-06 | P2 | Per-worker identity and credential rotation | Shared worker credentials couple revocation and rotation |
| FE-07 | P2 | Complete object-storage backend integration | S3 backend available; migration tooling and backup integration remain |
| FE-08 | P2 | Scalable observability and operational alerts | Existing health/metrics need durable latency, queue, and AI cost signals |
| FE-09 | P2 | Assistant tool coverage and snapshot-aware conversations | Initial tools cover search/revision lookup, with request-local model context |
| FE-10 | P2 | Drawing visual revision comparison | Structured/text comparison exists; visual page diff is explicitly unavailable |

## FE-01: Data-preserving schema upgrades

**Status: in progress; Alembic baseline, adoption of pre-migration installs, and CI upgrade
checks exist.**

[Schema migrations](../operations/database-migrations.md) create and upgrade the schema with
`python -m modelryx.migrate`, adopting databases created by the old initializer at the baseline
fingerprint. Remaining work:

- Separate deployment-time schema privileges from normal API/worker privileges.
- Preflight extension/runtime compatibility, required disk space, incompatible
  application versions, and long-running jobs. Use an explicit maintenance window
  for initial support unless online compatibility is demonstrated.
- Provide resumable data backfills and validation of snapshot membership, hashes,
  foreign keys, numbering counters, and search projections.
- Define rollback or restore requirements for irreversible transformations and
  document the supported application/schema version combinations.

Acceptance: upgrade a populated fixture from each supported predecessor without
losing artifacts, history, permissions, or numbering state; test interrupted and
concurrent upgrades and verify the resulting fingerprint. Requires FE-02 recovery
qualification before production upgrade support is declared.

## FE-02: Coordinated backup and verified recovery

**Status: in progress; quiesced backup, restore and restore drill implemented.**

Implemented in [backup and restore](../operations/backup-and-restore.md): a backup stops
the API and general worker while `pg_dump` and the object archive are taken; its manifest
records the schema revision, per-table row counts and archive hashes; restore accepts only
an empty stack, checks hashes and row counts, and leaves schema upgrades to
`python -m modelryx.migrate`; `restore_check` verifies every stored object's size and hash
and exercises downloads, previews and item history; `drill` runs all of this in an
isolated Compose project. `run` and `schedule` add daily runs, encrypted copies in another
folder, retention, a monthly drill, and failure and overdue notices to administrators.
Remaining: reconciling restored in-flight jobs before dispatch (restored jobs currently go
through normal abandoned-job recovery), and coordinated backups with S3 storage.

[Deployment](../operations/deployment.md) uses separate PostgreSQL and object-data
volumes. Restoring either in isolation can leave verified database records pointing
to absent content or omit recently committed records.

- Define a consistency protocol using a quiesced publication window or a proven
  point-in-time strategy for database records and immutable object content.
- Produce a backup manifest containing application/schema versions, object hashes
  and sizes, backup boundaries, and completion status. Protect credentials and
  encryption keys through a separate documented recovery procedure.
- Add retention, encryption, off-host copies, failure reporting, and a documented
  recovery-point objective and recovery-time objective for each deployment class.
- Restore into an isolated target, validate schema compatibility, file integrity,
  snapshot references, authorization, and representative downloads/previews.
  Rebuild disposable indexes without modifying historical engineering records.
- Reconcile restored in-flight jobs before dispatch so a recovery does not replay
  completed external operations or publish unfinished outputs.

Acceptance: a dated restore drill from a populated backup proves the chosen
recovery objectives, detects missing/corrupt objects, and recovers working
downloads, history, and previews. A successful backup command alone is insufficient.

## FE-03: AI history privacy and embedding compatibility

**Status: in progress; history access checks and embedding isolation implemented.**

Implemented on 2026-12-01: historical messages reauthorize source references and
context, withhold untraceable or unavailable answers and navigation data, and
check recorded content snapshots. Conversation listing, bounded message paging,
owner deletion (including tool traces), and configurable inactivity retention
are available. Raw titles are withheld from history listings. Embedding responses
are validated, and AI, knowledge, and duplicate vector retrieval require a
compatible embedding-space fingerprint. Lexical retrieval remains available on
embedding failures. AI status reports compatible coverage; administrators can
request bounded rebuilding of incompatible legacy vectors.

Retained revision-index generations now support staged/resumable builds, atomic
activation and validated rollback. Qualification covers up to 1000 ready revisions
and both revision projections. Provider failures, incomplete/corrupt archives,
source changes and concurrent writes are covered by PostgreSQL-backed tests.
Larger corpora, independently published knowledge generations and production
rollout/performance qualification remain open. Durable revision refresh is now
implemented using the existing index-job table, transactional source-change
enqueueing, bounded retries, interrupted-work recovery and stale-index filtering.
Feedback/memory, evaluated activation, and optional training remain open; these
changes do not implement automatic learning.

The initial review found that conversation reads checked ownership without
reauthorizing stored sources, and legacy vector retrieval did not isolate model
identities. The implemented safeguards above address those gaps. The following
acceptance targets continue to govern broader qualification.

- Reauthorize referenced sources when reading historical messages. Redact or
  withhold stored answer text that depends on inaccessible or deleted sources;
  conversation ownership must not preserve revoked engineering access.
- Add retention, deletion, and bounded pagination for conversations/messages and
  tool traces. Keep raw query/content retention explicit and restricted.
- Version embedding spaces by provider/model, dimensions, preprocessing, and
  chunking. Restrict candidate vectors to the active compatible space; equal
  dimensions do not make two embedding models interchangeable.
- Validate embedding cardinality, ordering, finite numeric values, and dimensions;
  normalize malformed-provider failures and retain lexical operation on failure.
- Build a new generation before switching spaces, expose coverage during rebuild,
  and retain a tested rollback path. Coordinate with the knowledge-refresh work
  below rather than creating another indexing pipeline.

Acceptance: revoked/deleted sources cannot leak through history or subsequent
provider payloads; incompatible vectors are never compared; switching models and
partial/failed backfills preserve correct lexical results and explicit warnings.

## FE-04: Shared admission limits and capacity protection

**Status: AI provider admission implemented; broader capacity controls remain open.**

Shared PostgreSQL-backed provider admission now enforces deployment/actor concurrency
and daily call, input-byte and reserved output-token ceilings across API replicas
and workers. The transport bounds request/response bodies, records numeric provider
usage separately from conservative reservations, and denies dispatch if accounting
storage is unavailable. Signed caller scope, disconnect monitoring, request/tool
deadlines and administrator-managed policy are implemented. PostgreSQL-backed tests
cover independent connections, process death, quota exhaustion and access control.
See [AI capacity](../ai/capacity.md) for defaults and operational bounds.

Remaining: monetary budgets/pricing reconciliation, hard cancellation of blocking
provider I/O, non-AI request/upload/job quotas, disk watermarks, broader scheduling
fairness and production load qualification. Reserved output ceilings are not actual
provider token counts or invoice amounts; this item is not complete.

The server already has upload/extraction limits, per-address and per-account sign-in
throttling with a lockout that spares known clients
([sign-in protection](../security/sign-in-protection.md)), bounded tool calls,
and durable processing jobs. See [authentication](../../server/src/server/modelryx/api/auth.py),
[settings](../../server/src/server/modelryx/core/config.py), and [tools](../ai/tools.md).
Add shared controls for concurrent and sustained workload across API replicas.

- Define configurable request, upload-byte, active-job, and expensive-query limits
  by authenticated actor or deployment scope, plus network limits for other
  unauthenticated routes. Preserve sign-in throttling and non-disclosing errors.
- Reserve capacity before accepting expensive processing, bundle generation, or
  provider calls. Expose retryable responses and fair scheduling rather than
  allowing one user or oversized assembly to monopolize workers.
- Add disk-watermark admission checks for staging and processing workspaces;
  retain recovery capacity and avoid deleting authoritative content to free space.
- Enforce AI token/spend budgets, provider concurrency, and cancellation through
  the HTTP request, model loop, and supported downstream work.
- Make shared counters/leases safe under multiple API processes and worker restarts.

Acceptance: concurrent load across two API instances respects configured limits,
returns actionable retry information, releases abandoned reservations, and does
not exceed storage/provider budgets or starve unrelated users.

## FE-05: Reproducible release and browser-workflow qualification

**Status: proposed extension of substantial existing automated CI.**

[Platform CI](../../.github/workflows/ci.yml) already checks database-backed backend
tests, frontend type/build/lint/contracts, worker contracts/native STEP conversion,
and security scanning. The [search release evidence](../ai/engineering-search.md)
still lists production-like latency, user studies, sign-off, and defect review as
external gates. [Browser tests](../../e2e/README.md) cover sign-in, uploads of a
part, an assembly and a STEP file, the 3D preview, BOM questions, approval and release.

- Extend the browser tests to duplicate resolution, processing recovery,
  checkout/check-in, revision history, download, and assistant navigation.
  Cover supported roles and negative cases.
- Exercise keyboard navigation, focus restoration, modal behavior, small screens,
  failed requests, and stale workspace responses; extend existing accessibility
  affordances with automated checks and manual assistive-technology review.
- Add deterministic model fixtures for every adapter's tool protocol and a
  separately enabled synthetic-data provider connectivity smoke test. External
  provider outages must not make the ordinary offline suite nondeterministic.
- Publish benchmark profiles with dataset, hardware, application commit, worker
  versions, and corpus identity. Complete existing external gates without changing
  their recorded status until dated evidence is attached.
- Record dependency/known-advisory disposition, reproducible build inputs, and
  native runtime qualification for each release. Recheck the dated assessment in
  [tooling security](tooling-security.md); do not infer a current clean bill of
  health from an older review or a runtime-only dependency scan.

Acceptance: critical role/workflow scenarios pass against an isolated initialized
database and workers; release evidence identifies the exact build and includes
the required performance, usability, and security decisions.

## FE-06: Per-worker identity and credential rotation

**Status: proposed; shared-key worker authentication and transport guidance exist.**

The [worker security contract](../security/worker-security.md) explicitly uses one
shared header key and has no per-worker credential rotation API.

- Introduce registration-bound worker credentials, scoped to the permitted worker,
  callback/job operations, and deployment. Independent workers still receive no
  database credentials or unrestricted object-store access.
- Support individual revocation and controlled overlapping rotation without
  stopping every worker at once. Keep secrets out of discovery responses and logs.
- Qualify private-network/TLS deployment, and evaluate mTLS or signed requests with
  bounded timestamp/nonce replay checks where deployment requirements justify it.
- Version the SDK authentication contract and provide a limited transition path
  from shared keys without silently weakening authorization.

Acceptance: one compromised/revoked worker cannot impersonate another; forged or
out-of-scope callbacks fail; rotation completes while other workers continue jobs.

## FE-07: Complete object-storage backend integration

**Status: S3 backend available; migration tooling and lifecycle policy remain.**

Uploads, artifact publication, attachments, bundles, downloads, previews, CAD sessions,
processing, reconciliation, restore checks and purge now go through the stream-based
[StorageProvider](../../server/src/server/modelryx/services/storage.py); only
`LocalStorageProvider` maps storage keys to paths. Upload parts and preview caches live in a
separate host-local work root. [S3ObjectStorage](../../server/src/server/modelryx/services/s3_storage.py)
is the `MODELRYX_STORAGE_BACKEND=s3` backend, with multipart uploads, server-side copies and
byte-range downloads. CI runs the whole backend suite on both backends.

- Done: refactor upload, artifact publication, attachments, bundles, downloads,
  retention, and purge behind backend-neutral operations rather than local paths.
- Done: keep temporary worker/staging files local where needed, distinguished from
  authoritative object content, and publish only verified objects.
- Done: integrate S3-compatible private buckets with managed multipart retry/abort,
  checksum verification before publication, and documented least-privilege access.
  Downloads stream through the API; presigned URLs are not offered.
- Partly done: a documented local-to-S3 move (sync, then `restore_check` verifies
  every object's size and hash) with a rollback window. Still open: a migration
  manifest tool, and backup and deletion semantics coordinated with FE-02 beyond
  bucket versioning and replication guidance.

Acceptance: the same artifact lifecycle contract tests pass for local and an
isolated S3-compatible service, including interrupted uploads, missing objects,
range requests, purge, and unauthorized access. No backend switch is advertised
until the full application workflow works without shared authoritative local files.

## FE-08: Scalable observability and operational alerts

**Status: proposed extension; health, worker status, request IDs, and metrics exist.**

[Operations](../../server/src/server/modelryx/api/operations.py) already exposes
Prometheus-format metrics, queue/worker information, and approval/notification
health. Some search metrics are reconstructed from retained session histories;
they do not provide durable lifetime counters or a bounded-cost scrape strategy.

- Add bounded-cardinality counters/histograms for API latency, job queue age,
  processing stages, retries, worker timeouts, publication failures, and AI/tool
  latency, failures, token usage, and estimated cost where usage is available.
- Avoid scanning all retained histories on each metrics scrape. Separate lifetime
  operational telemetry from records that expire under product retention policy.
- Propagate correlation across API requests, durable jobs, external workers,
  indexing generations, and provider requests without logging raw engineering
  content, credentials, or unbounded identifiers as metric labels.
- Supply deployable dashboards, alerts, and runbooks for stalled jobs, missing
  heartbeats, low disk, index lag, backup failure, and provider budget exhaustion.
  Add authorized diagnostics that distinguish configuration from connectivity
  and qualified native capability; an ONLINE card alone is not proof of conversion.

Acceptance: injected failures generate attributable signals and actionable alerts;
metrics remain responsive at the agreed retained-history size, and telemetry
does not reveal sensitive content or reset silently when product history expires.

## FE-09: Assistant tool coverage and snapshot-aware conversations

**Status: proposed extension of the implemented adapter/registry/loop.**

The [tool catalog](../ai/tools.md) currently exposes search and explicit revision
lookup. Specialized deterministic handlers remain in use; model context is limited
to the new question and fresh workspace identifiers. Historical-content assistant
questions remain restricted by the current revision-based context contract.

- Add read-only BOM, where-used, deterministic comparison, document-evidence, and
  validation tools by adapting existing authorized domain services.
- Version context to include immutable content snapshots and verify selected
  occurrences belong to the specified assembly snapshot. Preserve current-workspace
  precedence and explicit ambiguity handling.
- Add owner-scoped paginated conversation listing, reopen/delete controls, and
  bounded cross-message context only after FE-03 history reauthorization is in place.
- Make citations navigable to an exact evidence/source/version and disclose
  applied filters, partial coverage, and tool failures. Evaluate claim support
  beyond merely checking that a citation ID exists.
- Add cancellation, provider usage accounting, prompt versions, and provider-policy
  controls. Move long operations to cancellable jobs if hard deadlines are required;
  the current synchronous tool deadline is cooperative.
- Integrate confirmed proposals through the existing action engine only as a
  separately gated increment with fresh authorization, state preconditions,
  idempotency, and audit. Controlled CAD editing is available for FreeCAD
  behind `MODELRYX_CAD_EDITING_ENABLED` (edit contract version 1); other CAD workers are
  a future enhancement.

Acceptance: equivalent domain and tool requests return the same authorized
evidence, historical questions cite the exact snapshot, follow-ups do not inherit
stale/unauthorized context, and provider failures retain useful deterministic paths.

## FE-10: Drawing visual revision comparison

**Status: proposed; file, text, and normalized-entity comparisons already exist.**

The [drawing comparison implementation](../../server/src/server/modelryx/comparison/service.py)
explicitly reports that visual page diff is unavailable, while exposing its
existing comparison level and structured evidence.

- Add bounded, isolated rendering of verified drawing/PDF versions and stable
  page/view matching before computing visual overlays and change regions.
- Handle page additions/removals, rotation, scale, rendering differences, fonts,
  and scans. Label OCR-derived evidence and unsupported content explicitly.
- Link every visual change to artifact hash, revision/content identity, page,
  and region. Present visual changes separately from authoritative normalized
  dimension, tolerance, GD&T, and annotation changes.
- Cache by source hashes plus renderer/algorithm versions, support cancellation,
  and expose comparison coverage and uncertainty in the existing comparison UI.

Acceptance: qualified drawing fixtures detect intended changes and tolerate
documented rendering-only differences, while text/structured comparison continues
working when visual comparison is unavailable. This is separate from displaying
native CAD annotations in the 3D preview below.

## AI knowledge refresh and learning from feedback

**Status: durable revision refresh and search/assistant-feedback review implemented; automatic learning is not implemented.**

The general worker now consumes coalesced `knowledge_index_jobs` for supported
revision, metadata, item and attached-document ORM changes. Both search projections
publish in one transaction, read current source state, and remain stale after a
failed replacement. Jobs retry up to three attempts with a cooldown, recover
interrupted claims without stealing live locked work, and expose administrator
queue diagnostics. Explicit authorized refresh requests can retry failed work.
Embedding outages publish lexical content and retry vectors within the attempt
limit. Reconciliation repairs missing projections. Retained revision generations
and atomic activation/rollback are implemented with the bounds described in
[index generations](../ai/index-generations.md). Search corrections now retain
event provenance and source versions, with private-by-default sharing, owner
editing/deletion, retention and an independent administrator review queue. Review
approval only marks readiness for evaluation; it does not activate behavior.
Revision-assistant answers also support incorrect-answer, missing-evidence and
tool-choice corrections, with sealed exchange provenance, allowlisted expected
tool schemas, current source checks and parent-conversation cleanup. Original
exchange text is only shared by explicit consent and is not copied into feedback.
Global `/ai/query` answers now support explicit opt-in private retention and the
same feedback lifecycle. Indexed projections and bounded assembly dependencies
are bound to retained answers and rechecked before review. Unretained queries
remain stateless; retained source excerpts are not duplicated. See
[feedback candidates](../ai/feedback.md). Global feedback manifests now support
1,000 source dependencies and 10,000 BOM lines within a 512 KiB manifest budget.
Batch authorization/fingerprinting and current-BOM loading are qualified against
a 1,000-revision repository fixture; review responses stay bounded while checking
every dependency. Legacy manifest/fallback rules remain supported. Higher bounds,
production latency and large-corpus/independent-knowledge-source qualification,
scoped memory, and learning evaluation/activation remain open.

Modelryx already provides configurable OpenAI, Claude, and Gemini chat adapters
and an optional read-only tool loop. These integrations do not train a model or
automatically turn conversations into reusable knowledge. Existing indexing and
search feedback provide foundations for the enhancements below.

The goal is to keep engineering knowledge current and improve interpretation and
tool selection through verified feedback, while preserving authoritative records,
authorization, and deterministic behavior.

### Knowledge refresh

- Extend existing indexing with durable work triggered by committed revision,
  metadata, and document changes. Use idempotent jobs, retries, reconciliation,
  and versioned projection activation so failed or out-of-order jobs cannot
  replace newer evidence or invalidate successful CAD publication.
- Bind indexed content to source versions or hashes and extraction, chunking,
  and embedding versions. Expose freshness, failed indexing, and partial coverage.
- Recheck current access before retrieval and provider calls. Invalidate or purge
  deleted sources and ensure permission changes take effect even before reindexing.
- Treat refreshed indexes as derived knowledge, not changes to model weights.

### Feedback and scoped memory

- Capture explicit feedback for incorrect answers, misunderstood filters, wrong
  tool choices, missing evidence, and user-corrected interpretations. Extend the
  existing search-feedback mechanism rather than adding a competing system.
- Store feedback as candidate learning examples with provenance, relevant source
  versions, the proposed correction, and review status. A positive rating or
  result click alone must not establish correctness.
- Support reviewed terminology, preferences, and successful question-to-tool
  examples scoped to the appropriate user, project, or organization. For example,
  a project may define “motor cover” as its housing classification.
- Retrieve only authorized, relevant approved memories during interpretation.
  Keep them separate from system policy and engineering evidence; memory cannot
  grant access, introduce executable tools, or override domain validation.
- Provide review, correction, expiry, deletion, and retention controls. Retaining
  raw questions or source excerpts requires an explicit data-retention policy.
- Keep factual corrections separate from terminology and preferences. A chat
  statement that a part weighs 3 kg must not overwrite its recorded mass; changes
  to engineering records require the normal authorized domain workflow.

### Evaluated improvement pipeline

```text
Question -> Tools -> Answer -> Explicit feedback
                                  |
                                  v
                       Candidate learning example
                                  |
                                  v
                    Evidence validation and review
                                  |
                                  v
                    Offline regression evaluation
                                  |
                                  v
                 Versioned activation or rejection
```

- Convert confirmed defects into reviewed regression cases with independently
  specified expected filters, tool calls, results, warnings, and evidence.
- Evaluate proposed changes to prompts, terminology mappings, examples, retrieval,
  or ranking against development data and a separate locked release corpus.
- Measure critical-filter correctness, tool selection, authorized result parity,
  citation validity, grounded claims, latency, and cost. Include ambiguous names,
  negation, unknown feature coverage, prompt injection, and revoked access.
- Automate collection, indexing, candidate evaluation, and reporting. Activate
  improvements only after defined quality and security gates and the applicable
  review policy pass; never promote raw model-generated lessons directly.
- Version active learning artifacts, record evaluation evidence, and support
  rollback. Maintain deterministic fallbacks and test all configured provider
  protocols without assuming that a prompt change transfers equally well.

### Optional model training

Consider model training only after evaluations demonstrate a persistent behavior
gap that retrieval, tool design, and reviewed examples cannot address. Any training
workflow must use curated, authorized datasets and a provider or local model that
supports it. Training is a separate, explicitly enabled process with data-use,
cost, evaluation, deployment, and rollback controls; it must not run automatically
on every conversation. Changing engineering facts should continue to be handled
through authoritative records and knowledge refresh.

### Suggested delivery order and acceptance

1. Reliable knowledge refresh and visible indexing freshness.
2. Feedback capture and a review queue for candidate examples.
3. Scoped terminology and example memory with access and retention controls.
4. Evaluated, versioned improvement activation with rollback.
5. Optional model-training experiments if measured gaps justify them.

Each increment must demonstrate source traceability, isolation of private memory,
correct handling of deleted or revoked sources, and no mutation of engineering
facts through feedback. Behavioral changes must pass the existing search release
gates and applicable tool tests before activation. Knowledge refresh must recover
from duplicate jobs, crashes, and stale events without rolling back CAD results.

See [AI design specification](../ai/design-spec.md),
[provider configuration](../ai/providers.md), [read-only tools](../ai/tools.md),
and [search reliability](../ai/engineering-search.md). This enhancement has no
committed release date.

## CAD text and annotations in 3D previews

**Status: planned; not supported by the current FreeCAD 3D preview.**

Add CAD-neutral support for displaying text and annotations in the 3D viewer, and
implement extraction for the external FreeCAD worker. Some FreeCAD annotations do
not contain a CAD shape, so the current geometry exporter omits them from the 3D
preview. The native file remains available for viewing in FreeCAD. TechDraw PDF
export is a separate feature and does not add annotations to the 3D preview.

The enhancement should cover:

- FreeCAD annotation labels (`App::Annotation`), Draft text and labels, and Draft
  linear and angular dimensions, including their lines, arrows and displayed values.
- Text content and formatting, placement and orientation, visibility, scale,
  color, alignment, and parent and child relationships, using native information
  where available. Do not invent missing values or silently display unsupported
  annotations as accurate.
- A CAD-neutral worker output and viewer representation that supports selection,
  visibility controls and fit-to-view without tying the platform to FreeCAD.
- Diagnostics for annotations that cannot be represented faithfully, while
  retaining the rest of the preview.
- Tests for text, multiline labels, dimensions, placements in different planes,
  hidden items, nested groups, and viewer selection and fit. Include a FreeCAD
  fixture containing Draft objects and annotations.

Rendering fidelity and supported fonts should be documented as part of the
implementation. This enhancement has no committed release date.
