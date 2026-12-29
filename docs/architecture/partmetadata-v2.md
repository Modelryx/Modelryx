# PartMetadata 2.0

One metadata document for parts, assemblies and drawings from every CAD worker. The contract is
[`part_metadata_v2.json`](../../server/src/server/modelryx/metadata/schemas/part_metadata_v2.json).
This page explains the choices; the schema has every field.

**Status:** the contract and the converter from 1.0 exist. The server still stores and reads 1.0,
and workers must keep sending 1.0 until the server accepts 2.0.

Examples: [part](partmetadata-v2/part.json), [assembly](partmetadata-v2/assembly.json),
[drawing](partmetadata-v2/drawing.json).

## Rules

1. **One home per fact.** The server calculates what can be calculated: component counts, feature
   counts, sorted dimensions, the normalized material.
2. **Missing means left out.** No nulls and no zeros as placeholders. A drawing has no `geometry`.
3. **One unit system.** Lengths in mm, angles in degrees, mass in kg, also for parameters and
   annotations. `source_value` and `source_unit` may keep the original.
4. **Modelryx never reads `native`.** It is for diagnosis, at most 256 KB. A field that Modelryx
   needs is added to the common part.
5. **An unknown field is a warning.** It is removed and the job goes on, so a newer worker works
   with an older server. A missing required field or a wrong type is an error.
6. **Every change raises the version.** 2.1 adds optional fields, 3.0 changes a meaning.

## Sections

| Section | Content |
| --- | --- |
| `source` | CAD system, its version, the version that saved the file, worker, time, units of the file |
| `identity` | Name, kind (`part`, `assembly`, `drawing`, `unknown`), part number, revision, description |
| `configurations` | One entry per kind of choice: configuration, model state, family member, display, arrangement, reference set |
| `geometry` | Bounding box, center, volume, area, topology. Optional |
| `physical` | Material as written, density, mass and where the mass comes from, center of mass |
| `features` | Items with type and operation (`add`, `cut`), and holes that point to their item |
| `parameters` | One list for showing and editing. `value` is what an edit sends |
| `parameter_links`, `sketches`, `reference_geometry` | What the CAD system knows about its construction |
| `pmi`, `pmi_views` | 3D annotations and saved views |
| `drawings` | Sheets, title block, text sections, entities |
| `assembly` | `definitions`, `components`, `bom_views`, `joints` |
| `manufacturing` | Process, stock, treatment, roughness, finish, supplier, manufacturer |
| `properties` | Custom properties of the CAD file, nothing the worker counted |
| `quality` | Status of each section, and warnings with a code |

## Components

A part is described once in `definitions`. Each placement in `components` points to it with
`definition_id`. Two placements share a definition only when all facts are the same.

- `transform` places the component in its parent, row by row, in mm. The last row is `0 0 0 1`.
  Leave it out when it is not known.
- `bom.included` is false for a component that the CAD system leaves out of the BOM.
- `bom.parent_id` is only sent when the BOM parent is not `parent_id`. Null is the top level.

## Annotations

A 3D annotation and a drawing entity are the same record. A drawing entity adds `page`, `view` and
`box`. `lower` and `upper` are signed deviations from `value`. `tolerance_text` is for a tolerance
that is only known as text. `drawings[].tolerances_complete` says whether every tolerance is there.

## Conversion from 1.0

`modelryx.metadata.upgrade.upgrade_part_metadata` converts what a worker sent and what the server
stored. It does not guess:

- Placeholder zeros are left out. A file with sheets and no body becomes a `drawing`.
- `PAD` and `POCKET` become `EXTRUSION` with `add` and `cut`. Other extrusions have no operation,
  because 1.0 does not say it.
- The counts of 1.0 are kept in `features.counts`, since some workers count more exactly than one
  per item.
- Material family, grade and temper are left out, because the server may have guessed them.
- A placement is kept only from workers that declare `parent-row-major-mm` (Solid Edge and
  SolidWorks). The others get the warning `PLACEMENT_UNKNOWN`.
- A tolerance that cannot be read sets `tolerances_complete` to false.
