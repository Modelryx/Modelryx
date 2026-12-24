# Clash check in the 3D preview

**Status:** built: the check, the list, the picture of each place, notes from there, intended overlaps, and
questions in Ask Modelryx. The calculation is in `front/src/clash/`, the panel in `front/src/pages/ClashPanel.tsx`.

The clash check finds parts of an assembly that take up the same space: a screw that is too long, a
bracket that cuts into a housing. It is a quick look during a review. It does not replace the
interference check of the CAD system, which knows the exact shapes, threads and fits.

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. Where is it calculated? | In the browser, from the 3D file that is on the screen. It works for every CAD system and needs no worker or license. Very thin overlaps cannot be told from the roughness of the 3D file | On the server with exact shapes. It finds overlaps of any size, but only for assemblies with a STEP or FreeCAD file, and each check waits in the queue |
| 2. What is kept? | Only which overlaps are intended, such as a screw in its thread. They are stored on the assembly for everybody. The results are calculated anew each time | Nothing. Simpler, but every check lists the same screws again |
| 3. What is reported? | Overlaps only | Also parts that are closer than a given distance, such as 1 mm. It is useful for moving parts, but needs a distance for each case and gives long lists |

## What was measured

All tests used the 3D files as they are, with the open-source library
[Manifold](https://github.com/elalish/manifold) (Apache 2.0) on this development computer.

### Does it find the right ones?

ASM-000004, the FreeCAD excavator, was checked with the exact shapes in FreeCAD and with the 3D file.
The thickness is an average: twice the volume of the overlap, divided by its surface.

| Parts | Exact | From the 3D file |
| --- | --- | --- |
| Stick and bucket | 0.59 mm | 0.56 mm |
| Base and boom cylinder | 0.36 mm | 0.32 mm |
| Two bucket links | 0.10 mm | 0.09 mm |
| 4 sliding fits: three cylinders with their rods, and the pin in the base | None | 0.003 to 0.02 mm |

All three real overlaps were found, with about the right size. The last row are false alarms: a 3D file
draws a round shaft with flat faces, and so its corners touch the hole.

### How are false alarms told apart?

The 3D file itself shows how rough it is: two neighboring flat faces of a curve meet at an angle, and from
this angle and their width follows how far the round shape is from them. Such an overlap is a flat triangle,
so on average it is at most half as thick as that distance. This gives the rule:

> A piece of an overlap is reported if it is on average thicker than **0.05 mm** and than **60% of the
> typical roughness** of the faces around it.

It was tested with 936 shafts in holes: diameters from 3 to 800 mm, thin and long, turned against each other,
converted as our STEP and FreeCAD workers do and once more with a coarser setting.

| Shaft against its hole | Tests | Reported |
| --- | --- | --- |
| Fits, with no or some play | 540 | None |
| 0.02 mm too thick (a press fit) | 36 | None |
| 0.4 mm too thick | 180 | 163 |
| 1 mm too thick | 180 | All |

The price: a press fit is not found, and neither is a thin overlap between large, coarsely drawn curves. The
17 missed ones of 0.4 mm all have 250 mm or more and the coarser setting. With the settings of our workers,
none was missed.

A first version compared the thickness with the length of the overlap. It failed for large holes in thin
plates, so it was dropped.

### How long does it take?

Plates with bolts, washers and nuts, every part touching its neighbors:

| Parts | Triangles | Pairs checked | Time | Memory of the calculation |
| --- | --- | --- | --- | --- |
| 26 (ASM-000004) | 13,000 | 28 | 0.1 s | Small |
| 2,114 | 1 million | 2,800 | 11 s | 0.07 GB |
| 2,114, with very fine curves | 4 million | 2,800 | 55 s | 0.14 GB |

In both large models it found exactly the 14 bolts that had been placed 1.5 mm too deep. Shapes are prepared
only when their turn comes and released afterwards; keeping them all took 3.4 GB. A repeated screw at the
same place in its hole is calculated once, if the 3D file stores it once.

### Which of your assemblies can be checked?

| Assembly | Result |
| --- | --- |
| ASM-000001 (FreeCAD) | 3 overlaps between 3 parts, 0.8 to 3.9 mm |
| ASM-000002 (FreeCAD) | 1 overlap between 2 parts, 0.8 mm |
| ASM-000003 (FreeCAD) | None |
| ASM-000004 (FreeCAD) | 3 overlaps, as above |
| ASM-000005 (SolidWorks), ASM-000008 (Creo) | Cannot be checked. Their 3D files are one single shape, so there are no parts to compare. They are among the 10 previews that should be generated again |

Whether the overlaps in ASM-000001 and ASM-000002 are real or belong to a test model is for you to say.
None of these assemblies is large. The rule and the times should be tried on a real one before the check
is relied on.

## On the screen

- **Clashes** in the toolbar of an assembly opens a panel and starts. It shows how far it is, and can be
  stopped. The model can be used meanwhile.
- The check takes the visible parts. **Check only the selected parts** compares these with all others, which
  is quicker in a large model. The panel then says so, and offers to check all parts again.
- The list has one row for each two items: "BOLT-9 and BASE-9, 3 places, up to 1.5 mm". The thickest come
  first. Opening a row lists the places.
- A click on a place shows only the two parts, see-through, with the overlap in red. **Back to the picture
  before** returns.
- **Write a note** starts a [note](model-notes.md) at the middle of the overlap, on the smaller of the two
  parts, with this picture and a first sentence: "Bolt-1 and Base overlap by 0.70 mm." This is how a clash
  gets to the person who solves it. The list waits until the note is saved or cancelled, so that the note
  gets the right picture. The red overlap itself is not part of the note.
- **Intended** (the check mark in a row) takes two items out of the list, for everybody and in later checks
  (decision 2). The panel says how many pairs are left out; **Show** lists them with who marked them, and
  takes a mark back. If a part is not linked to the parts list, or for people who may not mark, the pair is
  only left out until the model is closed.
- Below the list, the panel says what was not checked: parts that are not a closed shape, by name. It never
  says "no clashes" without that.
- An exploded model is checked as assembled. Hidden parts are left out, and the panel says how many.
- **Ask Modelryx** starts the check: "check for clashes", "check the bolts for clashes", "does the bolt overlap
  the cover?". Hidden parts that the question names are shown first. The result appears below the answer. The
  server and an AI provider do not get it, because the check runs in the browser.

## The rules

- Shapes of the same part are not compared, for example the bodies of a weldment. The parts repeated below a
  joint are left out.
- Parts that only touch, such as a washer on a plate, do not overlap.
- Each separate piece of an overlap is judged on its own, so that a real clash is not hidden by a thin
  sliding fit between the same two parts.
- The limit can be raised in the panel up to 2 mm, but not lowered below the rule above.
- Two flat faces that meet at less than 30° look like a coarse curve. A small overlap there can be missed.
- Threads are usually drawn as plain cylinders, so a screw overlaps its hole by some tenths of a millimeter.
  These are real overlaps of the shapes. **Intended** is made for them.

## How it is built

- The calculation runs in its own worker thread in the browser, so the page stays usable. The library is
  0.6 MB and is only loaded when the check starts. The content security policy already allows it.
- First, boxes around the parts are compared, which takes milliseconds. Only pairs whose boxes overlap are
  calculated.
- Nothing leaves the browser, except the marks.

For the marks, the table `clash_exceptions` (migration `0016`) holds the assembly item, the two component
items, who marked them and when. A mark belongs to the assembly item, not to a revision, so it stays when the
assembly changes. It is only for parts that are [linked](model-colors.md#linking-comes-first) to the parts
list, also inside subassemblies. The pair is stored once, whatever the order, and can be twice the same item.
There is no field for a reason; a note is the place for that.

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/revisions/{id}/clash-exceptions` | The marked pairs of the assembly that this revision belongs to, and `can_edit` |
| `POST /api/v1/revisions/{id}/clash-exceptions` | `{item_ids: [a, b]}` marks a pair as intended. A pair that is marked already stays as it is |
| `DELETE /api/v1/clash-exceptions/{id}` | Removes a mark |

Whoever can read the revision sees the marks, except those with an item that the caller cannot read.
Designers and reviewers can set and remove them, and each change is written to the audit log. Marks are
deleted with any of their three items.

## Order of work

1. The calculation, with tests against known overlaps, and the list with the picture of each place.
   **Done.**
2. Starting a note from a clash, and the choice to check only the selected parts. **Done.**
3. **Intended**: the table, the API and the list. **Done.**
4. "Check for clashes" and "does the bolt touch the cover?" in Ask Modelryx. **Done.**

Each step can be committed on its own. Step 1 is useful alone.

## Not included

- Press fits, threads and tolerances. They need exact shapes and the drawing.
- Moving parts, and checks over a range of motion.
- An automatic check for each new version, or a clash as an obstacle for a release.
- Exact results from the CAD system. The CAD workers could deliver them later in the same list.
