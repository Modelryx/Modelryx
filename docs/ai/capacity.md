# Shared AI provider capacity

Provider admission applies to the common HTTP transport used by chat, structured
answers, tool turns and embeddings. PostgreSQL coordinates all API replicas and
general workers using the same application database. It does not change worker
authentication, CAD processing or engineering records.

## Default policy and management

The fixed version-1 defaults are:

| Limit | Deployment | Authenticated actor |
| --- | ---: | ---: |
| Concurrent provider calls | 4 | 2 |
| Admitted calls per UTC day | 10,000 | 2,000 |
| Request-body bytes reserved per UTC day | 1 GiB | 256 MiB |
| Output-token ceilings reserved per UTC day | 10,000,000 | 5,000,000 |

Each provider body is limited to 256 KiB and each response to 4 MiB by default.
The largest supported request is 4 MiB, and the largest configurable response is
16 MiB. Encoding rejects oversized/deep structures before dispatch; responses are
read with a byte bound. Rejected bodies and provider output text are not stored in
the capacity ledger.

`GET /api/v1/ai/capacity` returns the effective shared policy and current UTC-day
reservations. `PUT /api/v1/ai/capacity` replaces that policy and requires an
administrator. Read the current policy, edit the desired fields and submit the
complete policy object. Counts must be integers, actor limits must fit deployment
limits, and concurrency is bounded to eight calls. Policy changes require all
current calls to finish; an overlapping change returns 409. Updates persist in
`application_settings` and create immutable audit events. They do not reset usage.
All replicas read the same persisted policy; environment variables do not seed
different per-process daily quotas.

Server settings, also forwarded by Compose, are:

- `MODELRYX_AI_PROVIDER_LIMITS_ENABLED=true`: enable shared admission and quota
  accounting. Disabling it bypasses the shared policy; all replicas must use the
  intended deployment setting. The absolute transport size bound remains.
- `MODELRYX_AI_PROVIDER_MAX_CALLS_PER_REQUEST=12`: maximum attempted provider calls
  within one HTTP request, including internal tool/embedding calls.
- `MODELRYX_AI_PROVIDER_REQUEST_DEADLINE_SECONDS=120`: cooperative request deadline.
- `MODELRYX_AI_PROVIDER_MAX_RETRIES=2`: retries of a provider call answered with HTTP 429 or 5xx, waiting as `Retry-After` says or backing off 1, 2, 4 ... seconds, never past the request deadline.
  Existing provider I/O timeouts and tool-loop deadlines also apply.

## Admission, recovery and caller scope

Admission reserves quotas before dispatch and takes a deployment slot plus an
actor slot. Saturation returns 429 with `Retry-After`; unavailable accounting
storage denies provider dispatch with 503. Oversized request bodies return 413.
The local connection guard and database statement timeout bound admission work.
Daily reservations use database UTC time and survive API/worker restarts.

Authenticated actor identity comes from the signed bearer token, matching endpoint
header selection. Endpoints still perform their normal live-account and role
checks. Request IDs or JSON arguments cannot select a different budget owner.
Only a pseudonymous actor hash is stored in the reservation ledger; background
workers share the separate `system` actor allowance. This bounds a single actor's
concurrency but is not a FIFO scheduler or a complete abuse-prevention system.

Slots are session advisory locks on dedicated short-lived database connections.
Normal completion/failure releases them; process/connection death releases them
when PostgreSQL observes the disconnect. Reservations are **not refunded** on
failure or process death because the provider may have accepted the request.
Completion records distinguish transport success/failure without retaining prompts,
responses, keys, URLs or provider error bodies. A lost completion record leaves
the conservative reservation intact.

Disconnects and request cancellation prevent starting new provider calls/tool
rounds. Remaining request time is passed into provider I/O and tool work. A blocking
network operation already in progress cannot be forcibly cancelled by this
cooperative mechanism; it ends through its I/O timeout or completion. Hard deadlines
for long work still require separately cancellable jobs.

## Quotas and reported usage

`reserved_today` reports admitted calls, encoded input bytes and reserved output
ceilings. Chat reserves the configured maximum output-token ceiling on each call;
embeddings reserve input bytes and calls but no generated-output token ceiling.
Unknown failures keep the full reservation. These are admission units, not an
exact tokenizer count, a price calculation or a guarantee about a provider invoice.
Model-specific monetary limits and pricing reconciliation remain unfinished.
Use the provider's own spend controls for a provider-side financial boundary.

Numeric usage fields returned by providers are retained separately in the
reservation's `usage_json`, without converting absent usage into zero
or treating it as permission to refund quotas. The transport keeps recognized
native fields rather than assuming all vendors count cache/reasoning tokens in
the same way. See the official [OpenAI usage response](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/list),
[Claude Messages](https://platform.claude.com/docs/en/api/messages/create) and
[Gemini usage metadata](https://aistudio.google.com/api-reference/generate-content).
Capacity management and audit reads require an administrator.

## Reservation ledger

Each admitted provider call is one row in `ai_capacity_reservations`: the pseudonymous
actor hash, call kind, reserved input bytes and output-token ceiling, request id and
`reserved_at`, plus `completed_at`, `outcome`, `duration_ms` and `usage_json` once the call
ends. A row with no completion is a call that is still running or whose completion record
was lost; it keeps its full reservation. Daily sums read only the current UTC day through
the `reserved_at` and `(actor_hash, reserved_at)` indexes, so admission cost does not grow
with history. The table is kept independently of conversation deletion and has no automatic
retention yet; rows older than the current UTC day no longer affect admission.

Migration `0002` moved earlier `ai.provider.reserved` and `ai.provider.completed` audit
records into this table, so usage already reserved today carried over. Policy changes remain
`ai.capacity.policy` audit events.

The suite exercises independent database connections, quota races, provider
failures, caller process exit, disconnects, deadline propagation, bounded bodies,
policy repair and access control. Large-deployment load qualification, non-AI
request/upload/job admission, disk watermarks and monetary spend enforcement are
remaining FE-04 work.
