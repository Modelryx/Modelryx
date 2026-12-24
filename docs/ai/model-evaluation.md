# Measuring AI model quality

Ask Modelryx has two model-dependent paths: AI search interpretation (`AISearchInterpreter`) and
the tool-calling assistant (`run_tool_loop`). The deterministic corpus in
[engineering search](engineering-search.md) only measures the parser. The tools below measure the
same paths with a real chat model, so you can compare models on accuracy, latency and cost before
turning a provider on.

Both tools call providers directly with the key you supply. They bypass the provider capacity
ledger (it is an operator batch job, not user traffic) but still respect
`MODELRYX_AI_CHAT_ALLOWED_ORIGINS`. Every run spends real tokens: start with `--max-cases`.

## Keys and prices

Set one key per provider you evaluate. `MODELRYX_EVAL_<PROVIDER>_API_KEY` wins over the
provider's usual variable:

| Provider | `--provider` value | Key variables |
|---|---|---|
| Anthropic | `anthropic:<model>` (for example `anthropic:claude-sonnet-5-5`) | `MODELRYX_EVAL_ANTHROPIC_API_KEY`, `ANTHROPIC_API_KEY` |
| OpenAI | `openai:<model>` | `MODELRYX_EVAL_OPENAI_API_KEY`, `OPENAI_API_KEY` |
| Google Gemini | `gemini:<model>` | `MODELRYX_EVAL_GEMINI_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY` |
| OpenAI-compatible gateway | `openai_compatible:<model>` plus `--base-url` | `MODELRYX_EVAL_OPENAI_COMPATIBLE_API_KEY`, `MODELRYX_AI_CHAT_API_KEY` |

Costs are estimated from the token usage each provider reports and a pricing file of US dollars
per million tokens. Copy `server/tests/ai_eval/provider_pricing.example.json`, check the prices
against each provider's pricing page, and add the models you test. Cached input is priced as
normal input, so estimates are an upper bound. Without a price, cost shows as `n/a`.

## 1. Search interpretation corpus in provider mode

Runs the version-controlled interpretation corpus through `AISearchInterpreter` once per model.
No database is needed. From `server/`:

```powershell
$env:PYTHONPATH = "src/server"
python -m modelryx.engineering_search.evaluation `
  --corpus tests/search/search_reliability_v1.json `
  --schema tests/search/search_reliability.schema.json `
  --provider anthropic:claude-sonnet-5-5 `
  --provider openai:<model> `
  --pricing my-pricing.json `
  --max-cases 40 `
  --output provider-search-report.json
```

The JSON report holds one full report per model plus a comparison. A Markdown comparison table is
printed to stderr. Provider mode reports the same exact-match, critical-filter, paraphrase and
warning metrics as the deterministic gate, plus:

- `model_answer_rate`, `fallback_count` and `fallback_reasons`: cases where the model could not
  be used (provider error such as HTTP 429, or an answer that failed validation) fall back to the
  parser and do not measure the model. Each such case also carries its `fallback_reason`.
  Release threshold 95%.
- `paraphrase_differences`: each paraphrase group whose rewordings gave different searches, with
  the fields that differ and every case's value. The command also prints the most common fields.
- `interpretation_p50_ms` / `interpretation_p95_ms`: end-to-end model latency (not gated).
- `usage`: provider calls, input and output tokens, estimated run cost and cost per 1,000 queries.

### Rate limits

Both evaluations retry a provider call answered with HTTP 429 or a 5xx (rate limit, overload)
up to `--max-retries` times (default 6), waiting as the provider's `Retry-After` says or
backing off 1, 2, 4 ... seconds (at most 60). `--requests-per-minute N` spaces all provider
calls, retries included, so a run stays inside an account's request limit; use `--concurrency`
(default 4) to limit parallel calls. For a free tier, for example Gemini:

```bash
python -m modelryx.engineering_search.evaluation ... --provider gemini:<model> \
  --concurrency 1 --requests-per-minute 5
```

Outside evaluations the server retries the same failures `MODELRYX_AI_PROVIDER_MAX_RETRIES`
times (default 2), never past the request deadline.

## 2. Assistant evaluation set on a synthetic dataset

`server/tests/ai_eval/assistant_eval_v1.json` holds:

- a synthetic dataset of 57 items in five product lines (Kestrel gearbox `KST-`, Osprey pump
  `OSP-`, Heron conveyor `HRN-`, Wren valve `WRN-`, Falcon robot gripper `FLC-`) with materials, masses, dimensions, feature
  counts, lifecycle states, finishes, suppliers and BOMs. An item may list
  `previous_revisions` (WRN-1001 has revision A with another material);
- six published knowledge entries in `dataset.knowledge` (a torque procedure, a known issue, a
  change notice, a best practice, a surface finish standard and a draft procedure), seeded into
  the knowledge layer by `key`;
- 135 assistant questions (set version 3) across lookups, current-item context, filtered searches, where-used,
  comparisons, empty results, unsupported write requests, ambiguous questions, assembly
  structure (BOM contents and quantities, CAD feature counts, revision history; added with the
  AI-04 tools), follow-ups (AI-06: a case's `setup` questions are asked first in the same
  conversation, and only the last question is scored) and knowledge (L1: questions answered from
  the published knowledge, with the knowledge titles the answer must cite in
  `expected_sources`). Version 2 adds 27 questions on the newer features (L2-L4), all on the
  Falcon line so the earlier cases keep their answers: change impact (an open change
  `ECO-FLC-0042`, a checkout), drawing questions (structured Inventor drawing data on
  `FLC-4001`), shape similarity (recorded geometry on five similar plates and a pin), fix
  guidance (a missing-reference failure, a timeout, a succeeded job), revision insights (a
  material and hole-count mismatch, a likely duplicate, a missing material) and action proposals
  (L4). Version 3 adds eight `viewer` questions about the 3D view of `KST-2001`, asked from a page
  that has one. Each case lists
  the tools the answer needs, the facts it must state, the part numbers it must reference, facts
  it must not state, and whether evidence citations are required;
- 10 `/ai/search` result-membership cases and 5 ranking cases on the same data.

Action cases (category `action`), and the change impact cases that need open engineering
changes, ask as a designer (`"role": "designer"`, user `modelryx-evaluation-designer`), because
only authors are offered the proposal tools and open changes need the designer or reviewer role.
`expected_proposals` lists exactly the proposals the answer must prepare (`[]`: none, for a
plain question or a delete request). A proposal the assistant prepares is never applied: the
runner fails any case whose proposal is not pending (`applied_proposal_count`, gate 0) and
reports `proposal_accuracy` (gate 90%, models only).

Viewer cases (category `viewer`) send what the 3D view is set to (`view`), and `expected_view` is the
change the answer must make: which parts it hides or selects, how it cuts or colors. `null` means that
the view must stay as it is, as for a plain question about the parts. `view_accuracy` (gate 90%, models
only) is the share of cases with exactly that change. Six of the eight cases need the model. To run only
these, add `--category viewer`.

To run only the newer features, for example on Haiku in Docker, with `ANTHROPIC_API_KEY` set in
the shell (it is passed through, never typed into the command):

```powershell
docker compose --profile test build test
docker compose --profile test run --rm -e ANTHROPIC_API_KEY -v "${PWD}\eval-results:/out" test `
  python -m modelryx.assistant.evaluation --eval-set tests/ai_eval/assistant_eval_v1.json `
  --provider anthropic:claude-haiku-5-5 --no-deterministic `
  --category change_impact --category drawing --category shape `
  --category fix_guidance --category insights --category action `
  --output /out/assistant-v2-newer.json
docker compose --profile test rm -sf db-test
```

The runner seeds the dataset (idempotently, by part number) and sends every question through the
real API in process. Use a dedicated evaluation database, never a live one; it refuses
`MODELRYX_ENVIRONMENT=production`.

```powershell
$env:PYTHONPATH = "src/server"
python -m modelryx.assistant.evaluation `
  --eval-set tests/ai_eval/assistant_eval_v1.json `
  --provider anthropic:claude-sonnet-5-5 `
  --pricing my-pricing.json `
  --output assistant-report.json
```

Without `--provider`, only the deterministic assistant runs; it is included as a baseline unless
you pass `--no-deterministic`. `--category search --max-cases 10` runs a cheap slice, and
`--seed-only` just seeds the data so you can try questions in the UI.

Per model the report gives pass rate, fact recall, tool-selection accuracy, reference recall,
citation validity, supported-claim rate, source recall (knowledge cases), forbidden facts stated, model answer rate (answers not
replaced by a server fallback), pass rate per category, latency, cost, and the `/ai/search` result
and ranking metrics. Release thresholds: pass rate 85%, fact recall 90%, tool selection 90%,
reference recall 90%, source recall 90%, citation validity 95%, supported claims 98%, no
forbidden facts, proposal accuracy 90% and no applied proposals.

Citation validity only says that an answer's `[Tn]` IDs exist. The supported-claim rate (AI-11)
says whether the cited evidence actually states what the answer claims: the server checks every
cited sentence's part numbers, values with units, revision codes and lifecycle states against
the evidence it cites and stores the result with the message; the runner reads it back. A case
with an unsupported or miscited claim fails ("cited claims not backed by their evidence"), and
each case row lists `unsupported_claims` and `uncited_facts` (checkable facts with no citation).
Since L1 the model claim verifier also judges the cited claims the rule check cannot (counts,
comparisons, materials, free text); its verdicts count toward the same rate
(`model_claims_checked` gives their number), and its unsupported claims fail the case with the
model's reason. The deterministic baseline has no citations, so both citation metrics apply to
models only. The
scripted oracle in `test_ai_tool_coverage.py`, which copies tool results, must score 100%; that
guards against false positives in the check.

## What the first runs showed (mocked providers, 2026-12-10)

This is the baseline log from the first runs, when the set had 78 questions. Fixes since then
are noted on each finding.

- The deterministic assistant answers 5 of 78 questions; the other 73 return HTTP 422. This is the
  baseline for AI-02. (Fixed by AI-02: unanswered questions now get a guidance answer.)
- Even with tools on, questions the intent classifier maps to deterministic intents without an
  open item (for example "What material is KST-1001 made of?") still return 422. (Fixed by
  AI-03: they go to the tool loop.)
- A model that returns exactly the deterministic parse still scores 0% required-warning recall,
  because the model path never surfaces interpretation warnings, and `AISearchInterpreter`
  replaces a limit the user asked for ("newest 10") with the request limit. (Fixed by AI-07.)
- The Anthropic adapter forces a tool choice (`tool_choice` `tool` for structured output, `any`
  on the first tool turn). Anthropic documents that Claude Opus 5.5 and Claude Sonnet 5.5 reject
  forced tool choice with HTTP 400, so with those models every call would fall back. Expect a
  near-zero model answer rate for them until the adapter is changed; older Claude models and
  other providers are unaffected. (Fixed by AI-03: the adapter sends `auto` for those models.)
- Deterministic `/ai/search` misses "exactly N holes", mass comparisons ("heavier than 1 kg") and
  length comparisons ("longer than 200 mm") on the synthetic data (57.9% result recall).

## Tools on by default and more tools (AI-03 / AI-04, 2026-12-10)

`server/tests/test_ai_tool_coverage.py` runs the whole set through a scripted "oracle" model
that follows each case's `expected_tools` plan and copies tool results into a cited answer. It
does not measure model quality (it searches only by part number, so the 31 filtered-search
questions fail for it); it shows which questions reach the tool loop and whether the tools they
need exist. Same harness, same 86 questions, before (main at c088a1c) and after:

| Oracle model | Pass | Tool selection | Model answered | Structure (7) | Lookup (12) | Limitation (5) |
|---|---|---|---|---|---|---|
| Accepts forced tool use, before | 18.6% | 64.0% | 95.3% | 0/7 | 2/12 | 1/5 |
| Accepts forced tool use, after | 38.4% | 98.8% | 94.2% | 7/7 | 5/12 | 5/5 |
| `claude-opus-5-5` (400 on forced tool use), before | 1.2% | 8.1% | 37.2% | 0/7 | 0/12 | 1/5 |
| `claude-opus-5-5`, after | 38.4% | 98.8% | 94.2% | 7/7 | 5/12 | 5/5 |

- Material, hole and feature questions with no item open now reach the tools instead of ending as
  a suggestion. The one question that still skips the model ("Does this part have a material
  assigned?" with the part open) is answered correctly by the deterministic handler.
- Claude Opus 5.5 / Sonnet 5.5 now work with tools: the adapter no longer forces `tool_choice`.
- Answers to write requests ("Delete KST-1003") now say the assistant is read-only.
- A real model still has to be run with an API key for quality numbers (pass rate, fact recall).

## Parser constraints kept on the model path (AI-07, 2026-12-10)

`server/tests/test_search_interpretation_merge.py` runs the 252-case search corpus through
`AISearchInterpreter` with two stand-in models (`server/tests/search_model_doubles.py`): an echo
model that returns the parser's request, and a lossy model with typical slips (drops "no
material", reads "without holes" as "with holes", drops exact counts, mass, lifecycle,
identifiers and material grades, skips inch conversion, leaves ignored words in the text terms).
Before is the model path as it was (model request as validated, page size forced, no warnings):

| Model | Critical-filter match | All-field match | Warning recall | Cases passed |
|---|---|---|---|---|
| Parser only (reference) | 100% | 100% | 100% | 252/252 |
| Echo model, before | 98.1% | 84.1% | 0% | 212/252 |
| Echo model, after | 100% | 100% | 100% | 252/252 |
| Lossy model, before | 43.9% | 38.1% | 0% | 96/252 |
| Lossy model, after | 100% | 100% | 100% | 252/252 |

The 10 `/ai/search` result cases of the assistant eval set, through the real endpoint with the
lossy model: precision 27.3% to 100%, recall 15.8% to 57.9% (the parser-only figure), exclusion
correctness 92.8% to 100%, unexpected results 8 to 0. The merge cannot add what the parser cannot
read, so recall above 57.9% still depends on the model itself; a real provider run is still due.

## Follow-up questions (AI-06, 2026-12-10)

Eight `follow_up` cases on the Wren valve line ask a setup question, then a follow-up: "Now only
the released ones" and "Only the ones made of brass" after a search, "What about rev A?" (with
the part open, and after naming it), "What about rev C?" (no such revision), "Where is it used?",
"Only the released ones" after a where-used question, and "What about WRN-1003?".
`server/tests/test_assistant_follow_up.py` scores them with follow-ups off
(`MODELRYX_AI_ASSISTANT_FOLLOW_UP_TURNS=0`, the behaviour before AI-06) and on:

| Assistant | Follow-ups off (before) | Follow-ups on (after) |
|---|---|---|
| Deterministic (no provider) | 0/8 | 8/8 |
| Scripted oracle model (tools on) | 0/8 | 8/8 |

The whole set with the deterministic assistant, main against this change (same harness and
94 questions): pass 15/94 to 31/94. Besides the 8 follow-ups, item questions that name one part
number with nothing open are now answered by the deterministic handlers (lookup 0/12 to 4/12,
structure 0/7 to 4/7); no case got worse.

## Knowledge grounding and the claim verifier (L1, 2026-12-10)

Six `knowledge` cases ask about the published knowledge in `dataset.knowledge`: a torque value,
a known casting issue, the reason for a material change, seal storage, a surface finish and a
draft deburring procedure (the answer must say it is a draft). Each must cite the expected
knowledge title in `sources`.

| Assistant | Knowledge cases before L1 | After |
|---|---|---|
| Deterministic (no provider) | 0/6 (no knowledge in answers) | 5/6 (matching passages quoted with their sources) |
| Scripted oracle model (tools on) | 0/6 (no `search_knowledge` tool) | 6/6, grounded before the first turn |

The deterministic miss asks "why" a part changed, which the deterministic assistant reads as
an item question and answers with guidance. The other 94 questions, deterministic assistant,
main against this change: 31/94 both, no case changed. The oracle run (`test_ai_tool_coverage.py`)
now also answers the claim verifier's call; it reports every claim supported, so its
supported-claim rate stays 100% with the model-checked claims included. Unit tests with a
scripted verifier (`server/tests/test_assistant_knowledge.py`) cover unsupported verdicts,
provider failures and the off switch. Real-model results (grounding precision, verifier
agreement with reviewers, the extra call's latency) wait for a provider key and the pilot gates
([pilot release](pilot-release.md)).

## First real Claude Haiku 5.5 runs (2026-12-18/19)

Full assistant set, Claude Haiku 5.5, embeddings off (`-e MODELRYX_AI_EMBEDDING_MODEL=`):

| Run | Pass | Facts | Citations | Model answered | Cost |
|---|---|---|---|---|---|
| main after Modelryx PR 59 | 56% | 90.0% | 78.3% | 78% | $0.33 |
| after PR 60 (final-turn note, 4 rounds, checker fixes) | 71% | 95.6% | 96.4% | 95% | $0.36 |

Scoring rules changed afterwards, for cases where the model's answer matched the data:

- An `expected_tools` entry may list alternatives as `"a|b"`: any one of them counts, because
  several tools read the same fact (material from `get_item_revision` or
  `get_item_properties`). The oracle model uses the first.
- Citations are required only when the model wrote the answer (`intent` `TOOL_ASSISTED`).
  With tools on, where-used and metadata questions about the open item are still answered
  straight from the records, without evidence IDs.
- Seeded parts mark their CAD feature counts complete, so `get_item_properties` reports zero
  holes as absent, the same reading `/ai/search` gives (it reported "unknown" before).
- Corrected expectations: `context-hrn-1006` (the dataset has revision A only) and
  `structure-hrn-1004-revisions` (accepts "A" in a revision table).
- After the rebuilt run at 84% (2026-12-19): `context-hrn-1006` also accepts
  `get_revision_history`, and `compare-osp-1003-hrn-1003-material` accepts "not made of the
  same". The same run showed `search_items` finding nothing for material family "Brass":
  families are now normalized ("Brass", "Stainless Steel", "Aluminium").
- After the run at 85% (2026-12-19): four of the six unsupported claims were the checker's.
  A sentence that borrows a citation from a neighbouring sentence now counts as uncited, not
  unsupported, when that citation does not back it, and `[T1, from the search result]` or
  `[T1, T3]` count as citations. An answer that only says nothing matched and adds no number,
  part number, revision or state beyond the question ("No Heron part weighs more than 10 kg")
  is kept without a citation (and without links) instead of being replaced by the raw
  evidence, which listed every part searched.
  The prompt asks the model to leave out knowledge passages that do not apply and near-miss
  parts. Search `length_mm` is now the longest bounding-box side (it was the Y extent, so a
  shaft modelled along X was never "longer than 200 mm"), and "longer/shorter than X" without
  a trailing "long" is parsed as length.

## Haiku on eval set v2 (2026-12-20)

First run of the 127-question set (`anthropic:claude-haiku-5-5`): pass 93.7%, facts 96.0%,
tools 98.4%, refs 96.9%, citations 98.9%, supported claims 99.2% of 263, proposal accuracy
100%, no applied proposals, p50 7.9 s. Shape, fix guidance, insights and action cases all
passed. The only gate missed was forbidden facts (8, gate 0). Fixes that followed:

- Text search terms may now match different fields: "osprey" in the item name and "anodized"
  in the revision metadata used to find nothing, so the model fell back to listing whole
  families (the source of all 8 forbidden facts).
- New search filter `geometry.thickness_mm` (shortest bounding-box side) for "thinner than"
  and "N mm thick". Size filters no longer match parts without recorded geometry (stored as 0).
- With a drawing open, "What size are the holes on this drawing?" and "Who drew this drawing?"
  read the drawing data and the title block.
- Administrators see open engineering changes, in change impact and in the change list.
- Prompt: candidates from a search that did not apply every filter are never listed, also when
  the tool budget runs out; always call a tool before answering.
- Citation check: a part number the user mistyped and no evidence contains is a quote, not a
  claim; search results now carry each revision's lifecycle state.

Rerun after those fixes (2026-12-21): pass 92.1%, facts 99.6%, tools 100%, refs 100%,
supported claims 98.0% of 256, p50 6.6 s, p95 11.4 s; six of the eight failures fixed, eight
others failed (run variance plus four causes), forbidden facts 10. Follow-up fixes:
every single-revision tool result carries the revision's lifecycle state (answers cited
"working" to results without it); `material_presence: missing` matches parts only (assemblies
never record a material); `search_items` rows carry uploaded properties such as finish and
supplier, so the model needs no read per item; prompt: no unrequested where-used or BOM
lookups, and never name excluded search results.

Rerun after those fixes (2026-12-21): pass 96.9% (123 of 127), facts 99.1%, tools 100%,
refs 99.5%, citations 100%, supported claims 99.6% of 246, proposal accuracy 100%, p50 5.6 s,
p95 11.8 s; forbidden facts 1 (was 10), the only gate missed. Follow-up fixes: the model's
answer is tidied before the citation check. A part number with one wrong prefix letter that
matches exactly one evidence part number ("OP-2001" for OSP-2001, written by the model) is
rewritten, and an uncited sentence that names a part found only in an uncited knowledge
passage (the model explaining a passage it did not use) is dropped. Prompt: change impact
answers name the affected assemblies, or say plainly that the part is used in none. The
`impact-flc-1004-unused` case also accepts "no downstream impact".

Run with those fixes (2026-12-21): pass 98.4% (125 of 127), supported claims 100% of 259,
forbidden facts 3, all from `search-kestrel-titanium` (Haiku listed the three Kestrel gearbox
assemblies and asked which one was meant). Prompt: a product or family name in a question
about part attributes is the search scope, not an assembly to pick. The
`compare-osp-1003-hrn-1003-material` case also accepts "they are not".

## gpt-5.4-nano on eval set v2 (2026-12-21)

A full run cost about $0.50 (2.1M input, 55k output tokens): pass 80.3%, six gates missed.
Ten cases ended at the tool round limit; in six of them no tool call ever completed (each
rejected call only said "match the argument schema"). General fixes, for every model:
- A rejected tool call now tells the model where its arguments failed (field and problem,
  never the rejected values), and the stored tool execution keeps the same list.
- When the model still asks for tools after its last round, it gets one more turn whose tool
  calls never run; a cited answer from that turn is used instead of the round-limit summary.
- Reports count failed tool calls (`failed_tool_call_count`, per case `tools_failed`).
- Fact matching ignores typographic quotes ("can’t") and Markdown emphasis ("**A**").
The other failures (mangled part numbers, wrong tool, missing refusal) are the model's.

## 3D view questions with gpt-5.5 (2026-12-24)

The eight `viewer` cases of eval set v3 with `openai:gpt-5.5`. The model described the right parts and
directions in both runs. Median time per answer was 4 to 5 s, and the eight questions cost about $0.63.

| Run | Pass | Missed |
| --- | --- | --- |
| First | 6 of 8 | `viewer-nothing-matches`, `viewer-not-released` |
| Second, after shorter instructions | 6 of 8 | The same two |
| Only these two, after the fixes below | 2 of 2 | |

- "Highlight the impellers" matched nothing, but the picture still moved, because the model also asked to
  clear the selection and to fit the picture. The server now leaves such preparations out when no part is
  found.
- "Not released yet" was ambiguous: a superseded part was released once. The case now asks for the parts
  that somebody is still working on (`viewer-in-work`).

The other six cases were not repeated after these fixes. Use `--category viewer --max-cases 8`: without
`--max-cases`, a run also asks the 15 search questions, which cost another $0.50.

## Classification suggestions (C3, 2026-12-21)

`python -m modelryx.classification_eval` (from `server/`) scores class and attribute-value
suggestions on `tests/ai_eval/classification_eval_v1.json` (35 items, 16-class starter tree,
five "hard" items that need standard numbers or synonyms). Add `--model` to include the
configured chat model and `--set my_set.json` for your own items. With rules only, all 30
plain and no-class items are right and 0 of 5 hard items. A model run has not been recorded
yet; it should lift the hard items without losing plain ones. Details:
[part classification](../architecture/part-classification.md#classification-suggestions-c3).

Second nano run with those fixes (2026-12-21, about $0.52): pass 84.3%, round-limit
fallbacks 0 (was 10), citations 100%, forbidden facts 9; 37 rejected search_items calls.
Follow-up fixes:
- Part numbers the question names are resolved up front (`resolved_parts`: item and current
  revision IDs, readable items only), so the model can call revision tools without a search.
- A search with no results carries a `hint` to drop filters the question did not ask for
  and to search a part number as one exact term.
- A tool's 400/422 rejection goes back to the model as a fixable argument error with its
  problem (403/404 stay "unavailable" so inaccessible items are not revealed).
- `get_item_properties` returns mass and bounding box; a missing or zero mass is "not
  recorded", never 0 kg.
- When the model's answer to a change request is not used, the fallback still opens with the
  read-only notice instead of only the evidence summary.
