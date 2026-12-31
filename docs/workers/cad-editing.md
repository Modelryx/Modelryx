# Controlled CAD editing (FreeCAD, Inventor, SolidWorks, AutoCAD, Solid Edge)

Designers can change a dimension or the material of a FreeCAD, Inventor, SolidWorks or Solid Edge part, or a
title block value or parameter of an AutoCAD drawing, from Modelryx,
either on the revision page or by asking Ask Modelryx. The CAD worker applies the change to a
working copy and checks that the part still rebuilds; the change reaches the item only after the
designer reviews the result and saves it as a new version or revision.

Editing is on by default for supported parts. Solid Edge enables only `.par` parts by default.
NX supports conversion only.

## Settings

| Where | Setting | Default |
| --- | --- | --- |
| FreeCAD worker | `MODELRYX_FREECAD_EDITING_ENABLED` | `true` |
| Inventor and SolidWorks workers (`.env`) | `Worker__Editing__Enabled` | `true` |
| AutoCAD worker (`.env`) | `ContractWorker__Editing__Enabled` | `true` |
| Solid Edge worker (`.env`) | `Worker__Editing__Enabled` and `Worker__Editing__Parts` | `true` |
| Solid Edge worker (`.env`) | `Worker__Editing__SheetMetal` and `Worker__Editing__Drawings` | `false` |
| Modelryx server and general worker | `MODELRYX_CAD_EDITING_ENABLED` | `true` |

Set a value to `false` to switch editing off there. A worker with editing on adds an `editing`
block (edit contract version 1) to `GET /api/v1/capabilities`. Modelryx stores the capabilities of
a worker registered under **Administration > Operations** when it is registered, so after
upgrading a worker from a release where editing was off, or after changing its setting, open the
registration and re-register it. A worker found through `MODELRYX_CAD_WORKER_URL` is read on each
request.

With the server setting off, every editing route answers 404 and edit jobs are refused.

## What can be edited

The edit panel and Ask Modelryx offer only values the worker can change safely:

| Kind | Examples | Rule |
| --- | --- | --- |
| Sketch dimensions | Width, Height, HoleDiameter, Horizontal distance #1 | Driving, active, not set by an expression; distance, radius, diameter or angle |
| Pad length | Pad Length | Only when the pad type is Length (not Up to face) |
| Pocket depth | Pocket Depth | Only when the pocket type is Length (a Through all pocket is not offered) |
| Hole diameter, fillet radius | Hole Diameter, Fillet Radius | Positive values |
| Material | Steel | Applied to every solid in the document |

For Inventor parts:

| Kind | Examples | Rule |
| --- | --- | --- |
| Parameters | Thickness, Width, d12 | Model or user parameters whose expression is a plain number (`8 mm`, `30 deg`), in length or angle. Parameters set by a relation (`Width * 2`), an iPart table or a reference dimension are listed but not offered. |
| Material | Aluminum 6061 | Any material in the part or Inventor's material libraries, by display name |

Inventor parameters appear under **Parameters** in the edit panel. Giving important parameters
a user parameter name (Manage > Parameters) makes them easier to find than `d12`.

For SolidWorks, use a standalone `.SLDPRT` in its saved active configuration. Assemblies, drawings, packaged
parts, parts with external references and design tables are excluded.

| Kind | Example | Rule |
| --- | --- | --- |
| Driving dimension | `D1@Sketch1` | Use an editable dimension and a positive value in mm or degrees. Linked, driven and equation-controlled dimensions stay read-only. |
| Global variable | `"Height" = 25mm` | A single-configuration part can expose a verified literal length or angle. Expressions, unitless values and variables with disabled equations stay read-only. |
| Material | Alloy Steel | Use the exact material name in the default library or a name and library approved by the worker administrator. |

The worker rebuilds and saves a copy, then reopens it in a fresh session to verify the change.
Refresh the worker registration after upgrading and reprocess older parts to populate editable
parameters.

For AutoCAD drawings (DWG only, not DXF):

| Kind | Examples | Rule |
| --- | --- | --- |
| Title block | REVISION, PART_NUMBER, TITLE, DRAWN_BY | Attribute values of block references in model space and on the layouts. The worker changes every copy of the tag (one per sheet), so the copies must agree before the change. One line, at most 255 characters. |
| Parameters | Width, d1 | Parameters Manager variables (user parameters and dimensional constraints) whose expression is a plain number. Values are in drawing units, without a unit. Relations such as `Width/2` are not offered. |

AutoCAD drawings have no material edit. A title block tag shows only when it has a value in the
drawing; give the attribute a placeholder value in AutoCAD to make it editable.

For Solid Edge, see the README of its worker for the values that can be changed. A drawing (`.dft`)
needs the models it shows: upload them together as one folder, with the drawing as the main file.
Modelryx then sends the models to the worker with each edit, and the new version or revision keeps
them. A drawing that was uploaded without its models cannot be edited.

Named sketch constraints show their name. Unnamed ones show their type and index, so naming
important constraints in FreeCAD makes them easier to pick. Assemblies, and drawings other than
AutoCAD DWG files, are not edited.

## Drawing of a part

The FreeCAD worker can add a drawing page to a part: three views, a 3D view, the overall size, and
the size and position of holes, slots, rectangular pockets and radii. It is a draft to check and complete, not a drawing to manufacture from. The
[development guide of the worker](../../workers/freecad/DEVELOPMENT.md#automatic-drawings) lists what it shows.

1. Open a working FreeCAD part revision and choose **More > Make drawing**, then press **Make drawing**.
   The item number, name and material and your name go into the title block.
2. When the drawing is ready, press **Review and save** and check it on the review page.
3. Choose **Save as new version or revision…** and confirm, or **Discard** it. The page is stored in the
   FreeCAD file, and the PDF is shown with the 3D preview.

You can also ask Ask Modelryx: "Make a drawing of this part". It works without an AI provider.

The menu entry is missing if the worker does not offer `drawing.create`; update and re-register it.
Through the API, the plan is `{"operation": "drawing.create"}`, optionally with the
`date` for the title block, and
`GET /api/v1/cad-sessions/{session_id}/result/drawing` returns the PDF to review.

The title block has no revision, because the designer decides only after the review whether the result
becomes a new one. "Approved by" stays empty too.

A file that already has a drawing page is refused, unless Modelryx made the page and nobody changed it
since. After every edit in Modelryx, the worker makes its own page again, so that the numbers and
depths of the holes stay right. The edit report has the outcome under `drawing`: `created`, `redrawn`,
`kept` (somebody changed the page, so check it) or `removed` (it could not be made again, with the
reason). The edit panel and the review page show it, and the review page of an edit also shows the PDF.

## New parts from a form

The FreeCAD worker can also build a new part: a plate, block, L bracket, U channel or disc with holes,
threads, bolt circles, pockets and slots. The [development guide of the worker](../../workers/freecad/DEVELOPMENT.md#new-parts-from-a-form)
describes the form. People who may create Items can describe the part in
[Ask Modelryx](../ai/controlled-actions.md), which fills in the form, or use the API.

When the part is built, **Look at it and check it in** opens its page (`/new-parts/{id}`). It shows the 3D model, every
size with a mark on the assumed ones, and what the CAD system measured. **Continue to check-in** opens the check-in page
with the file already loaded. There you choose the number and the project. If the part has the same shape as an Item
that you can read, you choose between that Item and a new one. **Discard** deletes the part.


| Request | What it does |
| --- | --- |
| `POST /api/v1/part-drafts` with `name` and `form` | Checks the form and builds the part in the background. A wrong form gets status 422 with all its `problems`. |
| `GET /api/v1/part-drafts/{id}` | `status`: `QUEUED`, `RUNNING`, `READY`, `FAILED` (see `detail`), `DISCARDED` or `CHECKED_IN`. When it is ready: the measured size and volume (`measured`), the form in words (`sizes`), and the `files`: `source`, `model` (GLB), `preview`, `metadata` and `step`. |
| `GET /api/v1/part-drafts` | Your own new parts. |
| `POST /api/v1/part-drafts/{id}/check-in` | Opens the finished file as an upload, with its duplicate check, and returns its `staging_id`. There the part gets its number and project like any other upload. |
| `POST /api/v1/part-drafts/{id}/discard` | Stops building the part, or deletes the result. |

A new part is no Item until it is checked in. Only the person who asked for it and administrators can
see it, and it is deleted after 7 days. One person can have 5 parts
waiting. If the CAD worker is busy or restarting, the general worker asks it again for about ten minutes.

**Update the server first**, then rebuild and re-register the FreeCAD worker: an older server refuses a
worker that offers `part.create`.

## On the revision page

1. Open a working revision of a supported file and choose **More > Edit CAD dimensions**.
2. Pick an editable parameter, dimension, attribute or **Material**, enter the new value and press **Check the change**. The
   server checks the value against the current model and shows "Change Pad Length from 8 mm to
   12 mm". Nothing has run yet.
3. Confirm the change using the **Apply** button for your CAD system. The worker opens a copy of the file, makes
   the change, recomputes, saves and reopens it, and converts the result for the preview.
4. When it finishes, the panel shows how volume and surface area changed. **Review and save**
   opens the review page; **Discard** drops the working copy.
5. On the review page, **Save as new version or revision…** and then **Confirm** (second
   confirmation) creates the version or revision. It is processed like any upload.

If the CAD system cannot rebuild the part, the panel says why, for example "The change made these
features fail to rebuild: Fillet (Touched, Invalid). Fillets and chamfers point at specific
edges...". The working copy is discarded and the revision is unchanged.

The FreeCAD worker refuses to edit a file that was saved with a newer FreeCAD, or that uses an
add-on which the worker does not have. Saving it would remove features or cut the link to the add-on.
The panel gives the reason.

While an edit is open the revision is checked out to the designer, so a second edit or a
revision edit waits until it is saved or discarded.

## From Ask Modelryx

With editing on, Ask Modelryx (designers, `MODELRYX_AI_ASSISTANT_ACTIONS_ENABLED=true`) has three
more tools:

- `get_cad_parameters` lists the editable values of a working part revision.
- `propose_cad_edit` prepares the `edit_cad_parameter` action. The card shows the change with
  **Confirm** and **Cancel**. Confirm starts the worker (first confirmation) and links to the
  revision's edit panel, where the designer reviews and saves the result (second confirmation).
- `propose_drawing` prepares the `make_drawing` action in the same way.

Ask "Change the pad length of this plate to 12 mm" with the part open. See
[Controlled actions](../ai/controlled-actions.md).

## Edit contract version 1

Editing reuses the conversion job of the external worker contract:

- The worker advertises `editing: {"version": "1", "documentKinds": ["part"], "operations":
  [...]}` in its capabilities. AutoCAD advertises `["part", "drawing"]`; a DWG edit job is sent
  with `documentKind` `drawing`.
- `POST /api/v1/jobs` accepts an optional `editPlan` with exactly `operation`, `target_id`,
  `parameter`, `expected_value`, `new_value`, `source_sha256` (and `unit` for sketch
  constraints). `source_sha256` must match the uploaded source, the plan is at most 16 KB, and
  the job must ask for the `edited-source` and `edit-report` outputs.
- The worker applies the plan, verifies the expected value before and the new value after, and
  converts the edited document. A failed edit ends the job with error code `EDIT_FAILED`.
- A worker that returns a Modelryx preview package (`modelryx-preview`, FreeCAD) is asked for it
  plus the edit outputs. A worker on the native contract (Inventor and SolidWorks) is asked for
  `native-snapshot`, `part-metadata`, `model-preview`, `edited-source` and `edit-report`, with
  `glb` preferred. Without a GLB the review shows metadata only. If the worker offers `pmi`, it is preferred too, so
  that the new version keeps the [dimensions and tolerances](../architecture/model-pmi.md) on the model.
- `parameter.set_value` (Inventor and SolidWorks) uses `target_id` `parameters`, the parameter name as
  `parameter`, and `unit` `mm` or `deg`. Workers list parameters in `native.parameters` with
  `edit_value`, `edit_unit` and `editable`.
- `attribute.set_value` (AutoCAD) uses `target_id` `title-block`, the attribute tag as
  `parameter` and text values. AutoCAD `parameter.set_value` plans have no `unit`. Title block
  values come from `native.title_block`.
- `drawing.create` (FreeCAD) uses `target_id` `document`, `parameter` `drawing`, an empty
  `expected_value`, and the title block texts as `new_value`. The job must return `drawing-pdf`.
- `part.create` (FreeCAD) has no document to edit. The uploaded source is the form as JSON, under the
  file name of the new part. The plan has `target_id` `document`, `parameter` `part`, and empty values.
  The server and the worker check the form with `modelryx_worker_sdk.part_form`. The report has the
  measured size, volume and number of holes under `observed_after`.
- For a worker with a preview package, the server prefers `step`, `drawing-pdf`, `mesh-stl`, `mesh-3mf` and
  `size-family` if the worker offers them, so that an edited part keeps these files.
- The server checks the edit report (checksum, no feature errors, valid solid) before it
  offers the result. A report with `document_kind` `drawing` may have no solids (2D drawings).
- The edited source is uploaded to the worker under the revision's own file name, so AutoCAD and
  Inventor name the document after it. An edited AutoCAD drawing keeps its artifact type
  (Drawing) in the new revision. Its drawing PDF is not regenerated by the edit: open
  **Generate metadata & preview** on the new revision and press **Generate again**.
