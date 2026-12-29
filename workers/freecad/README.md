# Modelryx FreeCAD worker

An independently deployed HTTP service for FreeCAD extraction, engineering metadata,
3D previews, and TechDraw PDFs. A separate local preprocessor resolves dependencies
and packages documents on each user's computer.

## Start here

- [Deploy the HTTP service](#standalone-http-service), then register its reachable URL in Modelryx.
- [Install the local preprocessor](#local-preprocessor-registration) for **Open CAD File**.
- [Build and test the worker](#independent-build-and-ci).
- Review [assembly evidence](#assembly-evidence) and [dependency packaging](#root-document-dependency-packaging) when qualifying models.

## Reference external worker

This is the in-repository reference for designing other CAD workers. Native extraction and
conversion stay under `workers/freecad`; the server owns Items, revisions, authorization,
publication and managed BOM relationships. Worker and local preprocessor are separate deployments.

Register this external HTTP service in **Administrator > External CAD Workers**, with CAD system
`freecad` and the same internal worker key. Multiple matching registrations are an error.
Extraction, metadata, geometry and previews run on this server. The main platform contains no
embedded FreeCAD service. It applies confirmed edit plans by default; set
`MODELRYX_FREECAD_EDITING_ENABLED=false` to stop that (see [Controlled CAD editing](../../docs/workers/cad-editing.md)). STEP retains its separate service.

The worker accepts TechDraw-bearing FreeCAD files as drawings and extracts metadata, model
previews and a PDF containing the TechDraw pages. The PDF is generated with FreeCAD's native
renderer; its fidelity depends on the document and the installed FreeCAD runtime. Re-register
the worker after updating its advertised capabilities, then regenerate existing previews.

FreeCAD annotation labels, Draft text, labels and dimensions without a CAD shape are
not currently rendered in the 3D preview. General viewer and FreeCAD worker support
is tracked in the [project todo list](../../docs/development/todo-list.md#cad-text-and-annotations-in-3d-previews).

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
| `modelryx-preview` | `application/zip` | Existing PFG profile for the built-in remote client |

Generic Modelryx jobs require the first three roles and prefer GLB. Outputs include hashes,
sizes and generator/source provenance. Only requested roles are returned. GLB and model preview
are bounded, validated exports from the same PFG conversion, preserving occurrence identity.
The URL-based external PFG publication path is also supported.

### Local preprocessor registration

This client installation is required for the browser's **Open CAD File** action
with `.FCStd` files. Install it on each machine running the browser and holding the
CAD files. Starting the server does not install the local executable or Local CAD Agent.
See the [complete client setup](../../DEVELOPMENT.md#enable-open-cad-file-for-freecad).

The generic Local CAD Agent launches a registered executable with two arguments: source path and
an empty output directory. It reads a JSON dependency report from stdout. Build and register the
FreeCAD implementation on each Windows client after installing FreeCAD and the agent. Building needs the .NET 10
SDK; the result includes its .NET runtime, so other clients need no .NET:

```powershell
.\workers\freecad\scripts\build-preprocessor.ps1
.\workers\freecad\scripts\register-preprocessor.ps1 -WorkerId freecad
```

Use the exact worker ID assigned in administration. `-InstallDirectory` selects another agent
installation; `-PreprocessorDirectory` and `-Version` support a published distribution.
An enabled registration or reachable configured external worker URL lets the dialog discover
FreeCAD support. Restart the Local CAD Agent after registering the executable.
`artifacts/preprocessor` contains the executable host, Python entry point, preprocessor,
and one shared module. It contains no converter or extraction scripts. Copy the complete
distribution. Set `MODELRYX_FREECAD_CMD` to FreeCAD's Python executable when discovery fails.
Local preprocessing needs FreeCAD, but not NumPy, trimesh or Pillow.

The host starts the native Python processes, enforces a timeout, forwards stdout/stderr, and
propagates failure. `preprocessor/local_preprocessor.py` discovers and rebases package copies,
and validates isolated reopening. Metadata extraction and geometry-based duplicate assessment
occur on the external server after upload.
It returns missing references explicitly and never saves the original native documents.
The worker and client preprocessor are independent installations; clients need no worker key.

### Use this as a design example

- `standalone/api.py`: authenticated capabilities, bounded multipart uploads and job/output routes.
- `standalone/conversion.py`: SDK-free request validation and safe source reconstruction.
- `standalone/jobs.py`: durable queue, replay/conflict checks, cancellation, expiry and manifests.
- `modelryx_freecad_adapter.py`: disposable native conversion process boundary.
- `preprocessor-host/` and `preprocessor/local_preprocessor.py`: generic local agent integration.
- `tests/test_standalone_api.py`: generic and legacy profile contract tests without FreeCAD.

Implement the [worker SDK protocol](../../worker-sdk/README.md) when adapting another CAD
system; keep platform publication and database orchestration outside native adapters. Run the
SDK conformance probe against a licensed/native fixture as described there. Re-register after
changing capabilities. The [new worker guide](../../docs/workers/new-cad-worker-guide.md)
describes ownership, native evidence and generic publication boundaries.

## Standalone HTTP service

The standalone image implements the read-only part, assembly and drawing profiles in the
[worker protocol](../../worker-sdk/README.md). It uses its own job volume and does not require the
Modelryx server image, database, object storage, or STEP service.

FreeCAD builds and runs from its own directory. Configure its own environment file first:

```powershell
Copy-Item workers/freecad/.env.example workers/freecad/.env
# Set the worker key in workers/freecad/.env to match the Modelryx server.
.\workers\freecad\scripts\start-freecad-server.ps1
```

The script reads `workers/freecad/.env` through Docker Compose, builds the standalone image, starts it
in the background, and waits for readiness. Set `MODELRYX_WORKER_API_KEYS` to this worker's key,
the value the Modelryx server has for this worker's URL in `MODELRYX_CAD_WORKER_KEYS`; the legacy
shared `MODELRYX_INTERNAL_WORKER_KEY` is still accepted while set (see
[worker security](../../docs/security/worker-security.md)). Use `-EnvFile` for another environment file, `-Port 8091` for another host port,
or `-SkipBuild` to reuse an existing image. The default listener is `127.0.0.1:8090`.

If Modelryx runs in Docker Desktop on the same machine:

```powershell
.\workers\freecad\scripts\start-freecad-server.ps1 -ListenAddress 0.0.0.0
```

Register `http://host.docker.internal:8090` in **Administrator → External CAD Workers**.
For a remote server, use the worker host's reachable address and the private-network/TLS
deployment guidance below. Starting the service does not register it automatically.

This uses `compose.standalone.yaml` and its own persistent job volume. It starts only the
external worker, independently of the main platform. To view logs
or stop it without removing retained jobs:

```powershell
docker compose -f workers/freecad/compose.standalone.yaml --env-file workers/freecad/.env logs -f freecad
docker compose -f workers/freecad/compose.standalone.yaml --env-file workers/freecad/.env stop freecad
```

Build using only `workers/freecad` as the Docker context. You can copy this directory to an
independent worker checkout; the platform server and live SDK sources are not required. Set `MODELRYX_INTERNAL_WORKER_KEY` in your
environment before starting the container.

```sh
docker build -t modelryx-freecad-standalone workers/freecad
docker run --rm --name modelryx-freecad-standalone \
  --env MODELRYX_INTERNAL_WORKER_KEY \
  --mount source=modelryx-freecad-jobs,target=/data/jobs \
  --memory 8g --pids-limit 512 \
  -p 127.0.0.1:8090:8090 modelryx-freecad-standalone
```

On a dedicated host, put the loopback listener behind a TLS reverse proxy reachable by the
Modelryx server and restrict access to trusted clients. Set a request timeout and disk quota
appropriate for CAD uploads and retained outputs. Run one worker process per job volume. The
worker runs one conversion at a time, admits up to four active or queued jobs, and retains terminal
job records and successful outputs for 24 hours. Use the same volume when restarting the container.

To verify a deployment, query `GET /ready` and the authenticated `GET /api/v1/capabilities`.
Submit the protocol's multipart `request` and `source` file parts, then poll the returned
`Location` and download the advertised outputs. Use `application/octet-stream` for a single
FCStd file and `application/zip` for a dependency package. The declared size and SHA-256 must
describe the exact uploaded bytes. Include a future `expiresAt` in the request.

```sh
curl -i http://127.0.0.1:8090/api/v1/jobs \
  -H "X-Modelryx-Worker-Key: $MODELRYX_INTERNAL_WORKER_KEY" \
  -F "request=@request.json;type=application/json" \
  -F "source=@assembly.zip;type=application/zip"
```

Administrators may also set `MODELRYX_FREECAD_WORKER_URL` and
`MODELRYX_FREECAD_PREPROCESSOR_URL` to the external service, or configure URLs in Operations.
Saved URLs override environment defaults. An empty worker URL provides no conversion service;
an empty preprocessor URL disables server-side analysis. The local file dialog discovers formats from the registered or configured server capabilities. The general orchestrator reads settings each polling cycle.

The worker's adapter version must match the server's `MODELRYX_CONVERTER_VERSION` so cached
conversions and published artifact provenance use the configured converter version.

The opt-in server test `server/tests/test_freecad_remote_live.py` exercises managed publication
using a real standalone worker. Generate its linked-assembly inputs with
`workers/freecad/tests/generate_remote_fixture.py` in the FreeCAD runtime. Run the test against
the isolated Modelryx test database with `MODELRYX_TEST_FREECAD_WORKER_URL` pointing to the
worker, `MODELRYX_TEST_FREECAD_FIXTURES` pointing to the generated files, and
`MODELRYX_INTERNAL_WORKER_KEY` matching the worker. It checks the preview, published artifacts,
and the committed child revision reference.

## Independent build and CI

`Dockerfile` builds the external HTTP runtime by default. Its `native-tests` target adds only
worker-owned tests and contract snapshots. It installs no platform server package and receives
no files outside this directory. Build native validation with:

```powershell
docker build --target native-tests -t modelryx-freecad-tests workers/freecad
docker run --rm modelryx-freecad-tests python converter/golden_integration_test.py
docker run --rm modelryx-freecad-tests python preprocessor/dependency_integration_test.py
docker run --rm modelryx-freecad-tests python converter/production_fixture_test.py
```

FreeCAD CI is triggered by non-Markdown changes under `workers/freecad/` or `worker-sdk/`,
or manually. Platform, frontend and workflow-file-only changes do not trigger it. The separate manual
compatibility workflow tests candidate FreeCAD runtimes. Keep platform checks required globally;
path-filtered FreeCAD checks should not be globally required for unrelated pull requests.

The worker owns versioned SDK and PartMetadata snapshots with hashes and license provenance.
Adopt upstream updates explicitly using [the snapshot refresh workflow](contracts/README.md).
Native metadata and execution fixtures remain here; platform CAD plan selection and publication
validation belong to platform tests. Unit tests from this directory need only the worker files:

```powershell
python -m pip install ./vendor/worker-sdk -r standalone/requirements.txt -r requirements-test.txt
python -m pytest -q tests
```

Key directories:

- `converter/` — server-side conversion, metadata normalization, and reserved future editing code
- `preprocessor/` — local-only root selection, dependency discovery, rebinding, and packaging
- `shared/` — low-level FCStd provenance and assembly-model inspection used by both processes
- `tools/` — optional check-in and shared STEP-service command-line utilities

Set `MODELRYX_FREECAD_STAGE_TIMEOUT_SECONDS` to a positive number to apply a time limit
to each conversion stage, including startup. The clock resets when the converter reports a
new stage. The existing overall job timeout still applies. Leave it unset to retain only the
overall timeout; select a limit appropriate for the expected model sizes.

## Native runtime behavior

Native document closure waits up to 30 seconds for pending TechDraw tasks before
freeing drawing or referenced base objects. A timeout fails the operation; the
isolated worker deadline remains responsible for terminating stalled native work.
This applies to extraction and dependency preprocessing.

The PDF export waits until FreeCAD has put the lines of every view on the page. If the PDF is
only a preferred output and is late, the worker stops it before the job expires and publishes the
model with a warning.

## STEP files

The worker makes one STEP file (AP214) of every part and assembly, with the names, the assembly
structure and the positions. Modelryx stores it with the revision and lists it under **Artifacts**.

- The file has what the preview shows. Hidden and suppressed components are left out, so check the
  preview before you send the file to somebody.
- It has no sketches, features, parameters or colors. Meshes have no exact shape and are left out;
  a document with meshes only gets no STEP file.
- If the export fails or takes too long, the model is still published, with a warning.
- Modelryx asks for the file only if the worker is registered under **External CAD Workers**, not if
  only its URL is configured.

Set `MODELRYX_FREECAD_STEP_ENABLED=false` to switch it off. **Re-register the worker** after updating
from a version without STEP files, drawings inside parts or configurations, and after changing this setting. Until then Modelryx sends it no
jobs, because its capabilities differ from the registration. Generate a preview again to get the STEP
file of an existing revision.

## Configurations

A part or assembly with a FreeCAD configuration table can be shown in any of its configurations.
On the revision, open **Generate metadata & preview** and choose one under **Model state**, which is
the name that Modelryx uses for it. The 3D preview, metadata, STEP file and drawing PDF then all
show that configuration. The stored CAD file is not changed.

- The worker finds enumeration properties that a configuration table uses, whatever their name, and
  enumerations called `Configuration`, `Variant`, `Config` or `ModelState`. They must be in the file
  itself; tables in linked files are not offered.
- With several tables in a file, a choice names one option of each, such as `Large / Steel`. More
  than 200 combinations are not offered.
- A revision shows one configuration at a time. Generate again to change it.
- If a configuration does not rebuild, or does not exist, the job fails and gives the reason.
- Edits always apply to the configuration that is saved in the file.

The list appears after the metadata of a revision was generated with this version of the worker.

## Holes in the metadata

Holes come from PartDesign Hole features and from circles in the sketch of a pad or pocket. Each
circle is confirmed on the solid, which also gives its depth and whether it goes through. Search and
Ask Modelryx use the result.

These are not counted as holes: a circle that cuts the edge of the part, a ring-shaped groove, and
circles that overlap. A hole that a later feature repeats or makes deeper counts once, with the size
of the first. Copies made by a PartDesign pattern or mirror count too, unless they lie beside the
part or on a hole that is already there. Holes made with the Part workbench, such as a cut with a
cylinder, are not recognised.

## Components in the metadata

An assembly lists its bodies, links and the elements of its link arrays as components, each with its
placement. The document itself, one group that holds everything, sketches, features and joints are
not components. The native snapshot still has the whole model tree.

A link to another file has the same BOM key in the metadata as in the dependency check, so Modelryx
finds its managed BOM line. A body that is modelled inside the file has no line there and is marked
with `bom.included: false`.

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

**Update the Modelryx server first, then rebuild this worker and register it again.** A server from
before this operation refuses the registration.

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

## Drawings inside a part or assembly

Drawing pages in the file of a part or assembly are shown next to its 3D preview, as one PDF with
all pages. **Open CAD File** treats such a file as the part or assembly that it is. Only a file
without a model of its own is a drawing: one whose pages show links to other files.

Rebuild and register the local preprocessor to get this. It applies to files that are checked in
afterwards; existing items are not changed. An assembly that was checked in as a drawing is stored
as a single part without components, so check it in as a new item. Pages in the files of linked parts belong to those parts, and drawings in separate
files that show a part are attached as before.

## FreeCAD version

The worker runs with FreeCAD 1.1.3 (default) or 26.3. Set `MODELRYX_FREECAD_VERSION=26.3` in
`workers/freecad/.env` and run `start-freecad-server.ps1` again to build the image with it. Use these
two values only: conda also has preview builds such as `2026.09.16`, which it takes for newer.

Install 26.3 on every computer that opens these files at the same time. The worker saves an edited
part in the format of its own FreeCAD, and an older FreeCAD can lose newer features when it saves such
a file. For the same reason, do not go back to 1.1.3 after parts were saved with 26.3: that worker
refuses to edit them.

26.3 supports the suppression of single elements in a link array, so more arrays get exact quantities
and a mass. If an array from 1.1.3 has suppressed elements and colors on single faces, the preview
shows it in one color until somebody saves the file in 26.3.

Several versions can be installed side by side. The local preprocessor uses the release that saved
the file, or the next newer one if that is not installed. For a file with links, the newest release
among all its files counts. It refuses a file that is newer than every installed FreeCAD, because an
older one could lose features. `MODELRYX_FREECAD_CMD` switches this selection off and is used for
every file. Only `Program Files` and `%LOCALAPPDATA%\Programs` are searched, for folders with the
version in their name, such as `FreeCAD 26.3`.

The worker has one version for all files. It converts files of older releases without changing them,
but saves an edited part in its own format.

## Edits that are refused

An edit saves the file with the FreeCAD of this worker, so anything that it cannot load would be
lost. The worker therefore refuses an edit, with the reason, when:

- the file was saved with a newer FreeCAD release (major and minor version) than the worker has;
- FreeCAD could not load an object of the file;
- an object belongs to an add-on that is not installed in the worker. The message names the add-on;
- a body that had a solid has none after the change.

These files can still be converted for the preview and metadata.

An edited file keeps the colors, visibility and other display settings of the original. A new
feature hides its sketch and the previous solid, as in FreeCAD. The thumbnail is left out, because
it shows the part before the edit; FreeCAD makes a new one when somebody saves the file.

## Errors and damaged jobs

A refused job gets HTTP 400 with the reason in `detail` and one of these values in `code`:
`INVALID_REQUEST`, `UNSUPPORTED_MEDIA_TYPE`, `SOURCE_SIZE_MISMATCH`, `SOURCE_CHECKSUM_MISMATCH` or
`REQUEST_EXPIRED`. A job whose file is not a FreeCAD document fails with `INVALID_SOURCE`.

A job folder with an unreadable `job.json` is renamed to `.damaged-...` in the job volume, and the
queue continues. It is removed after the same 24 hours as other jobs, and the job can be sent again.

## Assembly evidence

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

## Root-document dependency packaging

`preprocessor/modelryx_freecad_preprocessor.py` is the local-only FreeCAD preprocessor for
Modelryx's single-root upload contract. It opens one `.FCStd` read-only, classifies it from document content, traverses
native external link properties, packages only reachable documents, maps outside dependencies to
`externalN`, and reports missing links with the referring document and a fix suggestion. Packaging
is performed on temporary copies: resolved native links are rebound to the copied documents and the
root is reopened before the ZIP is returned. Analysis never saves the original source documents.

The local CAD selection service invokes it through FreeCAD's bundled Python runtime. It
[chooses the installed version](#freecad-version) for each file. Only if FreeCAD is in another folder,
name its Python in the environment of the Windows agent. This version is then used for every file:

```powershell
$env:MODELRYX_FREECAD_CMD = "D:\Apps\FreeCAD 26.3\bin\python.exe"
```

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


### Native CI resource limits and termination diagnostics

Each native release gate has its own CI step and runs with 4 GiB RAM, 8 GiB combined RAM/swap,
2 CPUs, and one BLAS/OpenMP thread. GitHub runners provision an additional 4 GiB
swap file before the image build whenever existing swap is below 4 GiB. Job cleanup removes
only that job-owned swap file. These settings apply to CI, not the production worker.

The gate wrapper retains Docker's exit status and `OOMKilled` flag before removing the
container. Exit 137 means SIGKILL; it does not by itself establish an out-of-memory failure.
On failure the workflow also reports host memory, disk and recent kernel diagnostics.
The gate's original failure is preserved; no native test is skipped or retried automatically.


### Native image build caching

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
