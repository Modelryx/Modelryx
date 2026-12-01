# Durable knowledge refresh

Source changes enqueue a coalesced revision refresh in the same PostgreSQL
transaction. Supported writes through the application session cover revision
metadata/state, metadata extraction, new content snapshots, item identity fields,
attachments and attached artifacts, and terminal processing-job diagnostics.
Bulk SQL or direct database edits bypass ORM events and are not supported change
notifications. Reconciliation repairs missing/stale projections without an active
or terminal failed job; deliberate refresh requests are available for repair.

The general processing worker runs at most one index job per loop, after normal
processing work, and maintains its heartbeat during provider requests. CAD
publication queues work without waiting for providers. The queue uses the existing
`knowledge_index_jobs` table; no schema replacement or migration is required.

Enqueueing uses a transaction advisory lock per revision. A source change while a
job runs creates a pending successor. Workers claim with `SKIP LOCKED`, fence old
attempts, and read the latest revision under a row lock. Both legacy AI documents
and knowledge chunks are committed together. Manual indexing uses the same source
row lock. These locks can delay edits during indexing; provider request timeouts
still apply. Routine refresh publishes per revision. Separate
[retained revision generations](index-generations.md) support corpus activation
and rollback with coverage, source and integrity checks.

Changes mark old projections stale in the source transaction. Default knowledge
search, legacy AI retrieval and duplicate vector retrieval exclude stale evidence.
Deleted/inactive item sources are also denied during live knowledge authorization,
including searches explicitly requesting stale content. A failed replacement
rolls back both projections. Provider outages can publish current lexical content
while vector generation is retried; engineering publication stays successful.

Retries have a 30-second cooldown and stop after three attempts. Periodic worker
maintenance recovers abandoned claims older than `MODELRYX_PROCESSING_STALE_SECONDS`
while skipping jobs still locked by a live transaction. Terminal failures remain
visible and require an explicit refresh. Server diagnostics identify job UUIDs
without recording provider bodies as queue errors.

- `GET /api/v1/knowledge/index-jobs?limit=20&offset=0`: administrator-only queue
  counts and bounded job diagnostics.
- `POST /api/v1/knowledge/revisions/{id}/refresh`: authorized engineer/reviewer/admin
  refresh request; returns 202 and coalesces with a pending request. Use it to retry
  a terminal failure after correcting the cause.
- `GET /api/v1/ai/status`: pending/running and failed refresh counts plus embedding
  coverage. Failure warnings count only the latest job for each source, so a new
  explicit retry clears its superseded failure warning. The administrator queue
  retains historical failed attempts. The AI page warns when refresh work is
  pending or needs attention.

No source facts are changed by refresh jobs. Retained generation archives are
immutable snapshots; later refreshes use the active model but do not rewrite those
archives. Source changes therefore make old snapshots ineligible for rollback.
Feedback review, scoped learning memory and model training remain unfinished.
