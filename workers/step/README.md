# STEP worker

Standalone asynchronous STEP processing service shared by Modelryx CAD integrations. It owns
STEP preprocessing, geometry conversion, metadata extraction, preview generation, validation,
and normalized job outputs. Modelryx owns publication into engineering records.
The service uses a geometry-processing contract distinct from the
[native CAD worker protocol](../../worker-sdk/README.md).

## Start the service

The main Compose stack starts this service automatically. From the repository root,
rebuild it with `docker compose up -d --build step-worker`.

For an independent deployment, set `MODELRYX_INTERNAL_WORKER_KEY` in your shell and
run from `workers/step/` (POSIX shell):

```sh
docker build -t modelryx-step-worker .
docker run --rm -p 127.0.0.1:8080:8080 \
  --env MODELRYX_INTERNAL_WORKER_KEY \
  --mount source=step-worker-data,target=/data/jobs modelryx-step-worker
```

Submit a file using the same credential:

```sh
curl -H "X-Modelryx-Worker-Key: $MODELRYX_INTERNAL_WORKER_KEY" \
  -H "Idempotency-Key: model-123" -F "source=@model.step" \
  http://localhost:8080/api/v1/jobs
```

Poll `/api/v1/jobs/{id}` and download its advertised outputs when state is `READY`.
Retain the job volume across restarts to preserve queue state and results.

## API surface

Component ZIP bundles may declare `geometryUnits: "millimeter"` in `manifest.json`. For this
contract, every component needs explicit `partId`/`occurrenceId`, `transformUnits: "millimeter"`
and a finite row-major world affine transform. Conversion preserves placement identities and adds
a meter-scale scene parent so mesh coordinates, translations and local edge metadata scale together.

STEP files need no declaration: they are read in millimeters whatever unit they use,
and their GLB is in meters.

Legacy bundles without `geometryUnits` retain their previous unit behavior.

Authenticated `/capabilities` advertises `component_bundle_input_units: ["millimeter"]` alongside
`component_bundle_to_glb`. External workers require this declaration before submitting assembly bundles.

The manifest may state the edges of STL components under `edges`: for each geometry file a flat list of
line pieces, `[x1, y1, z1, x2, y2, z2, ...]`, in the coordinates and unit of that file. They are written to the GLB
and the viewer draws and measures them. Without them the viewer finds edges by the angle between faces.
An invalid list is ignored with a warning.

Within a conversion job, repeated references to the same resolved geometry file reuse one read,
tessellation and edge extraction. Each placement retains its own transform, identity and color;
the cache is discarded after the job. This reduces repeated CAD processing without merging occurrences.

These changes live in this project's `app/main.py`, `converter/component_bundle_to_glb.py` and
`converter/glb_utils.py`. If the running service does not report `component_bundle_input_units`,
it is not running this updated source. From the project root on the server, deploy the current source
with `docker compose up -d --build step-worker`. Restarting an existing image does not rebuild it.

- `GET /health` — liveness probe
- `GET /ready` — readiness probe for script/storage availability
- `GET /metrics` — authenticated Prometheus queue and processing metrics
- `GET /capabilities` — authenticated contract and runtime capability payload
- `POST /api/v1/jobs` — authenticated job submission
- `GET /api/v1/jobs/{id}` — authenticated job status
- `POST /api/v1/jobs/{id}/cancel` — authenticated cancellation request
- `GET /api/v1/jobs/{id}/glb` — authenticated GLB download when `READY`
- `GET /api/v1/jobs/{id}/metadata` — authenticated metadata download when `READY`
- `GET /api/v1/jobs/{id}/preview` — authenticated structure-preview download when `READY`
- `GET /api/v1/jobs/{id}/raw-metadata` — authenticated raw STEP metadata download when `READY`
- `GET /api/v1/jobs/{id}/pmi` — authenticated download of the pictures of dimensions and tolerances. Only if the
  STEP file has some; the job then has the link `pmi`

### Dimensions and tolerances on the model

Construction surfaces, lines and points that a STEP file marks as hidden (`INVISIBILITY`, also through a layer)
are left out of the preview and of its size, area and volume. OpenCascade reads them like the rest of the
model, so `converter/step_visibility.py` gives it a copy of the file without them. Solids stay even if
they are hidden, as does a model that consists of hidden surfaces only. Files over 400 MB are read as they are.

STEP AP242 files can contain dimensions, tolerances, datums and notes on the model (PMI). Their values are in the
list `pmi` of the metadata, their pictures and the faces that they apply to in `pmi.glb`. Both are read from the
text of the file, not by OpenCASCADE; see [the design](../../docs/architecture/model-pmi.md) for the reasons.
If that fails, the model is converted without them, and `quality.warnings` or the log says why.
Capabilities report `pmi: true`.

The list `pmi_views` has the views that the CAD system saved for its annotations
([design](../../docs/architecture/model-cad-views.md)). An older Modelryx server refuses metadata with this list, so
update the server before or together with STEP worker 2.2. The same is true of 2.3, which adds the parts of an assembly
that a view hides (`hidden_parts`).

Since 2.4 the metadata is [PartMetadata 2.0](../../docs/architecture/partmetadata-v2.md): lengths are in mm, and the value and
unit of the file are in `source_value` and `source_unit`. **Update the Modelryx server and all CAD workers that use the
STEP worker (Inventor, Solid Edge, Creo) first.** Older versions of those cannot read the new annotations.

### Job states

`QUEUED` → `PROCESSING` → `READY`

Terminal alternatives:

- `FAILED`
- `CANCELLED`

Completed and failed jobs are removed after `STEP_WORKER_RETENTION_SECONDS` (24 hours by default).
## Queue reliability

Queued and in-progress jobs are persisted and resumed after a worker restart. Transient
I/O failures are retried with exponential backoff. A conversion that takes longer than
`STEP_WORKER_TIMEOUT_SECONDS` fails at once, so that one file does not hold a slot several times. Configure retries with
`STEP_WORKER_MAX_ATTEMPTS` (default `3`) and `STEP_WORKER_RETRY_DELAY_SECONDS`
(default `2`).

The executor accepts at most `STEP_WORKER_CONCURRENCY + STEP_WORKER_QUEUE_CAPACITY`
active and waiting jobs (queue capacity defaults to `32`). Additional submissions receive
HTTP `429` with `Retry-After`. Supplying `Idempotency-Key` (1–128 characters) makes a retried
submission return the original durable job instead of creating another conversion. A failed job
is converted again, unless the worker already used all of its own attempts on it or the
conversion took too long.

## Verification

`tests/test_step_pmi.py` and `tests/test_step_hidden.py` convert files and need OpenCascade, so they run in the image.

The CI STEP-worker job runs the API and converter contract suites without OpenCascade:

```sh
python -m pytest -q tests/test_api_contract.py tests/test_component_bundle_api.py tests/test_component_bundle_units.py tests/test_glb_utils.py tests/test_step_text.py tests/test_step_annotations.py tests/test_step_views.py tests/test_step_visibility.py
```

Run from `workers/step/` with the API/test, NumPy and trimesh dependencies installed. The API integration
test uploads a shared-prototype STL bundle and executes the real converter subprocess. It verifies
download hashes, occurrence IDs, meter-scale bounds, protected downloads and failed unsupported units.

After rebuilding the Compose service, run the real OpenCascade smoke test inside its container:

```sh
docker compose exec -T step-worker python /app/tests/compose_smoke.py
```

For single-root STEP parts, the converter attempts to preserve explicit surface colors per face,
falling back to the owning solid or root color. The smoke test generates a colored STEP solid with
a differently colored face and checks the resulting GLB. Multi-root and component-bundle color
mapping are separate paths and are not covered by this single-part color support.

That test checks ordinary STEP metadata outputs and a shared-STEP assembly with negative/rotated
placements, native edge metadata, exact occurrence IDs and meter-scale world transforms/bounds.
It uses the container's existing worker credential and a generated box; it does not edit source CAD.
