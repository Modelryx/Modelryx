# AI feedback candidates

Search, revision-assistant and retained global-query feedback support owner corrections and an opt-in administrator review
queue. It does not train a model, execute corrected filters, modify engineering
records, or supply examples to any active interpreter or assistant. The one way reviewed
feedback can change search is the [organization glossary](#organization-glossary-l3): an
approved correction may *propose* a term, which only an administrator can activate.

## Capture and provenance

Each AI search returns a `search_event_id` alongside its `session_id`. Send both
when reporting feedback so a later follow-up cannot change the interpretation
being reported. Events retain the validated interpretation, a question digest,
and server-captured revision IDs, content-snapshot IDs and fingerprints of item,
revision and selected extraction state. Raw questions remain disabled by default.
All returned item/revision references and relationship/similarity inputs are captured;
this is provenance for reviewing an interpretation, not a proof that the result
set is complete or that a proposed correction is true.

`POST /api/v1/ai/search/sessions/{session_id}/feedback` retains the existing
category/comment contract and accepts:

```json
{
  "category": "incorrect_interpretation",
  "search_event_id": "<event UUID>",
  "comment": "The request excluded parts with unknown material.",
  "proposed_correction": "Use the missing-material predicate.",
  "corrected_request": {"filters": {"material_presence": "missing"}},
  "share_for_review": false
}
```

Comments are bounded to 1,000 characters, corrections to 2,000, and each retained
interpretation to 16 KiB. There are at most 50 feedback entries per search session.
An optional `client_feedback_id` UUID makes identical creation retries idempotent;
reusing that UUID with a different submission returns 409.
No corrected request is executed while capturing or reviewing feedback.

## Assistant answers and tool choices

The revision assistant offers the same feedback controls on each answer.
`POST /api/v1/ai/assistant/messages/{message_id}/feedback` accepts:

```json
{
  "kind": "tool_choice",
  "comment": "This question needs the specific revision, not a broad search.",
  "proposed_correction": "Read the recorded revision metadata.",
  "expected_tool": {
    "name": "get_item_revision",
    "arguments": {"item_id": "<item UUID>", "revision_id": "<revision UUID>"}
  },
  "correction_sources": [],
  "share_for_review": false
}
```

Supported kinds are `answer`, `tool_choice`, and `missing_evidence`. An optional
`client_feedback_id` provides the same retry protection as search feedback.
Expected tools use the current model-callable catalog (`search_items` or
`get_item_revision`) and its argument schemas, including search page/offset
bounds. They are validated and authorized without execution or provider calls.
Tool arguments are bounded to 16 KiB. Up to 20 additional `correction_sources`
may identify current item/revision evidence. Sources in expected tool arguments
are also versioned and reauthorized. Arbitrary executable tool names are rejected.

New assistant exchanges retain a digest linking the original user message,
answer, context, response and tool traces, together with source fingerprints.
Feedback attaches to the exact message, even after conversation follow-ups.
The original question and answer are read from the retained conversation for
authorized review; they are not copied into the feedback record. Sharing is
explicit and includes that original exchange, observed tool names/statuses,
corrections and source IDs. Raw tool arguments and result summaries are omitted
from review responses; their digests remain bound to the original exchange.
Review displays up to 16,000 answer characters and labels truncation.

Both answer and missing-evidence corrections require current revision evidence
before approval. A traceable empty-result answer can be reported without source
references, but it cannot establish a factual correction by itself. Tool-choice
approval requires an explicitly supplied expected tool and validated arguments.
Approval of any kind only marks a candidate for later evaluation; it does not
certify a factual claim or change authoritative engineering records.

Untraceable legacy messages and answers exceeding the qualification bounds of
200 context/reference pointers or 100 tool traces cannot create feedback
candidates. Answers continue working with their existing behavior. Re-ask legacy
questions to capture current provenance; large-evidence qualification remains
open. Changed question/answer/tool traces or revoked/changed source evidence
withhold all candidate content and prevent approval. New answer history also
withholds changed source metadata, in addition to snapshot/access checks.

## Global query answers

`POST /api/v1/ai/query` remains stateless by default. To retain a successful
exchange for feedback, explicitly send the boolean `retain_for_feedback: true`.
String/numeric substitutes are rejected. Since AI-05 the Ask Modelryx page has no
separate query form, so this option is for API clients; questions asked in the
assistant are kept as assistant history and use the assistant's feedback form.
Retention does not share the exchange with administrators; feedback has its own
sharing control.

```json
{
  "question": "Find motor housings",
  "retain_for_feedback": true
}
```

Successful capture returns `conversation_id`, `message_id`, `feedback_available:
true` and `retained_until`. Use the existing assistant-message feedback endpoint
and owner conversation read/delete endpoints for those IDs. The page offers a
**Delete saved exchange and feedback** button. Each retained query has its own
conversation, with the configured assistant inactivity retention; feedback also
has its independent creation-based retention.

Indexed retrieval captures source versions before generation and binds the exact
document IDs, actual content, advertised hashes and projection metadata. Changed
or deleted/rebuilt projections invalidate later feedback and history. Current
source access is checked before provider answering and before returning indexed
answers, including when retention is off. A source becoming inaccessible is not
sent to the answering provider or returned as an authorized answer.

Feature discovery also supports retention. It fingerprints authorized revision
and extraction inputs and the selected BOMs/lines actually read, including
children outside the displayed paths. Dependencies are rechecked before storage
and on history/review reads. This traces a bounded query's inputs; it does not
certify complete corpus coverage or that no newly added item could match later.
Assembly impact saves the verified revision and where-used fingerprints along
with the grouped findings and tool traces when retention is selected. History
and feedback recheck the authorized assembly paths behind the answer.
Empty feature answers may be reported as missing evidence but still require
revision evidence before a factual correction can be approved.

New global captures use evidence-manifest version 2, bounded to 1,000 source
dependencies, 10,000 cached BOM lines and 512 KiB of serialized manifest JSON.
The byte limit applies to the evidence manifest, rather than the whole stored
conversation or answer. Version-1 records remain readable within their original
200-source/2,000-line bounds. The revision assistant's separate 200-reference and
100-tool-trace limits are unchanged.

Source validation loads items, revisions, selected extractions and latest
snapshots in batches of at most 500 IDs. It rechecks every dependency for both
the submitter and reviewer; verification refreshes ORM caches before hashing.
Current BOMs and their active line slices are also loaded in batches. Missing
current BOMs retain the existing compatibility fallback, including its check that
authoritative source associations are unchanged. No traversal/coverage limit or
engineering-count rule is relaxed by a larger manifest.

Review responses show the first 200 original source versions, with `source_count`
and `sources_truncated` indicating the full dependency count. All dependencies,
including undisplayed entries, must pass access and freshness checks before
candidate content is returned or approved. Citation links remain available for
the answer's explicitly referenced revisions.

Over-limit queries keep their existing answer behavior, return a capture-limit
warning and do not store raw exchange text or return saved-message IDs. If
evidence changes during generation/capture, retention returns 409 and stores no
exchange. Error responses and ordinary unretained queries create no history.
Existing answer generation and citation behavior remain in use; no second model
call is made for capture or feedback. Captured conversations store the question,
answer and source references/digests, without copying indexed source excerpts.
Reviewers receive the original citation-to-revision references for navigation.

Repository qualification includes a 1,000-revision fixture with two snapshots per
revision and a 999-line current assembly BOM. Source validation for two principals
uses at most eight SELECTs; validation including that fixture's current BOM uses
at most ten. Tests cover hidden-source revocation, stale ORM caches, byte/source/
line bounds, role/ownership parity, suppressed or incorrectly parented lines,
per-BOM window limits, and the existing worker-publication fallback proof. These
are bounded repository checks; production latency, larger manifests and arbitrary
large-corpus qualification remain open.

## Ownership and review

- `GET /api/v1/ai/feedback` lists the caller's feedback, with bounded `limit` and
  `offset` pagination. `GET /{feedback_id}` reads an individual candidate.
- `PUT /api/v1/ai/feedback/{feedback_id}` replaces the owner's comment, proposed
  correction, corrected request and sharing choice. Supply `expected_version`.
  Edits reset the state to `PENDING` and remove the previous review. Omitted
  sharing defaults to private. `DELETE /{feedback_id}` removes the owner's row.
  For assistant feedback, replace `expected_tool` and `correction_sources`
  instead of `corrected_request`; the feedback kind and original message stay fixed.
- `POST /api/v1/ai/feedback/{feedback_id}/unshare` withdraws sharing from the
  latest owned candidate without replacing its content or requiring a version
  match. It resets the review, is idempotent, and works even after source access
  is revoked. The form's **Make private** button uses this endpoint.
- `GET /api/v1/ai/feedback/review-queue` is administrator-only and includes only
  explicitly shared candidates. Filter `state` by `PENDING`,
  `APPROVED_FOR_EVALUATION` or `REJECTED`; pagination is bounded.
- `POST /api/v1/ai/feedback/{feedback_id}/review` requires an independent
  administrator, `expected_version`, a nonblank `note`, and a `decision` of
  `APPROVED_FOR_EVALUATION` or `REJECTED`. Approval also requires a proposed
  correction, the applicable expected filters/tool/evidence, and currently
  available provenance. An administrator cannot approve their own submission.

Version conflicts return 409. Unsharing immediately removes administrator access.
Legacy feedback without event provenance remains private and cannot be promoted;
run a new search to submit a traceable candidate. Both the submitter's live account
and the reader's current source access are rechecked. Changed, archived, deleted
or inaccessible evidence causes candidate text and references to be withheld and
prevents approval. Rejection remains possible for a shared stale candidate.
No source references means an interpretation-only candidate, never factual proof.

Advanced Search, the revision assistant and retained global queries offer correction forms; Admin → AI feedback offers the review
queue. Approval marks readiness for offline evaluation only. There is no automatic
memory ingestion, activation or provider call on these paths; a glossary proposal (below)
stays inactive until an administrator activates it.

## Organization glossary (L3)

Companies have their own words: "SS" for stainless steel, "bkt" for bracket. The glossary
teaches search those words.

**Learned proposals.** When an administrator approves a shared search correction, Modelryx
compares the original interpretation with the corrected request. If the correction drops
exactly one search word and either adds one material (meaning: the material as written, for
example `stainless steel`) or adds one to three replacement words (meaning: those words), the
pair is saved as a `PROPOSED` glossary term with its supporting feedback IDs and count. Further
approved corrections teaching the same pair add support rather than a new row. Rejected,
private, pending, assistant and legacy feedback teach nothing, and no raw question text is
used. **Check approved feedback** (`POST /api/v1/ai/glossary/learn`) re-runs this over every
approved correction.

**Activation.** Proposals do nothing until an administrator activates them in Admin → AI
feedback → **Search glossary** (`POST /api/v1/ai/glossary/{id}/status` with `ACTIVE` or
`RETIRED`). Administrators can also add a term by hand (`POST /api/v1/ai/glossary`), which is
active at once. A term has one active meaning at a time (409 otherwise). Terms are 1-40
lowercase letters, digits, spaces, dots, dashes or slashes; the meaning (1-100 characters) must
differ from the term and must not contain it. Creating, activating and retiring are audited as
`ai.glossary.created`, `ai.glossary.activated` and `ai.glossary.retired`.

**Use.** Before Advanced Search or Ask Modelryx interprets a question, each active term found as
a whole word (any case, longest term first, one pass so meanings are never rewritten again) is
replaced by its meaning. The parser or model then reads the rewritten question. Each rewrite is
reported as a warning, `Organization glossary: read "ss" as "stainless steel".`, and Ask
Modelryx adds the same line to its search answer. Search evaluation runs (`engineering_search.
evaluation`) do not apply the glossary, so the scorecard measures the parser and model alone.
Everyone can list the active terms (`GET /api/v1/ai/glossary`); proposed and retired terms are
for administrators.

## Retention and privacy policy

`MODELRYX_AI_FEEDBACK_RETENTION_DAYS` defaults to 30 (allowed 1–3650). Feedback
comments, interpreted terms and user-authored corrections are explicitly retained
for troubleshooting and independent evaluation review. They may contain user
text even with raw-question storage disabled. They are private by default; the
sharing checkbox grants administrator access to the candidate, source IDs, and
the retained original exchange for assistant feedback. Existing assistant
conversation retention applies to that original text independently of the
raw-search-question setting.
No raw question or source excerpt is newly copied into a feedback record.

The feedback API, AI-search requests and general-worker maintenance purge expired
feedback and expired search sessions. Feedback lifetime is measured from creation;
editing/reviewing cannot renew it. Deleting a search session cascades to its
feedback. Physical cleanup needs an API request or running general worker; expired
records are withheld by feedback endpoints regardless. Audit events retain only
candidate digests, versions, state and sharing status, not comments, corrections
or review notes. Existing audit retention is independent of feedback retention.

Assistant feedback also expires when its parent conversation expires or is
deleted. Conversation updates do not renew the feedback's own creation-based
retention. Cleanup skips conversations locked by active work, while history reads
still withhold expired conversations. Orphaned feedback is purged by feedback API
requests and maintenance, including parent deletion outside the assistant API.

The versioned envelope uses the existing `ai_search_feedback.interpretation_json`
column under `_learning`; the original interpretation keys remain compatible.
Assistant feedback uses one internal `ai_search_sessions` bridge per message so
the existing feedback FK/cascade and owner controls can be reused. Bridges retain
only pointers, digests and a compatibility request, are excluded from search
metrics, and cannot be used through ordinary search-session endpoints. They are
removed with the parent conversation; empty bridges may remain until parent
cleanup. No database migration or CAD-worker protocol change is required.
Scoped reusable memory, independent offline regression evaluation and
versioned learning activation remain future work.
