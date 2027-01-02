# Assistant

This document describes the implemented, context-aware assistant and its read-only command boundary.
The phase labels below identify delivery increments; they are not separate runtime architectures.
For what users can ask, see the [Ask Modelryx user guide](user-guide.md).

## Status

How a question is answered today (December 2026):

- **No chat provider configured** (or policy blocks it): deterministic intents and handlers
  answer every question they recognize. Anything else gets a `GUIDANCE` answer with suggested
  phrasings, never an error status (see [below](#questions-outside-the-supported-intents)).
- **Chat provider configured:** read-only tool calling is on by default
  (`MODELRYX_AI_TOOL_CALLING_ENABLED=true`). Searches, item summaries, unrecognized questions and
  questions whose context is missing go to the [tool loop](tools.md); deterministic handlers
  still answer the questions they recognize when the context they need is open.
- Model answers must cite server-issued evidence IDs, and each cited claim is checked against its
  evidence (AI-11, see [tools](tools.md#execution-and-evidence)).
- Follow-up questions build on the previous answer of the same conversation (AI-06).
- One **Ask Modelryx** panel serves every page; `/ai` shows the same conversation full size
  (AI-05). The panel's **Guide** view lists example questions from the user guide.

| Sub-phase | Status |
| --- | --- |
| 3.1A Assistant foundation | Implemented |
| 3.1B Embedded assistant UI | Implemented |
| 3.2 Revision intelligence | Implemented |
| 3.3 Relationship intelligence | Implemented |
| 3.4 Search integration | Implemented |
| 3.5 Validation assistant | Implemented |
| 3.6 Viewer-aware assistant | Implemented |
| 3.7 Controlled actions | Implemented: [controlled actions](controlled-actions.md) the assistant prepares and the user confirms |

## Phase 3.1A implementation

Phase 3.1A establishes a context-aware, read-only assistant boundary without making an AI provider
part of Modelryx domain logic. The API is available at `POST /api/v1/ai/assistant/messages` and
accepts an optional conversation UUID, a user message, and a strict `AssistantContext` containing
only validated identifiers. Unknown context properties are rejected.

The initial deterministic intent allowlist supports:

- `ITEM_SUMMARY`, executed by the read-only `get_item` tool;
- `ITEM_METADATA`, executed by the read-only `get_item_metadata` tool.

Both tools resolve the current item and revision on the server and apply the existing revision
visibility policy. Context identifiers do not grant access. The tools return structured references
and navigation actions in addition to a concise answer. Missing material is reported as missing and
is never inferred.

Migration `0032_phase31a_assistant` creates separate assistant persistence:

- `ai_conversations` stores user-owned workspace conversations;
- `ai_messages` stores user and assistant messages with a context snapshot per message;
- `ai_tool_executions` stores the allowlisted tool, validated arguments, status, latency, and a
  bounded structured result summary.

Assistant message handling also records a normal Modelryx audit event and returns the request trace
identifier. `GET /api/v1/ai/assistant/conversations/{conversation_id}` returns conversation history
only to its owner.

The foundation does not depend on a configured LLM. Authoritative Modelryx data produces useful
answers deterministically. A configured provider adds the read-only [tool loop](tools.md) without
becoming the source of engineering truth: facts still come only from tool results.

## Current limitation

The assistant never changes a record itself. With a provider, it can prepare
[controlled actions](controlled-actions.md) (an item's name, description or category; a draft
engineering change) for designers, which change nothing until the user presses Confirm. Other
requests to change records get a read-only answer.

## Questions outside the supported intents

The assistant never rejects a question with an error status. When no deterministic intent matches:

- If AI tools are enabled and a chat provider is configured, the question goes to the
  [tool loop](tools.md), as before.
- Otherwise the response has intent `GUIDANCE`: a short answer that says why the question could not
  be answered and up to four `suggestions`, which are supported phrasings ranked by word overlap
  with the question and filtered to the current context (no item open, part, assembly, selected
  component). The UI shows them as buttons that ask the suggested question. Requests to change
  records ("Delete this part") are answered with a read-only note.

Understood questions that do not fit the context (no revision open, viewer commands on a part,
nothing selected, unsupported feature-search filters) are answered the same way instead of with
422 or 409. The execution is stored as `suggest_questions` with the offered suggestions. Request
validation errors (unknown context fields, empty message) and not-found or access errors keep
their status codes. Every phrasing in `assistant/suggestions.py` is tested to route to a
deterministic intent.

## One assistant entry point (AI-05)

Ask Modelryx used to be five surfaces with different inputs and histories: the revision drawer,
the `/ai` page (with separate question and assembly-impact modes), library search, comparison
explanations and duplicate review. The conversational ones are now one assistant:

- **One panel on every page.** The app shell renders an **Ask Modelryx** button and drawer
  (`front/src/assistant/`). Pages describe what they show with `useAssistantPage`: the item
  workspace publishes the item, revision, selected component and a viewer callback; an item page
  without a revision publishes the item (its current revision); a saved comparison publishes its
  newer revision. Other pages publish nothing and the assistant answers library-wide questions.
  The conversation continues while you move between pages; every message carries the context of
  the page it was asked on.
- **Full-size view.** `/ai` shows the same conversation full size (the drawer is hidden there).
  The former question and assembly-impact forms are gone; both run as assistant questions:
  - With no part open, a question that matches no supported phrasing is answered from indexed
    revision text (intent `DOCUMENT_SEARCH`, stored tool `search_documents`), with an AI
    explanation when a chat provider is configured. Change requests ("Delete ...") still get the
    read-only note. With tools on, the model has the `search_documents` tool instead. Since L1
    the answer also lists published knowledge (procedures, standards, known issues, change
    notices) that shares the question's terms, quoted, with the passages in `sources`.
  - "Which (released) assemblies use PF-100?" with no part open is an assembly impact check
    (intent `ASSEMBLY_IMPACT`, see [tools](tools.md)).
  - "Find ..." and material questions with no part open run a library-wide engineering search.
  `POST /api/v1/ai/query` remains for API clients and the pilot benchmark.
- **History.** The panel's **History** view lists the caller's conversations (newest first),
  reopens one, deletes one, and **New** starts a fresh conversation. The list shows the first
  question as `preview` only while that message passes the same replay checks as the
  conversation itself; otherwise `preview` is `null`.
- **Historical content versions.** The assistant is no longer disabled when a historical
  content version is open. It answers from the revision's current content (the assistant API
  resolves live revisions) and says so in a notice; viewer commands and component selection are
  not sent for historical versions. Answers pinned to a historical content snapshot remain a
  follow-up.

Library search, comparison explanations and duplicate review stay inline features of their
pages; the panel is available next to them.

## Streamed answers (S8)

`POST /api/v1/ai/assistant/messages/stream` takes the same body as `POST .../messages` and
answers with server-sent events (`text/event-stream`) while the answer is worked out:

| Event | Data | Meaning |
| --- | --- | --- |
| `status` | `{"message": "Searching parts"}` | What the assistant is doing (reading the question, each tool, "Checking assembly usage (2 of 12)", writing, checking sources). |
| `delta` | `{"text": "..."}` | Draft answer text from the model. Sent only after tool evidence exists, so the model's own text is never shown without evidence. |
| `reset` | `{}` | Drop the draft: the model went on to call tools. |
| `answer` | `AssistantMessageResponse` | The saved, validated answer. It replaces the draft (a draft that fails citation validation is replaced by the evidence summary). |
| `error` | `{"status": 404, "detail": "..."}` | The question could not be answered; nothing was saved. |

Exactly one `answer` or `error` ends the stream. Deterministic answers (no provider) arrive as
one `answer` after a status event. Comment lines (`: keep-alive`) are sent every 15 s while
waiting. The response sets `Cache-Control: no-cache` and `X-Accel-Buffering: no`; a reverse
proxy in front of the API must not buffer this path.

Closing the connection (the panel's **Stop** button aborts the request) cancels provider and
tool calls through the request's cancel flag, and the exchange is rolled back: neither the
question nor a partial answer is saved. The browser reads the stream with `fetch` (the access
token stays in memory; `EventSource` cannot send it), so no CSP change is needed. Against an
older server without this endpoint the panel falls back to `POST .../messages`, which is
unchanged, as is `POST /api/v1/ai/query`.

## Answers grounded in knowledge (L1)

With a chat provider, published knowledge that matches the question (procedures, standards,
known issues, best practices, change requests and notices, engineering documents) is given to the
model as evidence before its first turn, and the model can search the knowledge layer itself
with `search_knowledge`. Answers cite these passages like any other evidence; the response lists
the cited passages in `sources` and the panel shows them under the answer, with the source type
and a draft label. Every passage is authorized per source and rechecked before the answer is
returned. After the rule check of cited claims, one model call checks the cited claims the rules
cannot judge (counts, comparisons, materials, free text) and adds any unsupported ones to the
same warning. Details, settings and limits: [tools](tools.md#knowledge-grounding-and-the-claim-verifier-l1).

## Follow-up questions (AI-06)

A short follow-up builds on the latest answer of the same conversation, so refinements work the
way people ask them. Each assistant answer stores a turn state in its `response_json`
(`follow_up_state`): the intent, the question it answered, the effective context, the validated
search request, the subject item revision, model tool arguments and evidence references. The
answer text is never stored there.

| Follow-up | What happens |
|---|---|
| "Now only the released ones", "only the steel ones", "with holes" after a search | The stored search request is refined with the same deterministic merge as the search page's refinements and run again. |
| "What about rev A?" after a question about one item | The earlier question runs again on that revision (only revisions the caller can read; otherwise the answer lists the readable ones). |
| "What about OSP-1001?" | The earlier question runs again about the named part. |
| "Only the released ones" after a where-used answer | The earlier where-used question runs again with released assemblies. |
| "Where is it used?" with nothing open | The earlier subject becomes the open item. |

Re-runs go through the normal routing (deterministic handlers or the tool loop) and read the
data again with the caller's permissions. The response's `follow_up` field says how the message
was read, and the panel shows it above the answer. A message is treated as a follow-up only in an
existing conversation, when it is short (12 words or fewer) and starts like one ("now", "and",
"what about", "only", ...) or refers back ("it", "those"). Change requests ("and delete it") are
never follow-ups. A stored turn is used only while its message passes the history replay checks
below; with another item open than the earlier subject, the inherited subject is dropped.
Guidance answers do not replace the turn being built on, so "what about rev C?" followed by
"what about rev A?" still works.

With tool calling on, a follow-up the server cannot resolve itself ("which of those is the
lightest?") goes to the model with `previous_turns`: up to
`MODELRYX_AI_ASSISTANT_FOLLOW_UP_TURNS` (default 5) recent turn states as validated requests,
tool arguments and evidence IDs, with no question or answer text. The model must read facts again
through tools; `previous_turns` is not evidence. Set the setting to `0` to turn follow-ups off.

With nothing open and tools off, item questions that name one exact part number ("What material
is KST-1001 made of?") now open that part's current readable revision and are answered by the
deterministic handler, so later follow-ups have a subject.

## Phase 3.1B implementation

Phase 3.1B embedded a collapsible assistant panel in the item-revision workspace, so users no
longer restate the current item and revision. Since AI-05 the same panel is on every page and
the standalone `/ai` page shows the same conversation (see above).

`AssistantProvider` (`front/src/assistant/`) owns a small identifier-only context. Pages publish
what they show through `useAssistantPage`: the item-revision page publishes its page, item UUID,
revision UUID and the selected occurrence from the 3D viewer, and clears them when it unmounts. The
assistant reads a fresh snapshot for every message, so navigation and selection changes take
precedence over earlier conversation context.

The panel provides:

- context-sensitive starter questions (`front/src/assistant/pages.ts`) and a **Guide** view
  with the user guide's example questions (`front/src/assistant/guide.ts`);
- basic in-workspace conversation history and busy/error states;
- structured Modelryx reference cards;
- navigation using allowlisted `OPEN_ITEM` and `OPEN_REVISION` actions;
- a collapsed state that returns workspace width to the engineering detail view;
- responsive stacking on narrower screens.

The browser never constructs arbitrary navigation from assistant text. It interprets only the action
types defined by the shared frontend response contract. The frontend production build validates the
new context and assistant component integration.

The revision workspace in `front/` also exposes this assistant in a collapsible drawer. Its 3D
preview translates selected render occurrences to managed BOM occurrence IDs only when the server's
occurrence map has a unique match; unmapped selections do not become assistant context. Typed viewer
actions are translated back through the same map. Historical content versions and
history controls are covered by the AI-05 section above.

## History access and retention

`GET /api/v1/ai/assistant/conversations?limit=20&offset=0` lists only the caller's
conversations. `GET /conversations/{id}?limit=100&offset=0` bounds message replay
to at most 100 messages per request. These paths are relative to the assistant
API prefix. `DELETE /conversations/{id}` deletes an owned conversation and cascades
to its messages and tool traces. Other owners receive 404.

History is reauthorized on each read. Source references and context must still be
readable; unavailable sources or changed recorded content snapshots withhold the
whole dependent message, its context, references and navigation actions. Legacy
answers without source references are withheld. Raw query-derived titles are not
replayed. This conservative policy does not attempt to remove selected sentences
from an answer whose source has become inaccessible.

User queries, answers, contexts and tool arguments are stored for at most
`MODELRYX_AI_ASSISTANT_RETENTION_DAYS` days since the conversation's last message
(default 30). Expired conversations are removed during assistant requests and
periodic general-worker maintenance. They are not retained as model training data.
Follow-up questions build on earlier answers of the same conversation only through each
answer's stored turn state (validated requests and evidence IDs, never answer text); see
[Follow-up questions (AI-06)](#follow-up-questions-ai-06). Database backups have their own
retention policy; deleting a live conversation does not rewrite old backups.

## Phase 3.2 implementation

Phase 3.2 adds two deterministic, read-only assistant intents:

- `REVISION_HISTORY` invokes `get_revision_history` and lists every revision visible to the current
  user in a stable timeline;
- `COMPARE_REVISIONS` invokes `compare_revisions`, using explicit revision codes from questions such
  as “What changed from B to C?” or the previous readable revision when the user asks what changed
  from the current revision.

Revision comparison operates on authoritative Modelryx records. It compares lifecycle state,
flattened revision or derived metadata, and verified artifact identities and SHA-256 hashes. Results
include actual old and new metadata values plus added, removed, or modified filenames. The bounded
tool trace retains up to 25 metadata differences and the structured file changes for audit and future
rendering.

Change reasons are never inferred. The tool checks explicit `change_reason`, `revision_reason`,
`reason`, or `comment` values in revision metadata and revision audit details. If none exists, the
answer states that no reason is recorded.

The embedded assistant exposes revision-history and previous-revision comparison suggestions. The
response contract and UI remain provider-independent and use the same structured revision references
and allowlisted navigation actions introduced in Phase 3.1.

## Phase 3.3 implementation

Phase 3.3 adds three relationship-aware, read-only intents:

- `BOM_QUERY` invokes `get_bom` and returns a bounded recursive assembly summary with quantities,
  component revisions, and navigable component references;
- `WHERE_USED` invokes `get_where_used` and links readable current or released assembly revisions
  that use the open revision directly or indirectly;
- `SELECTED_COMPONENT` invokes `get_selected_component` and resolves the viewer's selected occurrence
  to its authoritative Modelryx item, revision, quantity, and reference designator.

The tools reuse the existing version-resolved assembly graph and its revision visibility checks.
Selected-occurrence context does not grant access: the assistant rebuilds the current authorized BOM
and rejects an occurrence identifier unless it is present in that graph. This prevents a browser or
model from using an arbitrary occurrence UUID to inspect another assembly.

The workspace context provider now distinguishes assembly context from general item context. When an
assembly revision is open, viewer selection publishes both the bounded object selection and the
explicit selected occurrence. Clearing viewer selection also clears the occurrence pointer. Each
message retains the resulting context snapshot.

The embedded panel adds where-used questions for parts and BOM/selected-component questions for
assemblies. Results use structured `ITEM` or `ASSEMBLY` references and the existing allowlisted open
actions. With [AI tools enabled](tools.md), compound questions can search for matching parts and then
check their assembly usage in the same answer.

## Phase 3.4 implementation

Phase 3.4 connects the embedded assistant to the completed Phase 2 engineering-search service through
two read-only intents:

- `ENGINEERING_SEARCH` invokes `search_parts`, interprets a natural-language request with the Phase 2
  deterministic/provider-assisted interpreter, and executes the resulting strict search model;
- `SIMILAR_PART_SEARCH` invokes `find_similar_parts` using the open revision as the authoritative
  embedding source and excludes that source from its results.

The assistant calls the search service directly inside the authenticated request rather than making
an internal HTTP request. This preserves the current principal, revision visibility policy, scoring,
filter behavior, warnings, and interpretation trace already validated by Phase 2.

Results are returned as typed `SEARCH_RESULT` references with one allowlisted navigation action per
result. The embedded panel matches each clicked reference to its own action, so multi-result searches
open the intended item or revision. Tool traces retain the strict interpretation, bounded result IDs,
scores, match reasons, and warnings without treating generated prose as engineering data.

## Phase 3.5 implementation

Phase 3.5 adds the read-only `VALIDATION_DIAGNOSIS` intent and the allowlisted
`get_validation_result` tool. Questions such as “Why did validation fail?”, “Which file caused the
problem?”, and “What should I fix?” resolve an explicit processing-job UUID from workspace context or
the latest processing job associated with the open readable revision.

The tool reads authoritative `ProcessingJob` state, stage, progress, attempt count, bounded structured
diagnostics, and verified native artifacts from the job's working version. An explicit job must belong
to the current readable revision; a foreign or arbitrary job UUID is rejected. Results use a typed
`VALIDATION` reference and navigate only through the existing allowlisted revision action.

Recommendations are deterministic and stage-specific. They distinguish conversion, validation,
publishing, and worker-availability failures, quote only stored diagnostic evidence, identify linked
source filenames when available, and explicitly report when detailed diagnostics or a verified source
file are missing. Pending and successful jobs are not misrepresented as failures. The audit trace
stores the job identity, lifecycle fields, bounded errors, source filenames, and recommended action.

## Phase 3.6 implementation

Phase 3.6 makes the assistant viewer-aware while retaining application-defined command boundaries.
Selection-sensitive classification resolves “What is this?” and “Where else is this selected
component used?” against the selected occurrence in the current authorized BOM. Selection identifiers
remain references only: an occurrence must be found in the readable assembly graph before its component
or relationships are returned.

Four read-only visualization intents are supported:

- `VIEWER_HIGHLIGHT` finds the named parts by their names in the 3D preview, and by item number, name,
  class, occurrence key, source reference and reference designator in the readable BOM;
- `VIEWER_ISOLATE` finds parts in the same way but requests isolation;
- `VIEWER_MODIFIED_COMPONENTS` compares the lines of the current and previous readable assembly
  revisions, each in its place in the structure, and highlights those whose component revision or
  quantity changed, plus newly added ones;
- `VIEWER_CHANGE` covers everything else: hiding, cutting, exploding, coloring and turning, parts found by
  state, material or engineering change, and several of these in one sentence.

The server returns one typed `SET_VIEW` action with at most 2,000 part IDs of the 3D preview. The page
recognizes only that action type and carries it out with its existing selection, isolation, and fit
operations; no model text, selector, or generated JavaScript is executed. The user can undo every
change. Tool traces retain search terms, comparison revision IDs, the first 100 part IDs, and counts
for auditability. See [viewer-control.md](viewer-control.md) for the rules and the next steps.


## Hole metadata questions

The `ITEM_METADATA` intent supports current-revision hole questions such as
"Is there a hole in the part?", "Does this part have holes?", and "How many holes
are there?" The authorized tool reads the current extraction directly; no embedding
or chat provider is required. It reports recorded counts and available hole diameters.

Missing, failed, unsupported, or stale extraction data is unknown, never evidence
of absence. A zero count confirms absence only with complete feature coverage;
positive counts from partial coverage are lower bounds. Assembly-level evidence
does not establish the presence or absence of holes in component revisions.


## Controlled CAD feature questions

Current-revision metadata questions also cover fillets, chamfers, pockets, threads,
patterns, extrusions, and revolutions, using the engineering-search feature vocabulary.
For example: "Does this part have chamfers?", "How many pockets are there?", and
"Are there fillets and threads?" Multiple features are answered independently, so an
unknown pocket count cannot become a zero count merely because fillet coverage exists.

The same current-snapshot, extraction-status, and complete/partial coverage rules apply
to every supported feature. Slots, bosses, and ribs produce an explicit unsupported
coverage answer instead of invented counts. Non-feature searches, comparisons, BOM,
and viewer actions retain their existing behavior; assembly feature questions use
recursive counting as described below. Feature answers require no model provider or
reindexing and do not modify engineering data.


## Assembly-aware feature search and counting

The authoritative maintenance rules live beside the implementation in
[`assistant/feature_search.py`](../../server/src/server/modelryx/assistant/feature_search.py).
Both the global `/api/v1/ai/query` page and `/api/v1/ai/assistant/messages` use this service.

- **Global discovery:** start from readable part revisions with positive recorded feature
  evidence and recursively follow their committed parent references. Return matching parts
  and parent assemblies once per revision, retaining distinct occurrence paths as evidence.
  Historical referenced component revisions remain eligible; an Item's latest revision is
  never substituted for a committed BOM reference.
- **Revision scope:** traverse active component occurrences downward through the committed BOM.
  Multiply each part's feature count by every quantity on its path. Cache metadata reads,
  while counting repeated occurrences independently. Suppressed branches are excluded;
  hidden active branches are included.
- **Coverage:** missing, failed, unsupported, stale, and inaccessible evidence prevents a
  complete total. Partial assembly structure also prevents an exact total, even when
  all inspected components have complete counts. Partial positive counts are lower bounds.
  Unknown zero is not absence.
  Assembly-level counts remain separate because they may overlap descendant geometry.
- **Bounds:** cycle detection is path-specific. Traversal is limited to depth 20 and 1,000
  occurrences, and global discovery considers at most 1,000 seed part revisions. Results
  disclose traversal, seed, evidence-display, and result limits.
- **Compatibility:** old worker-created content versions may inherit a BOM only when their
  authoritative source associations are unchanged. A source commit never uses that fallback.

Examples: global "Find parts with holes" discovers parent assemblies too; revision
"How many holes and fillets are in this assembly?" returns independent component totals.
Multiple features use AND by default; an explicit OR requests any matching feature globally.
Global absence searches and additional numeric, material, or text filters are not supported
by this graph path yet; the assistant says so and suggests supported questions (a `GUIDANCE`
answer) instead of silently discarding them. The service
works without embeddings or a chat provider and requires no reindexing. Matching components
can be opened through cited revision links; precise feature/face highlighting is not implemented.

## Validation fix guidance (L2)

"Why did validation fail?", "What should I fix?" and "How do I fix this?" (the
`VALIDATION_DIAGNOSIS` intent and the `get_processing_status` tool) now end with numbered fix
steps instead of one generic sentence. The steps come only from what was recorded:

- For a failed job, the error `code` that processing stored when the job failed (missing
  reference, invalid document, failed features, protected document, model state, unsupported
  content, resource limit, out of memory, timeout, crash, cancelled, and the worker problems:
  unavailable, lease expired, configuration, native library, file access). Older jobs without a
  code are classified again from the recorded message with the same rules. Files marked ERROR in
  the job's per-file diagnostics are named in the steps.
- Steps that open the source are written for the revision's CAD system: Rebuild All, Resolve
  Link and Pack and Go in Inventor; RECOVER, AUDIT, PURGE, XREF and eTransmit in AutoCAD;
  recompute in FreeCAD; generic steps otherwise.
- Worker, license, configuration and access problems are marked as administrator work. When the
  person asking is not an administrator the steps say to ask one, and they say that nothing in
  the file needs to change.
- The last step says how to run processing again: Generate metadata & preview on a working
  revision, a new revision for released content, or asking a designer when the person cannot
  generate.
- For a job that succeeded, the validation rules used at check-in (`geometry_findings` and
  `metadata_quality_findings`) run on the revision's current, up-to-date extraction, and each
  warning or error is listed with its own steps (informational findings are left out).
  Geometry rules run only when the worker recorded a bounding box.

The plan is also in the tool data as `fix_plan` and `metadata_issues`, with `owner` and
`retryable`. The assistant only explains; it does not change files or start processing.

## Drawing and PMI questions (L2)

With a revision open, questions about its dimensions and tolerances, such as "Which tolerances
are on this part?", "What tolerances are on the drawing?", "Show the drawing notes", "What GD&T is
called out?" or "Is there an 8 mm dimension?", use the read-only `DRAWING_QUESTION` intent; with a provider the model can call
the `get_drawing_annotations` tool. Questions that also ask to find, search, or about overall
size, components or the BOM keep their existing intents.

Answers come only from what the CAD worker stored in the revision's current metadata extraction,
from two sources:

- **Drawings** (`drawings` in PartMetadata): dimension, tolerance, GD&T, annotation, view, weld and
  finish entities with their sheet and view, and notes and title-block text. Today the Inventor and
  AutoCAD workers record these for drawing files.
- **The 3D model** (`pmi`, see [dimensions and tolerances on the model](../architecture/model-pmi.md)):
  dimensions, geometric tolerances, datums and notes that a CAD system placed on the model. They come
  from STEP AP242 files and from Inventor models. For an assembly, those of its parts are not included, and
  the answer says so.

If both exist, the answer has both, unless the question names one: "on the drawing", "on the model",
"PMI". A question that names a kind, such as "which position tolerances are there?", gets only that kind.
"Show the position tolerances" also [shows them in the 3D view](viewer-control.md#dimensions-and-tolerances).
The extraction must have succeeded and describe the revision's latest content; otherwise the answer
says why.

Nothing is inferred. A value asked for ("8 mm", "Ø12.5", "0.5 inch") matches recorded dimensions
within 0.01 mm, also those in inches; the answer shows each value in the unit of its file. A value
that is not recorded is reported as not found, with the note that dimensions the worker did not
extract are not checked. The verified tolerance count is the same one stored for search, and it is
reported as unknown when the worker did not report complete dimension and GD&T coverage. It counts
drawings only. A PDF without structured entities is not read. When the CAD worker could not export
some related drawings, the answer names up to five of them with the reason of the worker.

## Exporting a BOM

"Export the parts list", "Give me the BOM of ASM-1001 as CSV" or "Export the structure of revision B" use the
read-only `EXPORT_REQUEST` intent, with and without a provider. The fixed phrases read which assembly, revision,
contents and format is meant; an AI model has no tool for it. The answer has an `EXPORT_BOM` action, which the panel
shows as a button. Nothing is made before the user clicks it: the file comes from the same endpoint as on the Structure
page, which checks the access and writes the audit log. For a list of items, the answer points to the Library page. See
[BOM and list export](../architecture/bom-export.md).

## Insights on upload (L3)

With an item open, "Anything unusual about this part?", "Does this part look right?" or "Check
this upload" use the read-only `REVISION_INSIGHTS` intent; with a provider the model can call
the `get_revision_insights` tool. The same notes appear in an Insights card on the revision
Overview (`GET /api/v1/ai/items/{item_id}/revisions/{revision_id}/insights`), shown only when
something stands out. No provider or AI index is needed.

- **Likely duplicate (warning):** the latest automatic duplicate check for the revision found
  exact-file, engineering or likely duplicates among active items. Candidates the user cannot
  read are left out. Once anyone records a decision on the check (use existing, create new or
  not a duplicate) the note is no longer shown.
- **Standard part exists (info):** the standard library has a preferred or approved part with the
  same sizes, or one that a CAD system calls by this part's name. See
  [reuse hints](../architecture/part-classification.md#reuse-hints-c4).
- **Missing material (warning):** a part whose geometry was measured for its latest content
  has no material.
- **Feature or material mismatch (info):** the revision is compared with up to 10 parts of a
  similar shape and size (shape score at least 0.85, see [shape similarity](#shape-similarity-l2)).
  With at least three such parts, a hole, thread, fillet, chamfer, pocket or pattern count, or
  a material, that differs from what 75% of them share is noted. Feature counts are compared
  only when feature extraction is complete on both sides.

Each note names the related revisions. The answer lists what was checked and why a check was
skipped (no extraction, stale geometry, too few similar parts). Notes are hints for review, not
validation failures, and nothing is changed or blocked by them.

## Shape similarity (L2)

With a part revision open, "Find parts with a similar shape" or "Which parts look like this?"
use the read-only `SIMILAR_SHAPE_SEARCH` intent; with a provider the model can call the
`find_similar_shapes` tool. It is separate from "Find similar parts", which compares metadata
text embeddings and needs the AI index. Shape similarity needs no provider or index.

Each part's signature comes from the geometry its CAD worker recorded: bounding-box
proportions (middle/longest and shortest/longest, so orientation does not matter), fill
(volume over bounding-box volume), compactness (36πV²/A³), face count on a log scale, and the
mix of hole, fillet, chamfer, pocket, thread, pattern, extrusion and revolution counts when
feature extraction is complete for both parts. The score is a weighted average of the
components both parts have (0.35, 0.25, 0.15, 0.10, 0.15), so it ignores size: a part scaled
up 2× scores as the same shape. Asking for "similar size" keeps only parts whose longest edge
is within 25%.

Candidates are readable current revisions of active parts whose proportions are within 0.2 of
the source (at most 2,000 are compared); matches need a score of at least 0.7 and geometry
measured for the revision's latest content. Parts with incomplete or unverified geometry,
assemblies and parts with no extraction are not compared, and the answer says why. The score
summarizes measurements, not surfaces, and is not proof that parts are interchangeable.

## Change impact analysis (L2)

With a part or assembly revision open, questions such as "What is affected if I change this
revision?", "What would break if we change this part?" or "Show the change impact" use the
read-only `CHANGE_IMPACT` intent. With a chat provider and tools enabled, the model can call
the same analysis as the `analyze_change_impact` tool. No provider or index is needed.

The answer combines records Modelryx already keeps, each re-authorized for the caller:

- current assemblies (each assembly's latest revision) that use the revision, direct or
  indirect, with quantities, to depth 5;
- released assemblies that use the item's production revision (its latest released revision),
  through pinned release baselines;
- open engineering changes (draft or in review) that include the item or an affected assembly;
  changes whose target revisions the caller cannot read are left out, and the list needs the
  designer or reviewer role, the same rule as the changes page;
- pending approval requests and active checkouts on the revision, the production revision or
  an affected assembly;
- newer revisions of the item, so a change can be made on the right one.

Assembly lists show up to 12 rows each with the full count; changes, approvals and checkouts
show up to 10. `coverage` is `partial` when a list or traversal hit its limit or open changes
could not be checked, and the answer says so. The analysis reports facts only: it does not
judge whether a change is safe or propose any action.

## Standard parts (classification C2)

With an AI provider, Ask Modelryx answers reuse questions such as "Is there a standard M6
socket screw up to 25 mm long?" or "Which bearings are preferred?" with the
`find_standard_parts` tool. It searches classified parts by class (code or name, subclasses
included), attribute values and standard status, Preferred first. The answer should recommend
Preferred or Approved parts and say when a match is Restricted or Obsolete. When the class name
matches no class, or several, the tool returns the class list so the answer can ask which one
was meant. See [part classification](../architecture/part-classification.md). The search
filter `classification` also matches part classes.

Classification suggestions (C3) are not an Ask Modelryx tool: they run from the item's
Classification section and the **Classify items** queue, and use the chat model only to refine
the rule result (`MODELRYX_AI_CLASSIFICATION_SUGGESTIONS_ENABLED`).

## Explicit feedback and candidate review

Each new revision-assistant answer can be reported as incorrect, missing evidence,
or using the wrong tool. Feedback is private unless the owner explicitly shares
the original exchange and correction with administrators. The server binds it to
the exact message, source versions and tool-trace digest; follow-ups cannot change
which answer is being reviewed. Corrected tool arguments are validated against the
read-only catalog without execution. An independent administrator can approve a
complete candidate for offline evaluation, but approval does not activate learning
or modify engineering facts. See [feedback candidates](feedback.md) for endpoints,
qualification bounds, source checks, retention and deletion behavior.

API clients of `POST /api/v1/ai/query` can opt in (`retain_for_feedback: true`) to keeping
each successful exchange privately for this same feedback workflow. The default remains
stateless; the Ask Modelryx page no longer has a separate query form (AI-05), and its
conversations are kept as assistant history instead. Retained answers
bind indexed-document hashes or the assembly inputs actually read, and reuse
owner history/deletion and independent review controls. See the global-query
section of [feedback candidates](feedback.md#global-query-answers).
