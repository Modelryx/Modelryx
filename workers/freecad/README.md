# FreeCAD worker

The FreeCAD worker reads FreeCAD files for Modelryx. For every part, assembly or drawing it makes a 3D preview,
metadata, a STEP file and a PDF of the drawing pages, and for parts also files for 3D printing. It also applies the CAD edits that designers confirm.

There are two parts to install:

| What | Where | Needed for |
| --- | --- | --- |
| [Worker](#1-start-the-worker) | One server with Docker | Previews, metadata, STEP files, drawings and edits |
| [Local preprocessor](#3-set-up-open-cad-file) | Every computer that uses **Open CAD File** | Finding the linked files of an assembly |

To change or test the worker itself, read the [development guide](DEVELOPMENT.md).

## Set up

Run the commands from the root of the repository, in PowerShell.

### 1. Start the worker

1. Copy the settings file:

   ```powershell
   Copy-Item workers/freecad/.env.example workers/freecad/.env
   ```

2. Choose a long random key and set it in two places:

   - in `workers/freecad/.env`: `MODELRYX_WORKER_API_KEYS=<key>`
   - in the `.env` of the Modelryx server, with the address of the worker. Keep the entries of other workers:
     `MODELRYX_CAD_WORKER_KEYS={"http://host.docker.internal:8090":"<key>"}`

   Restart the Modelryx server afterwards.
3. Start the worker. The first start builds the image, which takes a while:

   ```powershell
   .\workers\freecad\scripts\start-freecad-server.ps1 -ListenAddress 0.0.0.0
   ```

`-ListenAddress 0.0.0.0` lets Modelryx in Docker Desktop on the same computer reach the worker. Without it, only
programs on this computer can. Use `-Port 8091` for another port, and `-SkipBuild` to start without building again.

If the worker runs on another computer, put it behind HTTPS and let only the Modelryx server reach it. See
[worker security](../../docs/security/worker-security.md).

### 2. Register it in Modelryx

1. Open **Administration > Operations** and choose **Register server**.
2. Enter `freecad` as the worker ID, and the same address as in the key setting, such as
   `http://host.docker.internal:8090`.
3. Save. Modelryx checks the worker and shows it as online.

To check that it works, check in a FreeCAD part and wait for its 3D preview.

### 3. Set up Open CAD File

Do this on every Windows computer where people use **Open CAD File** for FreeCAD files. It needs FreeCAD. Building
also needs the .NET 10 SDK.

```powershell
.\local_cad_agent\install-windows.ps1
.\workers\freecad\scripts\build-preprocessor.ps1
.\workers\freecad\scripts\register-preprocessor.ps1 -WorkerId freecad
```

Use the worker ID from step 2, then restart the Local CAD Agent. You need to build only once: copy the whole folder
`workers/freecad/artifacts/preprocessor` to the other computers and pass it to the last command with
`-PreprocessorDirectory`. Your CAD files are never changed.

## Settings

Change these in `workers/freecad/.env` and run the start script again.

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_WORKER_API_KEYS` | none | Key of the worker. Separate several with commas to replace one without a break |
| `MODELRYX_FREECAD_VERSION` | `1.1.3` | [FreeCAD version](#freecad-version), `1.1.3` or `26.3` |
| `MODELRYX_FREECAD_EDITING_ENABLED` | `true` | Allow [CAD edits](../../docs/workers/cad-editing.md) * |
| `MODELRYX_FREECAD_STEP_ENABLED` | `true` | Make [STEP files](#step-files) * |
| `MODELRYX_FREECAD_MESH_ENABLED` | `true` | Make [files for 3D printing](#files-for-3d-printing) * |
| `MODELRYX_FREECAD_SIZES_ENABLED` | `true` | Make the [list of sizes](#sizes) * |
| `MODELRYX_FREECAD_DRAWING_PROJECTION` | `third` | Views of automatic drawings: `third` angle (US, Canada) or `first` angle (Europe) |
| `MODELRYX_FREECAD_MEMORY_LIMIT` | `8g` | Memory for the worker |
| `MODELRYX_FREECAD_STAGE_TIMEOUT_SECONDS` | none | Time limit for each step of a conversion |

\* [Register the worker again](#update-the-worker) after changing it.

## What you get

### STEP files

Every part and assembly gets a STEP file with exact shapes, names and positions. It is listed under **Artifacts**.

- It has what the preview shows, without hidden parts. Check the preview before you send the file to somebody.
- It has no sketches, features, parameters, colors or meshes.
- An existing revision gets its file when you generate the preview again.

### Files for 3D printing

Every part with a solid gets an STL and a 3MF file, listed under **Artifacts**. Both are in millimeters. Prefer 3MF: an
STL file does not say its unit.

- They are triangles within 0.05 mm of the exact shape. For machining, use the STEP file.
- Assemblies and parts with only surfaces get none.

### Sizes

A part with a configuration table has a list of its sizes under **Model > Sizes**, with the values that differ, the
overall size, volume, weight, material and a STEP file of each.

Select sizes and choose **Create Items** to make an Item of each. It gets the next part number, revision A and its own
FreeCAD file, set to that size and still with the whole table. The list then links to it.

- The Items are independent afterwards: a later change to one part does not change the others.
- The list shows the first 100 sizes. A size that does not rebuild shows the reason.
- A part whose file links to other FreeCAD files has no list.
- The weight needs a material with a density in FreeCAD.
- An existing revision gets its list when you generate the preview again.

### Configurations

For a part or assembly with a configuration table, open **Generate metadata & preview** on the revision and choose a
configuration under **Model state**. The preview, metadata, STEP file and drawing then show it.

- A revision shows one configuration at a time. The CAD file does not change.
- Only tables in the file itself are offered, not those of linked files.
- Edits apply to the configuration that is saved in the file.
- If the list is missing, generate the metadata once with the current worker.

### Drawings

The drawing pages (TechDraw) of a file are shown as a PDF next to its 3D preview.

### Automatic drawings

Choose **More > Make drawing** on a part to add an A3 page with three views, a 3D view, the overall size, holes, slots,
rectangular pockets and radii. See [how to make one](../../docs/workers/cad-editing.md#drawing-of-a-part).

- It is a draft. It has no tolerances or chamfers, and names what is missing on the sheet.
- The file must have one solid and no drawing page yet. Assemblies are refused.
- An edit in Modelryx updates the page. After a change in FreeCAD, make the drawing again.

### CAD edits

Designers can change dimensions and the material of a part, and make new parts from a description. See
[CAD editing](../../docs/workers/cad-editing.md).

## FreeCAD version

The worker runs with FreeCAD 1.1.3 or 26.3. To use 26.3, set `MODELRYX_FREECAD_VERSION=26.3` and run the start script
again. Do not use other values.

- **Install 26.3 on all computers at the same time.** An edited part is saved in the format of the worker, and an older
  FreeCAD can lose features of such a file.
- **Do not go back to 1.1.3** after parts were saved with 26.3. That worker refuses to edit them.
- **Open CAD File** uses the installed FreeCAD that saved the file, or the next newer one. It refuses a file that is
  newer than all of them.

## Update the worker

1. Update the Modelryx server first.
2. Run `start-freecad-server.ps1` again, with the same options as before.
3. In **Administration > Operations**, select the worker, choose **Re-register** or **Edit**, and save. If its features
   changed, Modelryx sends it no jobs until you do this.
4. If the preprocessor changed, build and register it again on each computer (step 3 of the setup).
5. To get new results for an existing revision, use **Generate metadata & preview**.

## Problems

| Problem | What to do |
| --- | --- |
| The start script says that the worker did not become ready | Read the log with the command below |
| Modelryx cannot reach the worker | Start it with `-ListenAddress 0.0.0.0`, and register an address that the server can reach |
| Modelryx says that the key is wrong or missing | The key must be the same in both `.env` files, and the address the same as in the registration |
| The worker is online but gets no jobs | [Register it again](#update-the-worker) |
| **Open CAD File** does not offer FreeCAD files | Check that the worker is online, the worker ID is the same in step 2 and step 3, and the agent was restarted |
| **Open CAD File** does not find FreeCAD | Set `MODELRYX_FREECAD_CMD` to its Python, such as `D:\Apps\FreeCAD 26.3\bin\python.exe`, and restart the agent. It is then used for every file |
| An assembly has no components | It was checked in as a drawing by an older version. Update the preprocessor and check it in as a new item |
| An edit is refused | The message gives the reason: a newer FreeCAD saved the file, the worker lacks an add-on or cannot load an object, or the body has no solid after the change. The preview still works |

Read the log, or stop the worker. Its jobs are kept:

```powershell
docker compose -p modelryx-freecad-standalone -f workers/freecad/compose.standalone.yaml --env-file workers/freecad/.env logs -f freecad
docker compose -p modelryx-freecad-standalone -f workers/freecad/compose.standalone.yaml --env-file workers/freecad/.env stop freecad
```

## Known limits

- Texts, labels and dimensions that are drawn in the 3D model are not shown in the preview.
- Holes are found from Hole features and from circles in pads and pockets, not from cuts of the Part workbench.
- The worker converts one file at a time. To share the work, start more workers and register each one with its own ID.
