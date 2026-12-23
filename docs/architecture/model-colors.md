# Coloring a 3D model by data

**Status:** built. The links are in `services/preview_links.py`, the data in `api/part_data.py`, the
groups and their colors in `front/src/pages/partColors.ts`, and the panel in `ModelColors.tsx`.

**Color by** in the 3D preview paints every part by what Modelryx knows about it: which parts are
steel, which are not released yet, which standard parts are obsolete. A legend counts each value and
selects its parts.

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. How is a line of the parts list linked to a 3D part? | By the ID from the CAD system. If there is none, by name, when only one line has that name at that place in the structure | By ID only. Exact, but parts from FreeCAD stay gray until its worker writes an ID and previews are generated again |
| 2. Which data can be chosen? | Material, class, standard status and release state | Supplier as well. Modelryx does not store suppliers yet, so this needs a new field on items first |
| 3. What does a saved view or a note keep? | That it is colored by, say, release state. Opening it shows today's data | The colors as they were. A review can then show what was true at the time, but every view stores a value for each part |

## Linking comes first

Class, status and release state belong to items, so a 3D part needs a link to its line in the parts
list. The server had such links (`preview/occurrence-map`), but they rarely worked. In the development
database on December 23, 2026, none of 9 lines in 4 assemblies had one:

| Assembly from | Lines | Why there was no link | With the rules below |
| --- | --- | --- | --- |
| FreeCAD (2) | 5 | The 3D file has generated IDs. The label, such as `SPACER-1`, is the same on both sides | 5 linked by name |
| SolidWorks | 2 | The line's ID has the file name in front: `car_model.sldasm::solidworks-occurrence-…` | 2 linked by ID |
| Creo | 2 | The preview came from a STEP conversion without names | None. It needs a preview from the Creo worker |

Better links also help what exists today: the component panel shows item, revision and quantity for a
selected part, and Ask Modelryx can select it.

The rules, in this order:

1. The line's ID, with or without the file name in front, equals the ID of exactly one 3D part.
2. The line's reference (`SPACER-1`) equals the name of exactly one 3D part at the same place in the
   structure, and no other line there has this reference. Parts inside another component are at
   another place. Items below a joint repeat a part and are skipped, and so are features.
3. Otherwise there is no link. Nothing is guessed from order, position or shape.

Lines of subassemblies are linked in the same way inside the 3D part of their subassembly. A link by
name is marked as such in the component panel.

## What can be chosen

| Color by | From | Values |
| --- | --- | --- |
| Material | The 3D part itself, if the CAD file has a material for it, or else the metadata of the linked revision | As written in the CAD file. Only upper and lower case are treated as equal |
| Class | The item's classification | The class. With more than 8 classes, those with the same parent are put together |
| Standard status | The item's classification | Preferred, approved, restricted, obsolete |
| Release state | The revision used in the assembly | Working, in approval, approved, released, superseded, obsolete |

- The data is what is true now, also when an older version of the assembly is open. The revision of
  each part is the one that this version uses.
- A part gets the data of the closest linked component above it. For material, only if that component
  is a part, because a subassembly has no material of its own.
- A single part can be colored by material when its bodies have different ones. The other choices
  need an assembly.

Today only material would show much: 12 of 37 current revisions have one. No item has a class or a
standard status yet, and all revisions are "Working". A choice without any data is listed but cannot be
chosen, and says why.

## On the screen

- **Color** in the toolbar opens a panel with the choice and the legend, and starts with the first
  choice that has data. Closing the panel brings the CAD colors back.
- The legend lists each value with its color and number of parts. A click selects these parts; a
  checkbox hides them. The row of a selected part is marked, so that nobody has to tell the colors
  apart to know what a part is.
- Parts without data are light gray and counted: "No material (12)". Parts without a link are counted
  separately, so that missing data and a missing link are not confused.
- Status and release state have fixed colors, for example red for obsolete. Materials and classes get
  up to 8 distinct colors, the most frequent first; the rest is "Other". More colors would only look
  different to some people.
- Section, explode, measuring, notes and transparency work as before. Selected parts are outlined in
  white and not tinted, so that the color stays readable. Glass and other see-through parts stay so.
- `ByLayer`, `Global` and similar entries from CAD files are not materials and are ignored.
- A saved view and a note keep the choice (decision 3).

## API and data

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/revisions/{id}/preview/part-data?snapshot_id=…` | `links`: each linked 3D part (`preview_id`), its revision, and whether the link rests on a name. `parts`: each of these revisions once, with item, material, class with the classes above it, standard status and release state. `unlinked`: the number of lines without a link. `whole`: for a single part, the revision that the whole model belongs to |
| `GET …/preview/occurrence-map` (changed) | Uses the new rules |

The material inside the 3D file is not part of the answer, because the viewer has it already. An older
version of an assembly that is not released only has links for its direct lines, as its subassemblies
may have changed since.

There is no new table. The stored state of a view has an optional field `colorBy`: `material`, `class`,
`standard` or `release`.

Read access is the same as for the parts list: if a component is restricted to projects that the caller
is not in, the answer is `403`. The model can then only be colored by the material in the 3D file.

## Order of work

1. Better links between the parts list and the 3D parts. Useful without the colors. **Done** for the
   direct lines of an assembly in the preview; the rules already cover lines of subassemblies.
2. The data for each part, on the server. **Done.**
3. Colors and legend in the viewer, also in saved views and notes. **Done.**

Each step can be committed on its own.

## Not included

- Mass, cost or other numbers as a color scale.
- Rules such as "red if not released and older than a year".
- Changing a class or status from the legend.
- Colors in the revision comparison, which has its own.
- Joining spellings of one material, such as `Steel` and `S235`. This belongs to the material data.
