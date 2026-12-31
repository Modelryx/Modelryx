# FreeCAD worker: development guide

How the worker is built, tested and structured. To install and use it, read the [README](README.md).

- [Design](#design): what the worker does, its outputs and folders
- [Build and test](#build-and-test) and [CI](#ci)
- [HTTP service](#http-service): run it without the script, send a job, errors
- [Local preprocessor](#local-preprocessor): dependencies and packaging on the user's computer
- [What the worker extracts](#what-the-worker-extracts): components, holes, assemblies
- [New parts from a form](#new-parts-from-a-form) and [automatic drawings](#automatic-drawings)

## Design

This is the in-repository reference for designing other CAD workers. The worker extracts and converts
FreeCAD files. The Modelryx server owns Items, revisions, access, publication and the managed BOM. The
worker needs no server image, database, object storage or STEP service.

The worker and the local preprocessor are separate installations. The worker runs on a server; the
preprocessor runs on each user's computer and needs no worker key.

### Outputs

The authenticated capabilities endpoint advertises name/version, part/assembly/drawing kinds, `.fcstd`,
dependency analysis and these semantic output roles:

| Role | Media type | Purpose |
| --- | --- | --- |
| `native-snapshot` | `application/json` | Loss-minimized native extraction evidence |
| `part-metadata` | `application/json` | Normalized PartMetadata 2.0 |
| `model-preview` | `application/json` | Viewer navigation and occurrence IDs |
| `glb` | `model/gltf-binary` | Browser geometry |
| `drawing-pdf` | `application/pdf` | Native TechDraw pages, also those inside a part or assembly |
| `step` | `model/step` | Exact shapes of a part or assembly, for other CAD and CAM programs |
| `mesh-stl` | `model/stl` | Triangles of a part, for 3D printing |
| `mesh-3mf` | `model/3mf` | The same triangles, with their unit |
| `size-family` | `application/zip` | Measurements and files of every size of a part |
| `modelryx-preview` | `application/zip` | Existing PFG profile for the built-in remote client |

Generic Modelryx jobs require the first three roles and prefer GLB. Outputs include hashes,
sizes and generator/source provenance. Only requested roles are returned. GLB and model preview
are bounded, validated exports from the same PFG conversion, preserving occurrence identity.
The URL-based external PFG publication path is also supported.

### Folders

- `converter/` — server-side conversion, metadata normalization, edits, new parts and drawings
- `preprocessor/` — local-only root selection, dependency discovery, rebinding, and packaging
- `shared/` — low-level FCStd provenance and assembly-model inspection used by both processes
- `standalone/` — the HTTP service: `api.py` has the authenticated routes and bounded uploads, `conversion.py`
  checks requests and rebuilds the source safely, `jobs.py` is the durable queue with cancellation and expiry
- `modelryx_freecad_adapter.py` — runs each native conversion in a process of its own
- `preprocessor-host/` — the executable that the Local CAD Agent starts
- `contracts/`, `vendor/` — versioned copies of the metadata contract and the worker SDK
- `tests/` — unit tests; `tests/test_standalone_api.py` checks the contract without FreeCAD

### Write a worker for another CAD system

Implement the [worker SDK protocol](../../worker-sdk/README.md) when adapting another CAD
system; keep platform publication and database orchestration outside native adapters. Run the
SDK conformance probe against a licensed/native fixture as described there. Re-register after
changing capabilities. The [new worker guide](../../docs/workers/new-cad-worker-guide.md)
describes ownership, native evidence and generic publication boundaries.

## Build and test

The unit tests need only the files of this folder, not FreeCAD. Run them in this folder:

```powershell
python -m pip install ./vendor/worker-sdk -r standalone/requirements.txt -r requirements-test.txt
python -m pytest -q tests
```

The native tests run in the FreeCAD image. The `native-tests` target adds only worker-owned tests and contract
snapshots. Run them from the root of the repository:

```powershell
docker build --target native-tests -t modelryx-freecad-tests workers/freecad
docker run --rm modelryx-freecad-tests python converter/golden_integration_test.py
docker run --rm modelryx-freecad-tests python preprocessor/dependency_integration_test.py
docker run --rm modelryx-freecad-tests python converter/production_fixture_test.py
```

The Docker context is this folder alone. You can copy it to a checkout of its own; it needs nothing from the
platform.

The worker owns versioned SDK and PartMetadata snapshots with hashes and license provenance.
Adopt upstream updates explicitly using [the snapshot refresh workflow](contracts/README.md).
Native metadata and execution fixtures remain here; platform CAD plan selection and publication
validation belong to platform tests.

### Test with a Modelryx server

The opt-in server test `server/tests/test_freecad_remote_live.py` exercises managed publication
using a real standalone worker. Generate its linked-assembly inputs with
`workers/freecad/tests/generate_remote_fixture.py` in the FreeCAD runtime. Run the test against
the isolated Modelryx test database with `MODELRYX_TEST_FREECAD_WORKER_URL` pointing to the
worker, `MODELRYX_TEST_FREECAD_FIXTURES` pointing to the generated files, and
`MODELRYX_INTERNAL_WORKER_KEY` matching the worker. It checks the preview, published artifacts,
and the committed child revision reference.

## CI

FreeCAD CI is triggered by non-Markdown changes under `workers/freecad/` or `worker-sdk/`,
or manually. Platform, frontend and workflow-file-only changes do not trigger it. The separate manual
compatibility workflow tests candidate FreeCAD runtimes. Keep platform checks required globally;
path-filtered FreeCAD checks should not be globally required for unrelated pull requests.

### Resource limits and stopped tests

Each native release gate has its own CI step and runs with 4 GiB RAM, 8 GiB combined RAM/swap,
2 CPUs, and one BLAS/OpenMP thread. GitHub runners provision an additional 4 GiB
swap file before the image build whenever existing swap is below 4 GiB. Job cleanup removes
only that job-owned swap file. These settings apply to CI, not the production worker.

The gate wrapper retains Docker's exit status and `OOMKilled` flag before removing the
container. Exit 137 means SIGKILL; it does not by itself establish an out-of-memory failure.
On failure the workflow also reports host memory, disk and recent kernel diagnostics.
The gate's original failure is preserved; no native test is skipped or retried automatically.

### Image build cache

CI enables Docker's containerd image store and uses the native Docker builder, so the test
image remains directly available to subsequent `docker run` steps. It does not export a
second Docker tar archive for loading. BuildKit's GitHub Actions v2 cache persists native
layers with a FreeCAD-version-specific scope shared by regular and compatibility checks.
The first cache population still requires a cold build; subsequent builds can reuse the
large Conda environment. Cache export has a five-minute timeout and is best-effort, so a
cache service failure does not fail an otherwise valid native build.

Native pip test dependencies are installed before copying worker/test sources. Fixture-only
changes therefore reuse that dependency layer as well. The build still validates the converter
and every native release gate. A long pause at `exporting layers` is image storage/export work,
not package installation; the workflow now prepares memory before that stage too.

## HTTP service

### Run it without the script

```sh
docker build -t modelryx-freecad-standalone workers/freecad
docker run --rm --name modelryx-freecad-standalone \
  --env MODELRYX_WORKER_API_KEYS \
  --mount source=modelryx-freecad-jobs,target=/data/jobs \
  --memory 8g --pids-limit 512 \
  -p 127.0.0.1:8090:8090 modelryx-freecad-standalone
```

Set `MODELRYX_WORKER_API_KEYS` in your environment first. Run one worker process per job volume, and use the
same volume when you start the container again. The worker converts one file at a time, accepts up to four active
or queued jobs, and keeps finished jobs and their outputs for 24 hours.

### Connect without a registration

Instead of registering the worker, administrators can set `MODELRYX_FREECAD_WORKER_URL` on the server, or the
default worker under **Administration > Operations**. A saved URL overrides the environment, and an enabled
registration takes precedence over both. Such a worker is asked only for the preview, not for STEP or 3D printing files
or sizes.
`MODELRYX_FREECAD_PREPROCESSOR_URL` is for analysis on the server; without it there is none.

### Send a job

To verify a deployment, query `GET /ready` and the authenticated `GET /api/v1/capabilities`.
Submit the protocol's multipart `request` and `source` file parts, then poll the returned
`Location` and download the advertised outputs. Use `application/octet-stream` for a single
FCStd file and `application/zip` for a dependency package. The declared size and SHA-256 must
describe the exact uploaded bytes. Include a future `expiresAt` in the request.

```sh
curl -i http://127.0.0.1:8090/api/v1/jobs \
  -H "X-Modelryx-Worker-Key: $MODELRYX_WORKER_API_KEYS" \
  -F "request=@request.json;type=application/json" \
  -F "source=@assembly.zip;type=application/zip"
```

### Errors and damaged jobs

A refused job gets HTTP 400 with the reason in `detail` and one of these values in `code`:
`INVALID_REQUEST`, `UNSUPPORTED_MEDIA_TYPE`, `SOURCE_SIZE_MISMATCH`, `SOURCE_CHECKSUM_MISMATCH` or
`REQUEST_EXPIRED`. A job whose file is not a FreeCAD document fails with `INVALID_SOURCE`.

A job folder with an unreadable `job.json` is renamed to `.damaged-...` in the job volume, and the
queue continues. It is removed after the same 24 hours as other jobs, and the job can be sent again.

### Time limits

Set `MODELRYX_FREECAD_STAGE_TIMEOUT_SECONDS` to a positive number to apply a time limit
to each conversion stage, including startup. The clock resets when the converter reports a
new stage. The existing overall job timeout still applies. Leave it unset to retain only the
overall timeout; select a limit appropriate for the expected model sizes.

Native document closure waits up to 30 seconds for pending TechDraw tasks before
freeing drawing or referenced base objects. A timeout fails the operation; the
isolated worker deadline remains responsible for terminating stalled native work.
This applies to extraction and dependency preprocessing.

The PDF export waits until FreeCAD has put the lines of every view on the page. If the PDF is
only a preferred output and is late, the worker stops it before the job expires and publishes the
model with a warning.

## Local preprocessor

The generic Local CAD Agent launches a registered executable with two arguments: source path and
an empty output directory. It reads a JSON dependency report from stdout.

`artifacts/preprocessor` contains the executable host, Python entry point, preprocessor,
and one shared module. It contains no converter or extraction scripts. Copy the complete
distribution. Set `MODELRYX_FREECAD_CMD` to FreeCAD's Python executable when discovery fails.
Local preprocessing needs FreeCAD, but not NumPy, trimesh or Pillow.

The host starts the native Python processes, enforces a timeout, forwards stdout/stderr, and
propagates failure. `preprocessor/local_preprocessor.py` discovers and rebases package copies,
and validates isolated reopening. Metadata extraction and geometry-based duplicate assessment
occur on the external server after upload.
It returns missing references explicitly and never saves the original native documents.

### Dependency packaging

`preprocessor/modelryx_freecad_preprocessor.py` is the local-only FreeCAD preprocessor for
Modelryx's single-root upload contract. It opens one `.FCStd` read-only, classifies it from document content, traverses
native external link properties, packages only reachable documents, maps outside dependencies to
`externalN`, and reports missing links with the referring document and a fix suggestion. Packaging
is performed on temporary copies: resolved native links are rebound to the copied documents and the
root is reopened before the ZIP is returned. Analysis never saves the original source documents.

The local CAD selection service invokes it through FreeCAD's bundled Python runtime. It
[chooses the installed version](README.md#freecad-version) for each file.

The production FreeCAD worker does not perform dependency discovery or package rewriting. It
converts the isolated package received from Modelryx. Only format provenance and assembly-model
inspection are shared through `shared/modelryx_freecad_shared.py`.

Self-contained FreeCAD parts and assemblies remain single-file packages. Workbench-specific link
semantics and native compatibility fixtures remain in the parity backlog.

The shared contract, path mapping rules, security boundary, test matrix, and implementation order
are documented in
[`../../docs/workers/new-cad-worker-guide.md#source-contract`](../../docs/workers/new-cad-worker-guide.md#source-contract).

### Format discovery

Open CAD File reads `/api/v1/workers/external-formats`. The server gets format names, versions,
extensions and document kinds from authenticated worker capabilities. Enabled external
registrations take precedence; a configured external FreeCAD worker URL is also discovered,
so URL-only setups do not need a duplicate registration. No FreeCAD extension is invented by
the local file picker. The configured server must be reachable and advertise a valid worker
contract. The local preprocessor registration must match the returned worker ID (`freecad` for
the standard URL-only FreeCAD service). Rebuild/reinstall and restart the local agent after
updating its source. Local runtime and preprocessor installation are still required.

## What the worker extracts

### Components

An assembly lists its bodies, links and the elements of its link arrays as components, each with its
placement. The document itself, one group that holds everything, sketches, features and joints are
not components. The native snapshot still has the whole model tree.

A link to another file has the same BOM key in the metadata as in the dependency check, so Modelryx
finds its managed BOM line. A body that is modelled inside the file has no line there and is marked
with `bom.included: false`.

### Holes

Holes come from PartDesign Hole features and from circles in the sketch of a pad or pocket. Each
circle is confirmed on the solid, which also gives its depth and whether it goes through. Search and
Ask Modelryx use the result.

These are not counted as holes: a circle that cuts the edge of the part, a ring-shaped groove, and
circles that overlap. A hole that a later feature repeats or makes deeper counts once, with the size
of the first. Copies made by a PartDesign pattern or mirror count too, unless they lie beside the
part or on a hole that is already there. Holes made with the Part workbench, such as a cut with a
cylinder, are not recognised.

### Assemblies, joints and link arrays

Native joint references include `occurrence_resolution`: `resolved` carries an occurrence ID,
`ambiguous` carries the candidate IDs, and `unresolved` preserves the original reference.
Resolution uses package-qualified document identities and explicit nested object paths.
Structural occurrences are distinguished from navigation copies claimed beneath features or joints;
navigation copies are excluded from joint resolution. Repeated definitions are never resolved by
choosing the first matching component. Incomplete mappings keep assembly constraints partial.
Ambiguous candidate lists are limited to 100 IDs; truncated results retain the total candidate count.

Link arrays include native definition evidence for `LinkCopyOnChange` and, for expanded arrays,
each element's linked definition. Array BOM occurrences require a verified uniform definition.
An expanded array with an owned copy can be counted when native ownership, matching configuration
selectors, element targets, transforms, visibility and suppression are complete; the copied
definition receives its own identity. Other configured, heterogeneous, or unreadable definitions
remain unresolved. Collapsed arrays retain
element transforms and visibility, but per-element suppression is unknown: collapsing native link
elements can discard their suppression extensions. Visibility is not treated as suppression.
`LINK_ARRAY_ELEMENT_ACTIVITY_UNKNOWN` identifies the array and counts unknown and uninspected
elements; downstream consumers should check this diagnostic before relying on array quantities
or combined-shape measurements.
Expanded element evidence retains the actual linked object, its document identity, and the native
copy-on-change policy even when a configured array cannot yet produce authoritative BOM rows.
The native copy-on-change source and storage-group references are retained as evidence; the
generated storage group is excluded from occurrence traversal so it is not counted as another part.
FreeCAD's combined array shape can include suppressed elements. For expanded arrays with complete
native suppression and visibility evidence, the worker builds visible geometry from individual
unsuppressed elements. Per-face colors are mapped to that filtered compound only when bounded
native geometry comparisons uniquely match every retained face;
ambiguous, failed or larger mappings are reported as partial. Other array geometry remains partial.
When array element geometry cannot be verified, aggregate mass and center of mass are omitted
instead of being derived from the potentially inaccurate combined shape; available material and
density evidence remains available.

Joint `degrees_of_freedom` describes the nominal joint type, identified by
`degrees_of_freedom_basis: nominal_joint_type`. It is not a solver measurement;
`solver_status` remains unavailable until native solver evidence can be inspected. Built-in
assemblies emit `ASSEMBLY_SOLVER_OBSERVATION_UNAVAILABLE` with the assembly object name. It is a
limit of the worker with severity `info`, so it does not make the result partial.
Metadata extraction does not explicitly call the mutating assembly solver: its return code alone
does not identify observed freedom or establish that every constraint is satisfied. The existing
document recompute can itself invoke FreeCAD's solver and change in-memory placements; extraction
does not save those changes back to the source document.

## New parts from a form

The worker can build a new part with the edit operation `part.create`. The source of the job is a form in
JSON, not a FreeCAD file, so nobody can send it program code. Modelryx checks the form with the same code
as the worker (`part_form.py` of the worker SDK):

```json
{"shape": "l_bracket", "sizes": {"width": 50, "height": 50, "depth": 40, "thickness": 5},
 "material": "S235JR",
 "holes": [{"name": "base", "face": "base", "diameter": 6.6, "positions": [[30, 10], [30, 30]]}]}
```

| Shape | Sizes | Faces |
| --- | --- | --- |
| `plate`, `block` | width, depth, thickness (`block`: height); optional `corner_radius` | top, front, right |
| `l_bracket` | width, height, depth, thickness | base, wall |
| `u_channel` | width, height, depth, thickness | base, left, right |
| `disc` | diameter, thickness | top |

- `holes` have a `diameter` or a `thread` (M2 to M30), an optional `depth` and `counterbore`, and `positions`
  or a `bolt_circle` (diameter, count, start_angle, center). `pockets` have width, height, depth and
  corner_radius, `slots` have width, length, angle and depth. Without a depth they go through.
- Positions are measured from the left and bottom edge of the part, looking at the face, and on a disc from
  its center. On a bracket or channel you look at the inside. Without a `center`, a pocket or slot is in the
  middle of its face.
- The form is checked first: all sizes, features that are not on their face, and features that cut into each
  other. All problems are reported together.
- Every size gets a name, such as `Width` or `BaseHoleDiameter`, and can be changed later. The thickness of a
  bracket or channel is one size for all its walls.
- The result is only handed over if no sketch has a loose size, and the solid has the size, the volume and
  every hole of the form. The volume is not compared if a plate or block has features on several faces.

## Automatic drawings

The worker can add a drawing page to a part: an ISO A3 sheet with the front, top and right view, a
3D view, the overall size, and the size and position of holes, slots and rectangular pockets, with
threads, depths and radii.
It is the edit operation `drawing.create`; see [Controlled CAD editing](../../docs/workers/cad-editing.md#drawing-of-a-part).
Its `new_value` can have `number`, `revision`, `title`, `material`, `created_by`, `owner` and `date`
for the title block.

- Every dimension is measured on the solid and compared with the value on the drawing. One that
  differs or cannot be placed is left out, and the drawing says so.
- Holes and bosses are measured from the left and bottom edge of their view, and on a round part from
  its center. Holes that are evenly spaced around another hole say so in their label, such as
  "6x ⌀5.5 through on ⌀40 circle", and rows with equal steps get one dimension, such as "9x 30 = 270".
  With more than eight positions in one direction, the view gets none.
- A slot has one label, such as "2x slot 8 x 28, 10 deep" (width and overall length). A rectangular
  pocket has the distance between its walls, and its depth inside it.
- Nothing else gets a dimension: no other shapes of pockets, no steps and cutouts at the edge of the
  part, raised shapes, countersinks, chamfers, tolerances or holes at an angle. Closed pockets of
  another shape, raised shapes and unclear depths are named on the sheet as missing. The drawing is marked as a draft, and "Approved by" stays empty.
- The file must have one solid and no drawing page yet. Assemblies and links are refused. The shape
  of the part does not change.
- The number of holes, depths, slots, bolt circles and equal steps are text, so the worker makes the page again after each edit
  in Modelryx and for another configuration. It leaves a page alone that somebody changed in FreeCAD.
  If the drawing cannot be made again, it is removed. The edit report says what happened.
- After a change of the part in FreeCAD itself, the diameters, the overall size and the positions
  follow, but these texts do not. Make the drawing again.

`MODELRYX_FREECAD_DRAWING_PROJECTION` sets the arrangement of the views: `third` angle (US and
Canada, the default) or `first` angle (Europe). The symbol in the title block follows it.

## Drawings in the files of parts and assemblies

All drawing pages of a file go into one PDF. Only a file without a model of its own is a drawing: one whose pages show
links to other files. Pages in the files of linked parts belong to those parts.

## STEP files and configurations

- STEP files are AP214. A document with meshes only gets none. If the export fails or takes too long, the model is
  still published, with a warning.
- Configurations come from enumeration properties that a configuration table uses, and from enumerations called
  `Configuration`, `Variant`, `Config` or `ModelState`. With several tables, a choice names one option of each, such as
  `Large / Steel`. More than 200 combinations are not offered.
- If a configuration does not rebuild, or does not exist, the job fails and gives the reason.

## Files for 3D printing and sizes

- STL and 3MF come from one run of `converter/export_mesh.py`. It meshes the solids of the STEP export, so both show the
  same shape. More than 5 million triangles, or a mesh that is not closed, is a warning and no file.
- `converter/export_sizes.py` applies every configuration to a copy of the file and writes a ZIP file with
  `sizes.json`, a STEP file and a FreeCAD file for each. The server checks it in `services/size_family.py`, which also
  documents the format. Another CAD worker can return the same.
- The FreeCAD files are left out if this FreeCAD cannot save the part without losing something (`notSaved`). Then no
  Items can be made.
- Both are made last and only as long as the job has time. If they fail, the model is published with a warning.

## FreeCAD versions

- Build only with 1.1.3 or 26.3. Conda also has preview builds such as `2026.09.16`, which it takes for newer.
- The worker converts files of older releases without changing them, but saves an edited part in its own format.
- 26.3 supports the suppression of single elements in a link array, so more arrays get exact quantities and a mass. An
  array from 1.1.3 with suppressed elements and colors on single faces is shown in one color until somebody saves the
  file in 26.3.
- The preprocessor searches only `Program Files` and `%LOCALAPPDATA%\Programs`, for folders with the version in their
  name, such as `FreeCAD 26.3`. For a file with links, the newest release among all its files counts.

## Edited files

An edited file keeps the colors, visibility and other display settings of the original. A new
feature hides its sketch and the previous solid, as in FreeCAD. The thumbnail is left out, because
it shows the part before the edit; FreeCAD makes a new one when somebody saves the file.
