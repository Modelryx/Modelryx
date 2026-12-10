# Ask Modelryx pilot release gates

Ask Modelryx ships to pilot users labelled **Preview**. It loses the label only when
every gate below passes for the exact commit, search corpus and chat model being
deployed. This page lists the gates, the command that produces each piece of evidence,
and how to check them all at once. It closes architecture finding M9 and AI review
finding AI-12 (plan item S10).

## The gates

| Gate | Target | Evidence command | Waits on |
| --- | --- | --- | --- |
| Locked search corpus, deterministic parser | All corpus thresholds and qualification checks pass | `python -m modelryx.engineering_search.evaluation ... --partition locked --release` | Nothing |
| Search interpretation with the release chat model | Critical-filter exact match at least 98%, model answers at least 95% of cases, other corpus thresholds | `python -m modelryx.engineering_search.evaluation ... --partition locked --provider <model>` | Provider key |
| Assistant question set with the release chat model | Pass rate at least 85%, fact and reference recall at least 90%, tool selection at least 90%, citation validity at least 95%, supported claims at least 98%, zero forbidden facts | `python -m modelryx.assistant.evaluation --eval-set ... --provider <model>` | Provider key |
| Latency, deterministic | Structured search execution p95 under 500 ms, assisted search p95 under 5 s | `scripts/benchmark_ai_pilot.py` with a deterministic profile | Agreed dataset and hardware |
| Latency, provider | The same targets with the release chat model, no fallback | `scripts/benchmark_ai_pilot.py` with a provider profile | Provider key |
| Streamed first text, provider | First visible answer text p95 under 2 s | The same provider benchmark (`assistant_stream`) | Provider key |
| Five-user fixed-task study | At least 5 participants; completion at least 90% overall and 80% per task; median time 30% lower; supported claims at least 98%; zero unauthorized disclosures | `scripts/score_ai_pilot.py` | People |
| Sign-off | Product, engineering and domain names, date, commit, corpus version, decision `approve` | `check_ai_pilot_gates.py --template sign-off` | People |
| Defect review | Zero open severity-1 and severity-2 search or answer defects on release day | `check_ai_pilot_gates.py --template defect-review` | People |

The thresholds come from the evaluation code (`RELEASE_THRESHOLDS`,
`PROVIDER_THRESHOLDS` and `ASSISTANT_THRESHOLDS`) and from the pilot scripts; this
page does not set its own. Every report records the commit it ran on (set
`MODELRYX_COMMIT` when running from an image without `.git`), and a gate fails when
the commit, corpus version, question set version, dataset or hardware differs from the
release manifest, or when a run covered only part of the corpus or question set
(`--max-cases`, `--category`).

## Producing the evidence

Run everything from a checkout of the release commit, against a test deployment or the
isolated evaluation database. Keep the evidence files together in one folder, for
example `pilot-evidence/`, outside the repository.

```powershell
# 1. Locked corpus, deterministic (no key needed). From server/.
python -m modelryx.engineering_search.evaluation `
  --corpus tests/search/search_reliability_v1.json `
  --schema tests/search/search_reliability.schema.json `
  --partition locked --release --output ..\pilot-evidence\search-corpus.json

# 2. Locked corpus with the release chat model (needs the key, see model-evaluation.md).
python -m modelryx.engineering_search.evaluation `
  --corpus tests/search/search_reliability_v1.json `
  --schema tests/search/search_reliability.schema.json `
  --partition locked --provider anthropic:claude-sonnet-5-5 `
  --output ..\pilot-evidence\search-provider.json

# 3. Assistant question set with the release chat model (needs the key and the
#    evaluation database).
python -m modelryx.assistant.evaluation --eval-set tests/ai_eval/assistant_eval_v1.json `
  --provider anthropic:claude-sonnet-5-5 --output ..\pilot-evidence\assistant-eval.json

# 4 and 5. Latency, deterministic then provider, on the agreed dataset and hardware.
#    Fill in a profile per mode (see development/testing.md#pilot-latency).
python scripts/benchmark_ai_pilot.py pilot-evidence\benchmark-deterministic-profile.json `
  --url http://localhost:8000 --iterations 200 --warmups 1 `
  | Set-Content -Encoding utf8 pilot-evidence\benchmark-deterministic.json
python scripts/benchmark_ai_pilot.py pilot-evidence\benchmark-provider-profile.json `
  --url http://localhost:8000 --iterations 200 --warmups 1 `
  | Set-Content -Encoding utf8 pilot-evidence\benchmark-provider.json
```

The benchmark now also asks each case's query through the streamed assistant endpoint
(`POST /api/v1/ai/assistant/messages/stream`) and records `first_text_p95_ms`: the time
until the first draft text, or the finished answer when no draft was streamed. A
streamed answer only counts when it finishes with an answer that cites the case's
current revision. `streamed_samples` says how many answers showed draft text first.

For the five-user study, follow
[Ask Modelryx pilot](../development/testing.md#ask-modelryx-pilot) and save the filled
observations file (not the scored output) as `pilot-evidence/user-study.json`; the gate
check scores it itself. For sign-off and the defect review, fill in the two record
templates.

## Checking the gates

```powershell
python scripts/check_ai_pilot_gates.py --template | Set-Content -Encoding utf8 pilot-evidence\pilot-gates.json
python scripts/check_ai_pilot_gates.py --template sign-off | Set-Content -Encoding utf8 pilot-evidence\sign-off.json
python scripts/check_ai_pilot_gates.py --template defect-review | Set-Content -Encoding utf8 pilot-evidence\defect-review.json
# Fill in pilot-gates.json: release commit, chat model, corpus and question set versions,
# the agreed dataset and hardware (exactly as in the benchmark profiles), and the file
# names of the evidence that exists so far. Leave the rest empty.
python scripts/check_ai_pilot_gates.py pilot-evidence\pilot-gates.json --markdown
```

Each gate shows `Pass`, `Fail` or `Pending` and what a pending or failed gate waits on.
The command exits 1 when any gate fails; `--require-all` also exits 1 while any gate is
pending. The JSON output's `release_stage` is `general` only when every gate passes.
Paste the Markdown table into the release record and update the
[release evidence](engineering-search.md#release-evidence) rows with the dated result.

## The Preview label

`MODELRYX_AI_RELEASE_STAGE` (default `preview`) is returned by `GET /api/v1/ai/status`
as `release_stage`. While it is `preview`, the Ask Modelryx panel and the `/ai` page
show a **Preview** label whose tooltip asks users to check important answers against
their cited sources. Set it to `general` only after `check_ai_pilot_gates.py` reports
`release_stage: general` for the commit you deploy, then restart the API.
