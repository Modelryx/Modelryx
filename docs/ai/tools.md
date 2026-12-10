# Read-only AI tools

OpenAI, Claude, Gemini, and compatible chat gateways can propose calls to a shared
server-owned engineering tool catalog. Modelryx validates and authorizes each call;
models never receive database or worker access.

## Enable and use

Tools are on by default: configure a [chat provider](providers.md) and restart the
backend, and the assistant starts using them. Without a provider (or when policy blocks
it) the deterministic assistant answers as before. To keep the deterministic assistant
only, set `MODELRYX_AI_TOOL_CALLING_ENABLED=false`.

```dotenv
MODELRYX_AI_TOOL_CALLING_ENABLED=true
MODELRYX_AI_TOOL_MAX_CALLS=6
MODELRYX_AI_TOOL_MAX_ROUNDS=3
MODELRYX_AI_CITATION_WARNINGS_ENABLED=true
MODELRYX_AI_CHAT_STREAMING_ENABLED=true
MODELRYX_AI_TOOL_TIMEOUT_SECONDS=30
# Claude only: auto, always or never force the first tool call (see below)
MODELRYX_AI_CHAT_FORCED_TOOL_CHOICE=auto
```

Until December 2026 the feature was disabled by default; existing `.env` files that set
`MODELRYX_AI_TOOL_CALLING_ENABLED=false` keep it off. The existing workspace assistant uses the same
`POST /api/v1/ai/assistant/messages` endpoint and message/context body. Eligible
requests return the existing response fields with `intent: "TOOL_ASSISTED"`.
References and navigation actions come from server tool results, never model prose.
No database migration is needed; executions use `ai_tool_executions`.

Example body (replace the UUIDs with readable records, or omit item context for search):

```json
{
  "message": "Find aluminum parts heavier than 2 kg and describe the best match",
  "context": {}
}
```

Searches, item summaries, and otherwise unclassified questions use the tool loop.
Deterministic BOM, where-used, viewer, comparison, feature/material, and validation
handlers still answer the questions they recognize when the context they need is open
in the revision workspace. When that context is missing (for example “What material is
KST-1001 made of?” or “How many fillets does KST-1001 have?” with no item open), the
question goes to the tool loop instead of a “open a revision” suggestion.
With tools enabled, a question such as “Find aluminum parts heavier than 2 kg and
list the released assemblies that use them” can combine search and where-used in
one workspace assistant request. Where-used questions without item context can
also use the tool endpoint. With tools disabled, open a revision and ask which
current or released assemblies use it.

Since AI-05, assembly impact is asked in the assistant conversation itself, from
any page with no part open: "Which assemblies use PF-100?" or "Which released
assemblies use PF-100?". A part number named verbatim in the question (matched
case-insensitively) is checked without a chat provider or an AI index; the answer
has intent `ASSEMBLY_IMPACT` and an `assembly_impact` object (`scope`, `coverage`,
`matches`) with the grouped evidence described below. A description ("Which
assemblies use aluminum housings?") runs the scoped search-then-where-used tool
loop when tools are available; otherwise the assistant asks for the exact part
number. The legacy API, kept for API clients and the pilot benchmark, uses
`POST /api/v1/ai/query` with `question` and `assembly_scope`
(`current` or `released`). For exact lookup, set `assembly_lookup` to
`part_number` and put only the part number in `question`. The selected scope
applies to the parent assemblies. Each
where-used call must use an exact revision returned by an earlier search. The
answer links to the inspected revisions and flags unchecked search matches.
The page groups assembly links and recorded quantities by the exact part revision.
`assembly_impact_matches` contains that grouped evidence. A `null` usage check
means the revision was unchecked. A completed check with an empty assembly list
has its own coverage flag, which distinguishes a scoped zero from a partial result.
The server describes the verified findings and skips further model turns once
all matches are checked and the tools report no limits.
The response reports `assembly_impact_coverage` with unique retrieved and checked
revision counts. `complete` means all retrieved matches were checked and the
tools reported no coverage limits. `partial` signals unchecked matches or a
reported limit. `unverified` means no search evidence passed verification.
Assistant questions are kept as the user's conversation history. Legacy
`POST /api/v1/ai/query` calls are stateless unless they set `retain_for_feedback`.
Searching by description requires a chat provider and limits that allow at least
two calls and two model turns.

If chat is unconfigured, supported requests continue through the deterministic
assistant. Runtime provider failure returns available verified tool summaries and
a warning; it does not execute another provider or mutate engineering records.

## Tool catalog

| Tool | Arguments | Result |
| --- | --- | --- |
| `search_items` | `request`: existing search contract with limit 1–20, offset 0–1000, no similarity or facets | Readable revisions, recorded material/mass/dimensions, applied request, total, warnings, coverage and truncation |
| `get_item_revision` | Explicit `item_id` and `revision_id` UUIDs | Recorded revision metadata excerpt, content snapshot identity and truncation |
| `get_where_used` | Explicit `item_id`, `revision_id`, `scope` (`current` or `released`), and optional `depth` (1–5, default 5) | Up to 12 readable assembly revisions, direct or indirect usage, grouped quantities, traversal warnings and truncation |
| `get_bom` | Explicit `item_id` and `revision_id` of an assembly | Total occurrence count and up to 25 component rows (IDs, part number, name, revision, quantity), truncation |
| `get_revision_history` | Explicit `item_id` | Up to 25 readable revisions, newest first, with lifecycle state, processing state, release and creation dates |
| `get_item_properties` | Explicit `item_id`, `revision_id`, optional `features` (hole, fillet, chamfer, extrusion, revolution, pocket, pattern, thread, slot, boss, rib; up to 12) | Recorded material and, per requested feature, count and presence (`present`, `absent` or `unknown`; unknown never means zero) |
| `get_processing_status` | Explicit `item_id` and `revision_id` | Latest processing/validation job: type, state, stage, recorded errors, native source files, recommended action |
| `find_similar_parts` | Explicit `item_id` and `revision_id` | Up to 10 readable revisions ranked by stored metadata-embedding similarity (no model call); empty when the AI index has no vectors |
| `search_documents` | `query` (2-500 characters), `limit` 1-10 | Indexed revision text (titles, descriptions, notes, extracted metadata) matching a free-text question, rechecked for read access; replaces the Ask Modelryx page's former question mode |

The search request defaults to 20 records. Unknown properties, actor/tenant
arguments, invalid IDs, unsupported options and excessive values are rejected.
Exact filters are passed to the existing engineering-search executor with the
authenticated principal. Revision lookup uses `readable_item_revision`.
Search revision selection retains the existing executor's semantics; the applied
request and returned revision codes identify its scope. No new “latest released”
policy is implied.

An example model call is:

```json
{
  "name": "search_items",
  "arguments": {
    "request": {
      "entity_type": "part",
      "filters": {
        "material": {"family": "aluminum"},
        "mass_kg": {"gt": 2}
      },
      "limit": 20
    }
  }
}
```

## Execution and evidence

1. Authenticate and check conversation ownership through the existing endpoint.
2. Resolve and authorize item/assembly context before sending IDs to the provider.
3. Advertise only registered tools; require a tool on the initial model turn.
   Claude Opus 5.5, Sonnet 5.5, Fable 5.1+ and Mythos 5.1+ reject forced tool use
   (`tool_choice` `any`/`tool`) with HTTP 400, so for those models (and later ones) the
   adapter sends `auto` and a fixed system instruction to call a tool first. The server
   still shows no model text without valid evidence citations.
   `MODELRYX_AI_CHAT_FORCED_TOOL_CHOICE=always|never` overrides the choice by model name.
4. Validate the call envelope and arguments. Execute allowed handlers serially
   with the server's principal; invalid calls receive a bounded generic error.
5. Issue evidence IDs (`T1`, `T2`, …) for successful results and return native
   provider tool-result messages. Dependent calls can use previous result IDs.
6. Recheck source visibility and snapshot identity before later provider calls and
   before returning an answer. For where-used, recheck the authorized paths behind
   the result, including when reopening retained evidence or reviewing its feedback.
   Source changes invalidate the answer and references.
7. Return generated text only when its citation IDs refer to available evidence;
   otherwise use deterministic tool summaries. With no evidence at all (for example a
   request to delete or release a record), the answer says the assistant is read-only.
   Then check each cited claim against the evidence it cites (AI-11,
   `modelryx.assistant.citation_check`): part numbers, values with units (converted between
   mm/cm/m and kg/g, allowing for rounding), revision codes and lifecycle states must appear
   in the cited results. A sentence without a citation uses the next citation on its line; a
   list or table line uses the nearest cited line above it. When a claim fails, the answer is
   kept but gets the warning "N cited statement(s) could not be matched to their evidence;
   check the linked sources." The check is stored with the message as `citation_check`
   (claims checked, claims supported, the failing claims and why: `unsupported` when no
   evidence states the fact, `miscited` when other evidence does). Counts, comparisons,
   materials and free text are not checked, so this is a floor on unsupported claims, not
   proof of entailment; a model-based verifier is planned for L1.
   `MODELRYX_AI_CITATION_WARNINGS_ENABLED=false` hides the warning but keeps the record.
8. Persist validated arguments, status, duration and bounded reference summaries
   for each executed or rejected call, plus the existing assistant audit event.

OpenAI uses function calls and tool messages; Claude uses tool_use/tool_result
blocks; Gemini uses functionCall/functionResponse parts. Gemini continuation
content, including thought signatures, is preserved. The adapter translates
protocols; only the server registry selects executable handlers.

Limits apply per message: at most six calls, three model turns (including a final
answer), 16,000 serialized argument characters per call and 48,000 serialized
result characters. A request with too many calls is stopped before that batch
executes. Duplicate call IDs are rejected. Exhausted limits return summaries with
an explicit incomplete-results warning.

The wall-clock deadline stops new provider/tool work, and provider timeouts are
capped by the remaining budget. Tool SQL statements have a transaction-local
timeout of at most ten seconds and the remaining budget at tool start. These are
cooperative limits: an in-flight synchronous handler or source verification can
finish after the orchestration deadline. No automatic retry occurs.

The loop uses the new question and fresh workspace context, not stored
conversation text, as model input. It supports dependent calls within that request.
Since AI-06 the prompt also carries `previous_turns`: the conversation's recent turn
states as validated requests, tool arguments and evidence IDs (no question or answer
text), so the model can resolve follow-ups such as "those" or "it"; facts must be read
again through tools (see [follow-up questions](assistant.md#follow-up-questions-ai-06)). Results and questions
sent to providers remain subject to the deployment's engineering-data policy.

## Extending the catalog

Add a strict argument model, description, and handler to
`assistant/tools.py`. Handlers must return bounded structured evidence with
server-issued references and snapshot identities, enforce existing visibility,
and avoid commits, mutations, generated SQL, arbitrary URLs and native commands.
Add authorization, error, bounded-result and provider round-trip tests before
advertising the tool, and add the tool to the table above (`server/tests/test_ai_docs.py`
checks that the table matches the registry). Revision comparison (which stores a comparison
record), validation-rule results and confirmed writes are not registered. The BOM, history, properties,
processing-status and similar-parts tools reuse the deterministic assistant's handlers,
so both paths give the same facts.
