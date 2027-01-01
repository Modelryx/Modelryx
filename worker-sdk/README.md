# Modelryx standalone CAD worker protocol

This is the draft v1 baseline for read-only native CAD conversion. The existing Modelryx remote
CAD API informed the endpoint and envelope shapes. Existing worker deployments may have
vendor-specific extensions. The protocol can be implemented in any language. The optional
`modelryx-worker-sdk` Python package provides output manifest construction and validation.
The language-neutral [OpenAPI definition](contract/openapi.yaml) describes the HTTP envelopes.
The behavior and security requirements in this document also apply to implementations.

Version 1.0 permits additive optional fields and capabilities. Existing required fields, endpoint
semantics, output role meanings, units, and identity rules stay stable within 1.0. An incompatible
change requires a new contract version and explicit server support. Workers advertise the version
they implement, and the server accepts only versions it supports.

## Reading this contract

- Start with [deployment and ownership](#deployment-and-ownership) and [registration](#external-registration-and-routing).
- Implement [endpoints](#endpoints), [submission](#submission), and [result validation](#job-records-and-results).
- Keep [local preprocessing](#local-preprocessor-contract) separate from remote conversion.
- Use [SDK development](#sdk-development) for Python installation and the HTTP conformance probe.

The STEP geometry service has a separate contract; this document defines native CAD jobs.

## Deployment and ownership

Modelryx connects to a worker at an operator-configured URL and sends a snapshot of the native
source. Run the worker on a private network and use TLS for cross-host traffic. Use
`X-Modelryx-Worker-Key` on capabilities, job, and output requests. The worker owns its native
runtime, temporary files, and job retention. It needs neither Modelryx database credentials nor
object storage access. Modelryx validates results and owns engineering records and publication.

## External registration and routing

Starting a worker makes its HTTP service available; it does not register it or change Modelryx
routing. Under **Administration > Operations**, register the service URL and enable its
worker ID. Modelryx uses the shared internal worker key to fetch and cache capabilities. Register
again after changing advertised formats, roles, document kinds or dependency analysis support.
The worker ID belongs to the registration; `cadSystem` identifies the native CAD system.

For generic registration, advertise at least `native-snapshot`, `part-metadata` and `model-preview`.
Modelryx requires these roles on conversion jobs and prefers `glb` when advertised. Other optional
roles must be supported by the server's publication profile before it can consume them. Advertising
an arbitrary role alone does not add a new server publication behavior.

Workers can declare an optional `processingProfile` to own document-specific output preferences
and source requirements. This policy is independent of both the registration ID and `cadSystem`:

```json
{
  "processingProfile": {
    "preferredOutputs": {
      "part": ["glb"],
      "assembly": ["glb", "component-geometry"],
      "drawing": ["drawing-pdf"]
    },
    "outputContracts": {"component-geometry": "component-geometry-step-v1"},
    "includeRelatedDrawings": true
  }
}
```

`preferredOutputs` covers exactly the declared document kinds. Each list is bounded, unique and
contains advertised optional roles; it cannot duplicate the three required metadata roles.
Modelryx intersects these preferences with supported publication formats. Legacy workers without
a profile keep their existing GLB/PDF preferences; advertising bundle roles alone does not enable them.

Supported bundle contracts include `component-geometry-step-v1`, `component-geometry-stl-v1`,
`related-drawing-v1`, `presentation-images-v1`, `saved-views-v1` and
`manufacturing-outputs-v1` on their corresponding roles. Component STEP bundles declare millimetre
geometry, explicit occurrence/definition identities and finite row-major world affine transforms.
Related drawings contain PDFs with sheet counts; manufacturing bundles contain DXF/JSON files.
Modelryx checks bounded ZIP entries, manifests, file signatures, identities and applicable units before
publication. A worker declaration does not bypass validation or authorize arbitrary output formats.
`includeRelatedDrawings` includes supported authoritative drawing files from the revision snapshot
and requires drawing support. Native interpretation and generation remain the worker's responsibility.
Re-register after adding or changing a profile so cached capabilities match the live worker.

For example, FreeCAD advertises:

```json
{
  "contractVersion": "1.0",
  "cadSystem": "freecad",
  "workerName": "FreeCAD",
  "workerVersion": "1.0.0",
  "documentKinds": ["part", "assembly"],
  "sourceExtensions": [".fcstd"],
  "outputRoles": ["native-snapshot", "part-metadata", "model-preview", "glb", "modelryx-preview"],
  "dependencyAnalysis": true
}
```

The version above is illustrative; report the actual worker release. A registered worker is
matched by enabled state, source extension and CAD system. Unknown CAD systems may be matched by
extension. More than one match is an error; neither registration order nor readiness selects a
winner. Format discovery sent to the browser and Local CAD Agent contains worker identity
and capabilities, not endpoint URLs or credentials. Administrators manage URLs separately.

### Native CAD routing

| Configuration | Processing route |
| --- | --- |
| One enabled matching registration | Generic external CAD job |
| No matching registration, default external CAD URL configured with matching capabilities | Generic job using live worker capabilities |
| Neither | Native CAD processing unavailable |

Multiple matching registrations are errors. External failures follow normal failure/retry
handling. Native CAD runs in external workers. Registration changes affect subsequent
routing; a queued generic job needs its matching enabled registration or reachable configured server at dispatch time.
Controlled CAD editing sessions are disabled in this release. STEP/STP retains its separate service.

Routing, readiness, output selection and dependency reconciliation use advertised capabilities,
document kinds and output contracts. Worker registration IDs and CAD vendor names do not select
special server behavior. Cancellation is available for all supported processing job types until
publication begins. Previously queued `FCSTD_TO_MODELRYX` jobs use the same native CAD dispatcher.

Optional default endpoints use `MODELRYX_CAD_WORKER_URL` and `MODELRYX_CAD_PREPROCESSOR_URL`.
The corresponding admin settings are `worker_url` and `analyzer_url`. Legacy FreeCAD environment
variables, stored settings and admin field names remain fallback aliases; explicitly empty generic
settings disable their legacy fallback. Existing registrations need no ID changes.
Deploy the backend, processing orchestrator and frontend together. Every native format,
including FCStd, needs a matching registration or configured endpoint with valid capabilities.
Native conversion and its caching belong to that worker; the platform no longer uses a
separate legacy FreeCAD conversion/cache path. Processing responses expose `can_cancel`
so clients do not need to infer cancellation support from CAD or job names.

The in-repository [FreeCAD worker](../workers/freecad/DEVELOPMENT.md#design) is the
reference implementation. External workers follow the same registration, multipart submission,
manifest and separate local-preprocessor boundaries; vendor runtimes, supported formats and
optional output roles remain specific to each worker.

## Endpoints

| Method and path | Behavior |
| --- | --- |
| `GET /health` | Liveness. |
| `GET /ready` | Success when the worker can accept work, including native runtime and storage checks. |
| `GET /api/v1/capabilities` | Returns `contractVersion`, `cadSystem`, `documentKinds`, `sourceExtensions` and `outputRoles`; it should also return `workerName` and `workerVersion` for display, and `cadVersion` (the installed CAD product and version, such as `Autodesk Inventor 2027`, or `null` until it is known). Each of the last three required fields is a string array. Extensions include the leading dot. Modelryx shows `cadVersion` in CAD server availability and leaves it out of the registration, so a CAD update does not require re-registering the worker. A worker that calls the STEP worker for its GLB can report `geometryConversion` (`status` `AVAILABLE` or `UNAVAILABLE`, `detail`, `checkedAt`) in the same way; administrators see when 3D previews are unavailable. |
| `POST /api/v1/jobs` | Accepts multipart `request` (JSON) and `source` (bytes). Returns 202 with a job record and a job-scoped Location header. |
| `GET /api/v1/jobs/{jobId}` | Returns the job record, or 404 for an unknown or reclaimed job. |
| `POST /api/v1/jobs/{jobId}/cancel` | Requests cancellation and returns 202. Repeated cancellation is safe. A terminal job stays terminal. |
| `GET /api/v1/jobs/{jobId}/outputs/{role}` | Returns the declared media type and bytes after a publishable result is available. |

Invalid credentials return 401. Invalid submissions return 400. A conflicting reuse of a job ID
returns 409. Return 429 with Retry-After when at capacity.

If the runtime becomes unavailable after the readiness check, a worker that
has definitely **not** accepted the job may return 503 and `Retry-After` with
`{"code":"WORKER_NOT_ACCEPTED","accepted":false,"jobId":"<request jobId>","recovering":true}`.
The server can then defer the upload within the existing readiness wait limit.
Use the normal replay response for jobs already accepted. An optional `detail` tells people why.

Python workers build this body with the SDK (0.2.1 or later), for example in FastAPI:

```python
from modelryx_worker_sdk import not_accepted

# Look up a replay first, and refuse before the job is saved or queued.
return JSONResponse(
    not_accepted(job_id, detail="The CAD system is restarting.", recovering=True),
    status_code=503,
    headers={"Retry-After": "15"},
)
```

Workers in other languages return the `WorkerNotAccepted` schema of the
[OpenAPI contract](contract/openapi.yaml).

## Submission

```json
{
  "contractVersion": "1.0",
  "jobId": "95fc8a83-24cc-409a-b121-b4b951bfbf2c",
  "attempt": 1,
  "cadSystem": "freecad",
  "documentKind": "assembly",
  "source": {
    "snapshotId": "ed42e268-91bb-48bd-8eb6-74182443c31e",
    "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "size": 24576,
    "rootPath": "Pump.FCStd"
  },
  "configuration": null,
  "requiredOutputs": ["native-snapshot", "part-metadata", "model-preview"],
  "preferredOutputs": ["glb"],
  "expiresAt": "2030-01-01T00:00:00Z"
}
```

The job ID is a lowercase canonical UUID. `attempt` is a positive integer. `configuration` is
null unless the worker profile defines a configuration object. Use an RFC 3339 timestamp with a
timezone for `expiresAt`. Reject expired requests, unsupported document kinds or required output
roles, and source size or SHA-256 mismatches. Unsupported preferred outputs may be omitted.
Exact replays return the existing job, including after a worker restart during its retention
period. A new execution attempt uses a new ID.

The source is either a native document or a ZIP of the root and its dependencies. Use the source
multipart media type to distinguish a dependency ZIP (`application/zip`) from a native upload
(`application/octet-stream`), since the native format itself can be ZIP-based. `rootPath` is a
case-preserving, relative POSIX path. Verify it against the package, enforce input and extracted
size/count limits, and reject traversal, links, and ambiguous paths before invoking CAD. Preserve
relative references and report missing dependencies. See the
[root-document source requirements](../docs/workers/new-cad-worker-guide.md#source-contract).

For managed BOM review, a worker may declare `native.transform_convention` as
`parent-row-major-mm` in PartMetadata. With that declaration, each matching
`native.occurrences` entry may provide an `id` and a 16-number row-major homogeneous
`transform`, relative to its immediate parent, with translation in millimetres and
last row `[0, 0, 0, 1]`. Its `id` must match the normalized assembly component's
`occurrence_id`. Modelryx preserves valid declared transforms when an operator resolves
an occurrence. Without a valid declaration and matrix, placement remains unavailable.

## Job records and results

Job records include `id`, `state`, `stage`, and integer `progress` (0 to 100). A job can move
through `Queued`, `Reconstructing`, `Extracting`, and `Validating` before reaching
`ReadyToPublish`, `Partial`, `Failed`, `Cancelled`, or `Expired`. `Failed` includes
`error` with `code`, `message`, `retryable`, and `stage`. Cancel or expire native work and clean
its workspace without exposing unfinished outputs.

`ReadyToPublish` and `Partial` include a `result` with the following fields.

- `contractVersion`, `jobId`, `attempt`, `cadSystem`, and `configuration` echo the request.
  `sourceSha256` matches the source bytes. `adapterVersion` identifies the adapter build and
  `cadVersion` identifies the native CAD runtime when available.
- `status` is `complete` for `ReadyToPublish`, and `partial` for `Partial`. Partial results
  include one or more strings in `warnings` and still contain every required output.
- `outputs` lists one entry per produced role requested by the server. Each entry has `role`,
  `mediaType`, `size` (positive byte count), `sha256` (64 hex characters), `downloadUrl`
  (exactly `/api/v1/jobs/{jobId}/outputs/{role}`), and `provenance` with `source_role` and
  `generator`. Role names use lowercase ASCII letters, digits, and hyphens and start with a
  letter. A successful result references finalized outputs.
- `diagnostics` can carry structured extraction evidence. Keep credentials and local paths out
  of client-visible diagnostics.

Validate identity, roles, media types, and declared sizes before downloading. Download only from
the configured worker origin without redirects. Enforce byte limits during download and check
actual sizes, hashes, schemas, and package contents before publishing to Modelryx.

## Generic output roles

| Role | Media type | Contract |
| --- | --- | --- |
| `native-snapshot` | `application/json` | Native extraction evidence; preserve facts without inventing missing values |
| `part-metadata` | `application/json` | [PartMetadata v1](../docs/architecture/partmetadata-v1.md), validated against the server schema |
| `model-preview` | `application/json` | Viewer navigation with stable occurrence identity |
| `glb` | `model/gltf-binary` | Derived GLB v2 browser geometry |
| `pmi` | `model/gltf-binary` | Optional. Pictures of the dimensions, tolerances and notes that a CAD system placed on the model, as [`pmi.glb`](../docs/architecture/model-pmi.md) of the STEP worker writes them. Their values go into the list `pmi` of `part-metadata` |
| `modelryx-preview` | `application/zip` | FreeCAD PFG compatibility profile, not a substitute for `model-preview` in generic registration |

A model preview has `schemaVersion: 1`, a `rootOccurrenceId` and an `items` array. Every item has
a unique nonempty `occurrenceId`; the root must exist in the array. An optional `parentOccurrenceId`
must reference another item. Optional `renderOccurrenceIds` is a nonempty list of nonempty IDs.
Keep preview and GLB occurrence identities consistent; do not bind ambiguous geometry by name.
For example:

```json
{
  "schemaVersion": 1,
  "rootOccurrenceId": "root",
  "items": [
    {"occurrenceId": "root", "parentOccurrenceId": null, "name": "Example", "nodeType": "part"}
  ]
}
```

The server validates downloaded metadata and preview structure before publication. A `Partial`
result still includes every required output; warnings cannot replace a missing required role.
Workers may omit unsupported preferred outputs, and must not return unrequested roles.

Modelryx asks for `pmi` together with `glb` when `outputRoles` contains it. Do not list it in
`processingProfile.preferredOutputs`, because a Modelryx that does not know the role would refuse the worker. Add
the list `pmi` to the metadata only when the role was requested, for the same reason. A model without annotations is
complete without this output and needs no warning.

### Optional-output publication

The generic result allowlist accepts the base JSON, GLB, STEP and drawing-PDF roles. Versioned
bundles require a matching `processingProfile.outputContracts` declaration: component geometry,
related drawings and manufacturing outputs use the supported contracts listed above. Preferred
outputs are selected from the worker's declared policy. Export support and server publication
support remain separate qualification requirements.

`component-geometry-stl-v1` stores binary STL meshes, with `geometryUnits` and the translation
cells of each `transform` in millimeters. Component records use `nodeType: "body"` and may share
a mesh filename across distinct occurrences. Both presentation contracts list exported PNG files
under `views` in `manifest.json`. Each `saved-views-v1` record adds a nonempty `viewName` and a
`viewType` of `saved` or `exploded`. PNG dimensions are limited to 8192 pixels per axis.
`xref-dependencies` is a JSON role with `schemaVersion: 1`,
`dependencyCount`, and a `dependencies` array.

A `related-drawing-v1` manifest contains `drawings` and optional per-source `failures`. A completed
search with no drawings may return only `manifest.json`, with `drawings: []`,
`discoveryComplete: true` and a bounded `failures` array. A completed `saved-views-v1` inventory
can use the same manifest-only format with `views: []`.
Individual drawing failures must also be reported as job warnings, producing `Partial` success;
an empty successful search does not require a missing-preferred-output warning. Deploy the updated
generic validator before advertising this behavior.

## Local preprocessor contract

Local preprocessing and remote conversion are separate installations. The preprocessor discovers
references and creates an isolated native package on the user's machine; it does not create
Modelryx Items, publish artifacts or need the remote worker key. Native runtimes may be required
on both machines, independently. HTTP `/analyze` below is a separate optional server-side capability.

Install the Local CAD Agent, then call its `app/register-preprocessor.ps1` with `WorkerId`,
`CadSystem`, `Version`, `Extensions`, `SourceDirectory` and `Executable`. Copy the complete
executable distribution, not just the apphost. The registered worker ID must match administration.
The dialog groups advertised extensions by CAD system and retains the selected system filter,
so multiple workers can advertise the same extension without selecting an arbitrary preprocessor.
A matching local registration is required
when an external worker is selected. FreeCAD's built-in local path remains available without one.

The agent starts the executable with exactly two arguments:

```text
preprocessor <absolute-source-path> <output-directory>
```

Return exit code zero on success and nonzero on execution failure. Send diagnostics to stderr,
and emit the JSON dependency report as one complete stdout line. Create the declared package
inside the assigned output directory. If `package` is omitted, the agent expects `cad-package.zip`.
For a successfully isolated single-file example:

```json
{
  "contract_version": "1.0",
  "analyzer_version": "example-dependencies-1",
  "document_type": "PART",
  "root_file": "Part.cad",
  "root_logical_path": "Part.cad",
  "files": [{"logical_path": "Part.cad", "is_root": true, "document_type": "PART"}],
  "references": [],
  "missing_references": [],
  "isolated_reopen_validated": true
}
```

Use package-relative logical paths and exactly one root. Include each dependency and its referring
document; report missing references with `reference`, `referenced_by` and a `kind`, optionally a
repair `suggestion`. Missing references block acceptance until repaired. Rebase only package copies,
then reopen them without allowing the original source locations to satisfy references. Set
`isolated_reopen_validated` only after this succeeds. The agent validates the report against the
package and enforces its own file, path and size limits.

Dependency files may declare `managed_item: false` while retaining their native `document_type`.
These files remain necessary package content and do not independently create managed Items.
Managed occurrences use `properties.is_bom_occurrence: true`; dependency-only edges use false.
Clients must preserve both file and edge policies through the report boundary.

When a managed BOM differs from the render hierarchy, PartMetadata assembly components may provide
`is_bom_occurrence`, `bom_occurrence_key` and `bom_parent_occurrence_id`. Native `occurrence_id` and
`parent_occurrence_id` remain rendering/extraction identities. The optional BOM fields identify the
effective managed relationship, including promoted children and repeated definition contexts.
Workers must retain every native occurrence even when it does not participate in the managed BOM.
Optional `bom_occurrence_aliases` can declare up to four explicit prior relationship keys for
existing BOMs. Conflicting keys that resolve to different managed revisions require reconciliation.
Deploy the schema/backend, frontend and Local CAD Agent updates together before enabling this policy.

For local duplicate checking, optionally write normalized `part-metadata.json` in the output
directory. The agent adds it to the report with `metadata_source_sha256` for the selected source;
extract it from the validated package while preserving the original source identity. Keep native
extraction and conversion behind disposable process boundaries and propagate cancellation to
owned child processes.

FreeCAD provides [build and registration scripts](../workers/freecad/DEVELOPMENT.md#local-preprocessor)
and an executable host as an example. The generic agent has no vendor SDK dependency.

## FreeCAD conversion profile

FreeCAD advertises `freecad`, part and assembly document kinds, and the `.fcstd` extension.
It returns its existing PFG preview archive as `modelryx-preview` (`application/zip`), normalized
`part-metadata` (`application/json`), and raw `native-snapshot` (`application/json`). It also
exposes `model-preview` (`application/json`) and `glb` (`model/gltf-binary`) for generic external
registration. An enabled matching FreeCAD registration takes precedence; otherwise a configured
external URL is required. The dedicated URL
integration retains its PFG publication path; external registration uses generic CAD publication
with separately validated GLB, navigation, metadata and native extraction outputs. The original FCStd package remains authoritative.
Dependency discovery belongs to the separate local preprocessor. Controlled CAD editing sessions
are disabled in this release.

## Optional HTTP dependency analysis

External workers may advertise `dependencyAnalysis: true` and implement the authenticated
`POST /analyze` endpoint. It accepts an `application/zip` body and the UTF-8 root path encoded
in `X-Modelryx-Root-Path-B64`. It returns a JSON dependency report without publishing records:

```json
{
  "document_type": "ASSEMBLY",
  "root_file": "root.cad",
  "root_logical_path": "project/root.cad",
  "files": [
    {"logical_path": "project/root.cad", "is_root": true, "document_type": "ASSEMBLY"},
    {"logical_path": "project/part.cad", "is_root": false, "document_type": "PART"}
  ],
  "references": [{"parent_logical_path": "project/root.cad", "child_logical_path": "project/part.cad", "instance_name": "part:1"}],
  "missing_references": []
}
```

List every referenced document and occurrence, use stable unique occurrence names within each
parent, and report missing references explicitly. Reference entries may also include `transform`,
`is_visible`, `is_suppressed`, `source_reference`, `reference_designator`, and `properties`.
The operator reviews the report and resolves Item identities before Modelryx accepts a replacement.
Workers must apply the same ZIP path and resource limits as for job submissions. Re-register after
changing advertised capabilities.

See the [standalone FreeCAD deployment](../workers/freecad/DEVELOPMENT.md#http-service)
for the reference implementation.

## Shared STEP and geometry service

The public [STEP worker](../workers/step/README.md) is a separately deployable conversion service.
Modelryx can submit STEP files directly, and CAD workers can submit exported STEP or supported
component bundles to generate GLB. Its existing capability endpoint and job states form a
geometry-service contract, while this SDK's CAD job envelope covers native extraction. Clients
should check the service's advertised capabilities and validate downloaded output before use.

For a native CAD job, retain the native snapshot as the source of record and record the STEP or
component export and GLB as derived outputs with generator and source provenance. Component-bundle
identities, hierarchy, transforms, and units must survive conversion. The server remains responsible
for associating validated results with the appropriate revision and publishing engineering records.

## New parts

`modelryx_worker_sdk.part_form` reads and checks the form of a new part (edit operation `part.create`).
The server uses it before it queues a part, and the worker before it builds one, so both give the same
answers. It has no dependencies.

## SDK development

Run `python -m pytest` from this directory. To install the Python helpers locally, run
`python -m pip install ./worker-sdk` from the repository root.

The opt-in [conformance probe](conformance/check_worker.py) exercises authentication, capability
discovery, multipart submission, replay, conflicting requests, terminal status, output hashes, and
terminal cancellation through HTTP. Install `./worker-sdk[conformance]`, then run:

```sh
python worker-sdk/conformance/check_worker.py --url http://127.0.0.1:8090 \
  --source Pump.FCStd --root Pump.FCStd --cad-system freecad --document-kind part \
  --output model-preview=application/json --output glb=model/gltf-binary \
  --output part-metadata=application/json --output native-snapshot=application/json
```

Set `MODELRYX_INTERNAL_WORKER_KEY` in the environment. For a dependency ZIP, pass
`--media-type application/zip` and the root's path within the archive. The probe creates a real
worker job and uses the worker's normal retention policy. Active cancellation, restart recovery,
TLS deployment, and CAD-specific semantic outputs need separate qualification.

To qualify the existing dedicated FreeCAD URL/PFG integration separately, replace the
`model-preview` and `glb` probe roles with `--output modelryx-preview=application/zip`.
Passing the generic probe does not establish native metadata accuracy, BOM fidelity or local
preprocessor correctness. Exercise parts, repeated/nested assembly references, missing references,
source immutability and embedded fallback using the reference worker's tests and native fixtures.
