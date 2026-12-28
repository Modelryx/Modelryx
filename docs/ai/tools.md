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
MODELRYX_AI_TOOL_MAX_ROUNDS=4
MODELRYX_AI_CITATION_WARNINGS_ENABLED=true
# L1: check the cited claims the rule check cannot judge with one extra model call
MODELRYX_AI_CLAIM_VERIFIER_ENABLED=true
# L1: give the model published knowledge that matches the question before its first turn
MODELRYX_AI_KNOWLEDGE_GROUNDING_ENABLED=true
MODELRYX_AI_KNOWLEDGE_GROUNDING_LIMIT=3
MODELRYX_AI_CHAT_STREAMING_ENABLED=true
MODELRYX_AI_TOOL_TIMEOUT_SECONDS=30
# Claude only: auto, always or never force the first tool call (see below)
MODELRYX_AI_CHAT_FORCED_TOOL_CHOICE=auto
```

A round is one model turn. With the default of 4 rounds the model can call tools in three
turns and must answer in the fourth: the tool results before its last turn say so, so it
answers from the evidence it has instead of being cut off. If it still calls a tool there,
the answer falls back to the tool summaries with the warning "Tool round limit reached".
The default was 3 until December 2026; an `.env` that sets 3 keeps the old limit.

Until December 2026 the feature was disabled by default; existing `.env` files that set
`MODELRYX_AI_TOOL_CALLING_ENABLED=false` keep it off. The existing workspace assistant uses the same
`POST /api/v1/ai/assistant/messages` endpoint and message/context body. Eligible
requests return the existing response fields with `intent: "TOOL_ASSISTED"`.
References and navigation actions come from server tool results, never model prose. With a
model answer, only the references whose part number the answer names are kept (all of them
when it names none), so parts a search returned but the answer ruled out are not linked.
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
| `get_item_revision` | Explicit `item_id` and `revision_id` UUIDs | Recorded revision metadata excerpt (including uploaded fields such as supplier and finish), content snapshot identity and truncation |
| `get_where_used` | Explicit `item_id`, `revision_id`, `scope` (`current` or `released`), and optional `depth` (1–5, default 5) | Up to 12 readable assembly revisions, direct or indirect usage, grouped quantities, traversal warnings and truncation |
| `get_bom` | Explicit `item_id` and `revision_id` of an assembly | Total occurrence count and up to 25 component rows (IDs, part number, name, revision, quantity), truncation |
| `get_revision_history` | Explicit `item_id` | Up to 25 readable revisions, newest first, with lifecycle state, processing state, release and creation dates |
| `get_item_properties` | Explicit `item_id`, `revision_id`, optional `features` (hole, fillet, chamfer, extrusion, revolution, pocket, pattern, thread, slot, boss, rib; up to 12) | Recorded material and, per requested feature, count and presence (`present`, `absent` or `unknown`; unknown never means zero) |
| `get_processing_status` | Explicit `item_id` and `revision_id` | Latest processing/validation job: type, state, stage, recorded errors (with error code and fix suggestion), native source files, recommended action, `fix_plan` (code, title, `owner` you/administrator, `retryable`, numbered steps for the revision's CAD system), and for a succeeded job `metadata_issues` from the validation rules, each with steps; see [fix guidance](assistant.md#validation-fix-guidance-l2) |
| `find_similar_parts` | Explicit `item_id` and `revision_id` | Up to 10 readable revisions ranked by stored metadata-embedding similarity (no model call); empty when the AI index has no vectors |
| `get_drawing_annotations` | Explicit `item_id` and `revision_id`, `focus` (`summary`, `dimensions`, `tolerances`, `notes`, `title_block`; default `summary`), optional `values_mm` (up to 5 lengths) and `kinds` on the 3D model (such as `position`, `datum`; up to 10), and `view`, the name of a view of the CAD file | Recorded drawing files and sheet counts, entity counts by type, up to 40 matching dimensions/tolerances/GD&T frames (value, unit, tolerance, sheet, view, symbol), notes or title-block text, the verified tolerance count (null when coverage is incomplete), and in `model_annotations` the counts and up to 40 matching dimensions, tolerances, datums and notes on the 3D model (kind and text as in the CAD file; null when there are none), and in `cad_views` the views of the CAD file; with `view`, only what is in that one; or the reason nothing is recorded; see [drawing questions](assistant.md#drawing-and-pmi-questions-l2) |
| `get_revision_insights` | Explicit `item_id` and `revision_id` | Notes on the revision after upload: `LIKELY_DUPLICATE` (unreviewed exact, engineering or likely duplicate candidates the user can read), `STANDARD_PART_EXISTS` (a preferred or approved library part with the same sizes or CAD name), `MISSING_MATERIAL` (a part with fresh geometry and no material), `FEATURE_MISMATCH` and `MATERIAL_MISMATCH` (at least 75% of three or more parts with a similar shape and size differ), each with severity, message and related revisions, plus what was checked or skipped; see [insights on upload](assistant.md#insights-on-upload-l3) |
| `find_similar_shapes` | Explicit `item_id` and `revision_id` of a part, `limit` 1-20 (default 10), `similar_size` (default false) | Up to 20 readable current part revisions with a shape score of at least 0.7 from recorded geometry (proportions, fill, compactness, face count, feature mix), score components, size ratio, the source signature, or the reason the part cannot be compared; see [shape similarity](assistant.md#shape-similarity-l2) |
| `analyze_change_impact` | Explicit `item_id` and `revision_id` | Current assemblies using the revision and released assemblies using the production revision (up to 12 each, direct/indirect, quantities), open engineering changes, pending approvals and active checkouts (up to 10 each), newer revisions, `coverage` (`complete` or `partial`), warnings; see [change impact](assistant.md#change-impact-analysis-l2) |
| `find_standard_parts` | Optional `class_name` (class code or name; subclasses included), `filters` (up to 10: `attribute` key or label with `equals`, `one_of`, `min`/`max` in the attribute's unit, or `contains`), `standard_statuses`, `include_non_standard` (default false), `text`, `limit` 1-20 (default 10) | Readable classified parts, Preferred first then Approved, unrated, Restricted, Obsolete: part number, revision, class path, status and attribute values, the total and the filters applied; the class list when `class_name` matches no class or several; see [part classification](../architecture/part-classification.md) |
| `set_3d_view` | `parts` (what to `do` with parts described by names, states, materials or a change), `section`, `explosion`, `color_by`, `look_from`, `fit`, `check_clashes`, `show_pmi` (kinds of dimensions and tolerances, empty for all), `hide_pmi`, `show_cad_view` (a view of the CAD file, by its name) | Changes the picture of the 3D model that the user has open, with undo. Offered only on a page with a 3D view, not to the MCP server. See [viewer control](viewer-control.md) |
| `search_documents` | `query` (2-500 characters), `limit` 1-10 | Indexed revision text (titles, descriptions, notes, extracted metadata) matching a free-text question, rechecked for read access; replaces the Ask Modelryx page's former question mode |
| `search_knowledge` | `query` (2-500 characters), optional `source_types` (knowledge source types such as `PROCEDURE`, `STANDARD`, `KNOWN_ISSUE`, `BEST_PRACTICE`, `CHANGE_NOTICE`; up to 10), optional `item_id`, `limit` 1-10 | Knowledge-layer passages (published knowledge and indexed revision records) with source type, title, section/page, lifecycle state, authority and an 800-character excerpt, authorized per source; see [knowledge grounding](#knowledge-grounding-and-the-claim-verifier-l1) |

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
   in the cited results. A value in a comparison sentence ("heavier", "a difference of") may
   also be the difference of two cited values. Not checked: "revision ID" and "revision I"
   (no revision code), part numbers and lifecycle states in a negated or empty-result sentence
   ("Released assemblies were not checked", "a search for OSP-1005 returned no passages"),
   where-used scopes ("current (working)", "released-scope"), and densities or areas
   ("2,700 kg/m³", "5 mm²").
   A sentence without a citation uses the next citation on its line; a
   list or table line uses the nearest cited line above it. When a claim fails, the answer is
   kept but gets the warning "N cited statement(s) could not be matched to their evidence;
   check the linked sources." The check is stored with the message as `citation_check`
   (claims checked, claims supported, the failing claims and why: `unsupported` when no
   evidence states the fact, `miscited` when other evidence does). Counts, comparisons,
   materials and free text are left to the model claim verifier (L1, below), which adds its
   unsupported claims to the same warning.
   `MODELRYX_AI_CITATION_WARNINGS_ENABLED=false` hides the warning but keeps the record.
8. Persist validated arguments, status, duration and bounded reference summaries
   for each executed or rejected call, plus the existing assistant audit event.

OpenAI uses function calls and tool messages; Claude uses tool_use/tool_result
blocks; Gemini uses functionCall/functionResponse parts. Gemini continuation
content, including thought signatures, is preserved. The adapter translates
protocols; only the server registry selects executable handlers.

Limits apply per message: at most six calls, four model turns (including a final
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

## Knowledge grounding and the claim verifier (L1)

The knowledge layer (`knowledge_sources`, `knowledge_chunks`; see
[knowledge refresh](knowledge-refresh.md)) holds published engineering knowledge
(procedures, standards, known issues, best practices, change requests and notices,
engineering documents, published through `POST /api/v1/knowledge/sources`) and each
revision's indexed record. Answers use it in two ways:

- **Grounding.** Before the model's first turn, the server searches published knowledge
  (not revision records, which the structured tools read with exact values) for the
  question, keeps up to `MODELRYX_AI_KNOWLEDGE_GROUNDING_LIMIT` passages (default 3) that
  share at least two of the question's terms, and adds them to the prompt as evidence `T1`
  under `knowledge`. The execution is recorded as `search_knowledge` with
  `"automatic": true`. The first model turn still has to call a tool, and when the model
  produces no valid answer, grounded passages alone are never shown as one (the answer says
  no verified result is available). Requests to change records and assembly impact
  questions are not grounded. `MODELRYX_AI_KNOWLEDGE_GROUNDING_ENABLED=false` turns
  grounding off; the `search_knowledge` tool stays available.
- **The `search_knowledge` tool**, for how-to, policy, known-problem and change-reason
  questions, optionally narrowed by source type or item.

Every passage is authorized per source (withdrawn, superseded, stale and internal sources are
never returned) and rechecked with its content hash before the answer is returned: a changed,
withdrawn or stale source invalidates the answer like a changed revision. Passages tied to a
revision also link to it. The response lists the passages the answer cites in `sources`
(`evidence_id`, `source_id`, `chunk_id`, `source_type`, `title`, `section`, `page`,
`lifecycle_state`, `item_id`, `revision_id`); the panel shows them under the answer with the
source type and a draft label. With no chat provider, an unmatched question asked with nothing
open lists matching knowledge passages, quoted, beside the indexed revisions.

**Claim verifier.** After the rule check above, one structured model call
(`modelryx.assistant.claim_verifier`, a fixed system prompt, schema `record_claim_verdicts`)
receives up to 12 cited claims that the rule check did not already flag, with the evidence they
cite (6,000 characters per evidence ID), and returns `supported`, `unsupported` or
`not_checkable` for each. The rule check's result always stands; the verifier can only add
unsupported claims, which count toward the same warning. The record is stored as
`citation_check.model_check` (`status` `checked`, `skipped` or `unavailable`, claims checked
and supported, the unsupported claims with the model's reason). The call is skipped when fewer
than three seconds of the tool deadline remain, and a provider error, timeout or unusable
reply leaves the answer unflagged (`unavailable`). It uses one provider call per model answer
that has claims to check; `MODELRYX_AI_CLAIM_VERIFIER_ENABLED=false` turns it off.

## Proposal tools (L4)

Ask Modelryx also offers `propose_item_update`, `propose_change_request` and
`propose_review_request` to designers when
`MODELRYX_AI_ASSISTANT_ACTIONS_ENABLED` is true (default). They create a pending
[controlled action](controlled-actions.md) proposal and return it as evidence; they never apply
it. The user confirms or cancels it in the panel. The MCP server and evaluations never offer them.

When [controlled CAD editing](../workers/cad-editing.md) is on (`MODELRYX_CAD_EDITING_ENABLED`),
designers also get `get_cad_parameters` (the editable dimensions and material of a working part
revision), `propose_cad_edit` (prepares the `edit_cad_parameter` action) and `propose_drawing` (prepares
the `make_drawing` action).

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
