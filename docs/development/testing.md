# Testing Modelryx

Commands run from the repository root unless indicated otherwise. CI's implemented checks are
in `.github/workflows/ci.yml`; this guide does not imply enforced coverage percentages or a
frontend test framework that is not installed.

## Isolated backend tests

Tests require `MODELRYX_ENVIRONMENT=test` and a database named `modelryx_test`. Fixtures refuse
other databases. Use a separate Compose project so reset/init services cannot affect application
services:

```powershell
docker compose -p modelryx-check --env-file .env.example --profile test run --build --rm test pytest -q
```

This initializes `db-test`, intentionally resets that project's test schema, then executes the
test image. Never point these services at a live database. A different test-only environment
file can replace `.env.example`; example secrets are not production values. For a targeted run,
append paths such as `tests/test_freecad_worker_routing.py` rather than the full suite.

```powershell
docker compose -p modelryx-check --env-file .env.example --profile test down
```

The application database is `modelryx`; the isolated test database is `modelryx_test`.
Tests cover auth, artifacts/snapshots, staging, lifecycle, managed BOMs, publication, workers,
operations and optional AI/search boundaries. Read `server/tests/conftest.py` before running
outside Docker. Install `worker-sdk` and `server[dev]` and configure a dedicated PostgreSQL/pgvector
test database for host tests; SQLite is not a substitute for these integration tests.

## SDK and worker unit tests

```powershell
python -m pip install './worker-sdk[conformance]' pytest -r workers/freecad/standalone/requirements.txt
python -m pytest -q worker-sdk/tests
cd workers/freecad
python -m pytest -q tests
```

FreeCAD's pytest configuration supplies its converter/import paths. Unit tests use fakes and
fixtures rather than requiring native FreeCAD. Use a short pytest temporary path on Windows
when nested paths exceed filesystem limits. Golden, dependency and production native fixtures
run separately in the FreeCAD runtime; see [the worker guide](../../workers/freecad/DEVELOPMENT.md#build-and-test).

From `workers/step/`, install pytest, FastAPI, HTTPX, python-multipart, NumPy and trimesh, then:

```powershell
python -m pytest -q tests/test_api_contract.py tests/test_component_bundle_api.py tests/test_component_bundle_units.py tests/test_glb_utils.py tests/test_step_text.py tests/test_step_annotations.py
```

Native OpenCascade checks require its image; see [STEP verification](../../workers/step/README.md#verification).

## Frontend and Local CAD Agent

From `front/`:

```powershell
npm ci
npm run check:lock
npm run typecheck
npm test
npm run build
npm run lint
npm run format:check
```

`npm test` runs the Vitest unit tests for API helpers, upload model logic and shared
components (see `front/README.md`). It runs in CI. Some CI lint/format checks are informational; inspect the workflow
before describing them as release gates. Native dialogs need manual qualification.

The [browser tests](../../e2e/README.md) check whole workflows, from sign-in to release, in Chromium
against a stack of their own. They run in CI too. From `e2e/`: `npm run stack:up`, then `npm test`.

The agent and the FreeCAD preprocessor use executable .NET harnesses, not `dotnet test`:

```powershell
dotnet run --project workers/freecad/preprocessor-host-tests
dotnet build local_cad_agent/tests/Modelryx.LocalCad.Agent.Tests -c Release -m:1
dotnet local_cad_agent/tests/Modelryx.LocalCad.Agent.Tests/bin/Release/net10.0/Modelryx.LocalCad.Agent.Tests.dll
```

These check CAD-system routing and package/native integration seams. Real vendor SDK and licensing
checks remain separate.

## Ask Modelryx pilot

Run the locked search corpus, provider fallback checks, and the linked search,
comparison, and change-review journey on the isolated PostgreSQL test database.
The journey sets both provider allowlists to empty and fails if any provider
request is attempted. It uses synthetic parts, assemblies, and revisions.
The assembly impact cases use a scripted chat adapter on the same synthetic
database. They check working BOMs, frozen release baselines, partial traversal,
and whether a reader is prevented from seeing an inaccessible assembly.

```powershell
docker compose -p modelryx-ai-pilot --env-file .env.example --profile test run --build --rm test pytest -q `
  tests/test_search_reliability_evaluation.py `
  tests/test_ai_adapters.py `
  tests/test_revision_comparison_logic.py `
  tests/test_engineering_changes.py::test_ask_modelryx_pilot_keeps_release_and_comparison_evidence_linked `
  tests/test_query_feedback.py::test_pilot_assembly_impact_uses_exact_current_or_released_bom `
  tests/test_query_feedback.py::test_global_assembly_impact_rechecks_paths_in_private_history
docker compose -p modelryx-ai-pilot --env-file .env.example --profile test down
```

For a timed user pilot, prepare two equivalent sets of readable revisions and
change orders with known answers. Give each participant one set with Ask Modelryx
and the other with the standard workflow. Alternate the order across participants.
Enable the configured chat provider and AI tools for the assembly impact task.

| Task | Evidence that counts as complete |
| --- | --- |
| Find a part and refine to released revisions | Open the correct item revision and explain which applied filters identify it. |
| Explain a revision change | Report the exact before and after value with its unit, and open both recorded content snapshots. |
| Review a change order | Identify the affected released assembly and recorded quantity, and open the source of the first release blocker. |
| Check assembly impact | Find the specified part revision, open the correct assembly revision for the requested scope, and report the recorded quantity and any coverage limit. |

Generate a local observations template and fill in the commit, dataset, date,
and provider configuration. Add both workflows for each task and use
pseudonymous participant IDs. Record failed attempts with `completed: false`.
For an incomplete trial, keep `completed` and `elapsed_seconds` as `null`.
Use `review` to record the independent domain reviewer's counts for supported
claims, reviewed claims, and unauthorized disclosures. Keep raw answers and
credentials out of the observations file.

```powershell
python scripts/score_ai_pilot.py --template | Set-Content -Encoding utf8 pilot-observations.json
python scripts/score_ai_pilot.py pilot-observations.json --require-targets
```

The JSON report includes per-task outcomes and sample sizes. Its time comparison
uses participant-task pairs with a verified answer in both workflows. The pilot
targets are at least 90% task completion, 30% lower median time, 98% factual-claim
support, and zero observed unauthorized disclosures. Incomplete trial sets or
evidence reviews leave the affected targets pending. `--require-targets` exits
with status 1 when any target is pending or misses its threshold.

Record the PostgreSQL integration result, production-like p95 latency, release
authorization checks, and domain sign-off separately.

### Pilot latency

Fill in a benchmark profile with the deployed commit, dataset, hardware, provider
configuration, and representative cases. Each case uses a query that finds the
current revision, a distinct released revision of that item, their saved
comparison with recorded snapshots and differences, and an in-review change
order that references the comparison. Set `MODELRYX_PILOT_TOKEN` from a test
user who can release the sampled change orders. Keep credentials out of the
profile. The benchmark runs on a test
deployment because search and explanation requests create AI history, cached
explanations, and audit events.

```powershell
python scripts/benchmark_ai_pilot.py --template | Set-Content -Encoding utf8 pilot-benchmark.json
python scripts/benchmark_ai_pilot.py pilot-benchmark.json --url http://localhost:8000 --iterations 20 --warmups 1 --require-targets
```

Use `chat_mode: "provider"` to qualify model-assisted search. The runner flags
deterministic fallback in that mode. A `deterministic` profile measures operation
with chat disabled. Cases run sequentially in profile order. Each measured
iteration exercises assisted search, equivalent structured search, a released-only
refinement, a saved comparison, its explanation, and change review. Reports
show p95 request time, errors, and skipped steps per operation. The search gates
require structured search execution under 500 ms and assisted search request
time under 5 seconds. Comparison explanation timings include cache hits. The
report counts responses that reuse an explanation observed earlier in the run,
including during warmup. Record the cache conditions when comparing runs.

Each iteration also asks the case's query through the streamed assistant endpoint.
The report's `assistant_stream` row has the p95 time to the finished answer and
`first_text_p95_ms`, the p95 time until the first draft text (or the finished answer
when no draft was streamed). The `assistant_first_text` target is under 2 seconds.
An answer counts only when it finishes without an error and cites the case's current
revision. The [pilot release gates](../ai/pilot-release.md) use the provider-mode
result.

To include assembly impact, generate the provider profile below. The benchmark
uses description mode so it measures provider tool calls. Use a part-number
question such as “Find part ABC-100” per case and record the expected assembly
revision IDs for each scope, including an empty list when there is no use. Choose
fixtures where scopes have different answers and include a known partial traversal. Set each scope's
`coverage` to `complete` or `partial` to match the fixture.

```powershell
python scripts/benchmark_ai_pilot.py --template --assembly-impact | Set-Content -Encoding utf8 pilot-benchmark.json
```

The report includes p95 request latency for current and released scopes. Each successful
probe requires a cited where-used result, exact revision matches, the expected
coverage, a warning for partial answers, and confirmation that the query was
not retained. Run the filled profile with the same benchmark command above.

## External qualification

Use the [SDK probe](../../worker-sdk/README.md#sdk-development) on a disposable real source.
It creates a real worker job and checks auth, capabilities, multipart submission, replay/conflicts,
status, output hashes and terminal cancellation. Separately qualify active cancellation, restart
recovery, native accuracy, source immutability, nested/repeated references and managed BOM review.

Useful server regressions include `test_external_workers.py`, `test_freecad_worker_routing.py`,
`test_admin_cad_workers.py` and `test_operations.py`. A working worker API does not prove the server
accepts every advertised optional output role.


## Neutral native-upload contract

`npm --prefix front run test:upload` checks upload proposals using fictional CAD formats.
It verifies managed Item identities, occurrence names, drawing Artifacts, and package support
files without a native SDK or browser runtime. The local agent has its own SDK-free checks:

```powershell
dotnet run --project local_cad_agent/tests/Modelryx.LocalCad.Agent.Tests
./local_cad_agent/tests/Test-WindowsInstaller.ps1
```

External adapter implementations and native application qualification belong in the worker's
repository. The platform tests the shared protocol and artifact publication boundary.


## Frontend API client contract

`npm --prefix front run test:api` checks that authenticated requests stay under the
configured API URL, JSON payloads retain falsy values, and expired sessions clear credentials
and notify the sign-in flow. These checks run in Platform CI alongside the upload contract.


## FreeCAD CI boundary

FreeCAD is an independent external worker. Its workflow triggers only for non-Markdown changes
inside `workers/freecad/` or `worker-sdk/`, or manual dispatch. Server, frontend and workflow-only changes
do not run its native builds. FreeCAD-only changes skip platform build/test jobs; worker security
scanning runs in FreeCAD CI and repository safety still runs globally. The worker's Docker
context, tests, SDK snapshot and metadata
contract are all inside that directory. Upstream contract updates require an explicit snapshot
refresh reviewed as a worker change. See [worker validation](../../workers/freecad/DEVELOPMENT.md#ci).

Because this workflow is path-filtered, do not require its status globally for unrelated PRs;
GitHub can leave path-skipped required checks pending. Platform CI remains independently required.
