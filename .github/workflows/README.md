# Workflow layout

- `ci.yml` runs required backend schema initialization and tests, frontend checks, SDK tests,
  the Local CAD Agent tests on Windows and Linux, and repository checks. Backend coverage and the Trivy security report are uploaded as artifacts.
- `step.yml` runs STEP contract tests, a cached Docker build, native converter tests, and an
  authenticated smoke test when STEP or SDK inputs change, or when the workflow or classifier
  changes. See [the STEP change policy](../WORKFLOWS.md#step-ci).
- `freecad.yml` runs FreeCAD unit tests, native release gates and, on Windows, the tests and build of
  the local preprocessor for non-Markdown
  changes under `workers/freecad/` or `worker-sdk/`, and supports manual dispatch.
- `freecad-compatibility.yml` is manually dispatched for the FreeCAD version matrix.
  Failures for versions other than the supported production version are advisory.

Platform CI and STEP CI run on all pull requests and pushes to `main` and `develop`.
FreeCAD CI applies the path filters described above.
Superseded runs for the same workflow/ref are cancelled. Jobs have explicit timeouts.

Documentation-only changes skip the expensive build/test/Trivy jobs after a small
change-classification job. Repository safety always runs. Build-consumed READMEs,
license texts, code, configuration and unknown file types run full CI. Existing
required-check names are preserved; job-level skips avoid pending required checks.
See [the change policy](../WORKFLOWS.md#documentation-only-changes) for exact scope
and event comparison behavior.

## Quality reports

Full Ruff, ESLint, and frontend formatting checks are required. Existing lint
errors and formatting violations have been resolved. ESLint warnings remain visible
without failing the job. Trivy fails for fixable HIGH or CRITICAL findings, and
scanner failures also fail the job. SARIF is retained as an artifact so reports work
without GitHub Code Security or write permissions on fork pull requests. SARIF
severity filtering is explicitly enabled, and matching rule IDs and locations are
printed in the job log.

Worker unit tests use Python 3.11 to match the native worker images. Server and SDK
checks use Python 3.12, and frontend checks use Node 22. `frontend` checks the web app in `front/`.
Frontend CI installs the
committed lockfile with `npm ci`, without ad hoc package installs.
When updating dependencies, generate the lockfile in a clean directory without an
existing lockfile or node_modules and verify Linux glibc, musl, and Windows entries.

Native FreeCAD jobs free unused preinstalled runner SDKs before building. Backend
coverage data and XML reports are written under `/tmp`, which is writable by the
non-root test user. Coverage is required after passing tests; when tests fail before coverage is
written, collection warns and preserves the original test failure.

Frontend CI runs `npm run test:api` for authenticated API requests and
`npm run test:upload` for the neutral upload contract. It does not
install Playwright or run browser tests.

## Required checks

The `STEP worker` check now comes from STEP CI. If a ruleset requires it by workflow,
update the ruleset to reference `step.yml`. The path-filtered `FreeCAD worker` check
is suitable for worker-specific review policy.
