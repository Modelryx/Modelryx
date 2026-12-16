# Controlled CAD editing (FreeCAD)

Designers can change a dimension or the material of a FreeCAD part from Modelryx, either on the
revision page or by asking Ask Modelryx. The FreeCAD worker applies the change to a working copy
and checks that the part still rebuilds; the change reaches the item only after the designer
reviews the result and saves it as a new version or revision.

Editing is off by default. Other CAD workers (Inventor, Solid Edge, AutoCAD, SolidWorks, NX)
convert files only; editing for them is a future enhancement.

## Switch it on

| Where | Setting | Value |
| --- | --- | --- |
| FreeCAD worker | `MODELRYX_FREECAD_EDITING_ENABLED` | `true` |
| Modelryx server and general worker | `MODELRYX_CAD_EDITING_ENABLED` | `true` |

With the worker setting on, `GET /api/v1/capabilities` on the FreeCAD worker adds an `editing`
block (edit contract version 1). If the worker is registered under **Administration > External
CAD Workers**, open the registration and re-register it so Modelryx stores the new
capabilities. A worker found through `MODELRYX_CAD_WORKER_URL` is read on each request.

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

Named sketch constraints show their name. Unnamed ones show their type and index, so naming
important constraints in FreeCAD makes them easier to pick. Assemblies and drawings are not
edited.

## On the revision page

1. Open a working FreeCAD part revision and choose **More > Edit CAD dimensions**.
2. Pick a dimension or **Material**, enter the new value and press **Check the change**. The
   server checks the value against the current model and shows "Change Pad Length from 8 mm to
   12 mm". Nothing has run yet.
3. Press **Apply in FreeCAD** (first confirmation). The worker opens a copy of the file, makes
   the change, recomputes, saves and reopens it, and converts the result for the preview.
4. When it finishes, the panel shows how volume and surface area changed. **Review and save**
   opens the review page; **Discard** drops the working copy.
5. On the review page, **Save as new version or revision…** and then **Confirm** (second
   confirmation) creates the version or revision. It is processed like any upload.

If FreeCAD cannot rebuild the part, the panel says why, for example "The change made these
features fail to rebuild: Fillet (Touched, Invalid). Fillets and chamfers point at specific
edges...". The working copy is discarded and the revision is unchanged.

While an edit is open the revision is checked out to the designer, so a second edit or a
revision edit waits until it is saved or discarded.

## From Ask Modelryx

With editing on, Ask Modelryx (designers, `MODELRYX_AI_ASSISTANT_ACTIONS_ENABLED=true`) has two
more tools:

- `get_cad_parameters` lists the editable values of a working part revision.
- `propose_cad_edit` prepares the `edit_cad_parameter` action. The card shows the change with
  **Confirm** and **Cancel**. Confirm starts the worker (first confirmation) and links to the
  revision's edit panel, where the designer reviews and saves the result (second confirmation).

Ask "Change the pad length of this plate to 12 mm" with the part open. See
[Controlled actions](../ai/controlled-actions.md).

## Edit contract version 1

Editing reuses the conversion job of the external worker contract:

- The worker advertises `editing: {"version": "1", "documentKinds": ["part"], "operations":
  [...]}` in its capabilities.
- `POST /api/v1/jobs` accepts an optional `editPlan` with exactly `operation`, `target_id`,
  `parameter`, `expected_value`, `new_value`, `source_sha256` (and `unit` for sketch
  constraints). `source_sha256` must match the uploaded source, the plan is at most 16 KB, and
  the job must ask for the `edited-source` and `edit-report` outputs.
- The worker applies the plan, verifies the expected value before and the new value after, and
  converts the edited document. A failed edit ends the job with error code `EDIT_FAILED`.
- The server checks the edit report (checksum, no feature errors, valid solid) before it
  offers the result.
