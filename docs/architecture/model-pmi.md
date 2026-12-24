# Dimensions and tolerances on the 3D model (PMI)

**Status:** built, except for Solid Edge and NX in step 4 of the [order of work](#order-of-work). The annotations
of uploaded STEP AP242 files and of Inventor models are read, stored and shown in the 3D preview, and Ask Modelryx
answers questions about them.

Some companies no longer make a drawing for every part. The dimensions, tolerances, datums and notes are
placed on the 3D model instead. This is called PMI (product and manufacturing information), or model-based
definition. This document describes how Modelryx reads PMI, shows and lists it in the 3D preview, and
answers questions about it.

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. What is drawn on the model? | The picture that the CAD system made: the same frames, leaders and places as the designer sees. Where a file has no usable picture, a simple label with the values | Always our own labels. They look the same for every CAD system and always face the user, but dimension lines and the designer's arrangement are lost |
| 2. Where does it come from? | STEP AP242 files, read by the STEP worker. One reader serves every CAD system that can write AP242, and STEP files that people upload | Each CAD worker reads PMI from its own CAD system. NX and Solid Edge do that already, but without places on the model, and it would have to be built and tested four times |
| 3. What is shown in an assembly? | Only the PMI of the assembly itself. The PMI of a part is shown when the part is opened | Also that of all parts. A few parts with 50 annotations each already hide the model |

## What was tried

Three STEP files from **Inventor 2027**: a part in mm, the same part in inches, and an assembly with two of them. They
were made for this trial, so every value was known: 100 ± 0.2, 20 as a basic dimension, a hole Ø 12 H7, a boss
Ø 20 +0.05/+0.02, three datums, position, perpendicularity, flatness, two notes and a surface finish symbol.

17 AP242 [test files from NIST](https://www.nist.gov/el/systems-integration-division-73400/mbe-pmi-validation-and-conformance-testing-project),
the US standards institute, made with different CAD systems. One of them has pictures only, without values.

They were read in two ways: with OpenCASCADE 8.0.1, the STEP library in the STEP worker, and with a small
reader that takes the annotations directly from the text of the file.

| | STEP library | Directly from the file |
| --- | --- | --- |
| Inventor: values and types | All right, except the next three rows | All right |
| Inventor: Ø 20 +0.05/+0.02 | Reads +0.05/−0.02: **the sign is lost** | Right |
| Inventor: words of the two notes | Missing | Right |
| Inventor: the dimension of the assembly | Missing | Right, with its picture |
| NIST: tolerances with a picture | 232 of 328; three files have none | Every annotation has its picture, also in those three files |
| NIST: words of general notes | Missing | In 12 of 17 files |
| Size of the pictures | 25.4 times too small in one inch file | Right in all files |
| Time | Up to 4 s, two files 7 s and 13 s | Less than 3 s for each file, 1 s for most |

A wrong sign is worse than a missing value, because nobody notices it. So the annotations are read **directly from
the file**. The library still makes the shape, as today.

Both have to meet at the faces, to highlight what an annotation applies to. This works: in all 19 files with exact
shapes, every face in the file was found in the shape, 3,870 in total. As a check, the faces of dimensions
with a diameter were measured: for example, those of Ø 35 are cylinders of 35 mm.

For two NIST files the pictures were drawn over the edges of the model. Frames, symbols and leaders are in the right
places. CAD systems draw letters as lines or as filled shapes; the viewer has to draw both.

### What needs care

- **Units.** Values are kept as they are in the file, with its unit: 0.2375 in must not become 6.0325 mm.
- **Placed pictures.** About half of the files store a picture together with a placement
  (`REPOSITIONED_TESSELLATED_ITEM`). It has to be applied, also in inches. The library fails here for one file. A
  picture that lies more than 5 times the size of the model away from it is left out.
- **General notes that belong to the screen.** Inventor shows them in a corner of the window. In the file they lie
  about 3 times the size of the model away from it, all other annotations of the test files closer than 0.7 times.
  From 1.5 times on, a note is only in the list, not in the model.
- **Annotations without values**, such as surface finish and weld symbols: only their picture can be shown.
- **Hidden annotations.** A file can mark annotations as invisible. They are in the list, but not shown at first.
- **Files with errors.** NIST says that its files may contain some, and real files will too. One bad annotation
  must not cost the others.

## What each CAD system can deliver

| Source | Today | What is needed |
| --- | --- | --- |
| STEP file, uploaded | Works for AP242 files | Nothing |
| Inventor | Works for parts, and for assemblies with Inventor 2026 or later | An updated Inventor worker |
| Solid Edge | The worker reads the values of PMI from Solid Edge, without places | To check: whether the installed version writes PMI to AP242 |
| NX | The worker reads values, tolerance frames and datums, without places. It has not been tested with a real NX | To check: AP242 export with PMI |
| FreeCAD, AutoCAD | No PMI in the 3D model | Nothing to show |

## What the user sees

- **PMI** in the toolbar of the preview, only if the model has some. It is off when the model opens; a
  [saved view](model-views.md) remembers it.
- The annotations appear at their places, and the model is zoomed so that all are in the picture. Those that
  are seen from behind or from the side are hidden, because nobody can read them; they appear when the model is
  turned. What the model covers is drawn faintly.
- A panel lists them in groups: dimensions, geometric tolerances, datums, notes, other symbols. A row says for
  example "Ø 35 0 / −0.2 mm" or "Position Ø 0.75 mm A B C". A field finds them by value, kind, text, or the
  name in the CAD system.
- A click on a row turns the model so that the annotation can be read, and marks it and the faces that it
  applies to. A click on an annotation in the model marks its row; if several share a picture, the next click
  goes on to the next one.
- Annotations that the CAD system hides at first are in the list with the word "hidden". A box shows them too.
- In an assembly, only its own annotations are shown. The file of an assembly also contains those of its parts, so
  they have to be told apart; in the file, each belongs to one or the other.
- An annotation without a picture gets a label at its faces when it is chosen in the list.
- Ask Modelryx answers "which tolerances are on this part?" and "is there a 12 mm dimension?". "Show the position
  tolerances" also shows only these on the model and in the panel, until **Show all** is pressed. See
  [viewer control](../ai/viewer-control.md#dimensions-and-tolerances).
- In the exploded view, annotations are hidden, because they belong to the assembled state. The panel says so.

Values are shown as the file has them: in its unit and with its number of decimals. If these would make a value
wrong by more than 2%, more are shown: 0.05 mm is 0.002 in, not 0.00. Modelryx does not judge whether a tolerance
is met or makes sense.

## How it is built

In the STEP worker, `converter/step_text.py` reads the text of a STEP file, `step_annotations.py` finds the
annotations in it, and `annotation_glb.py` writes their pictures. No new library is needed. A file without annotations is recognized at once and costs no time. It delivers two things:

1. **Values** in the optional list `pmi` of
   [PartMetadata](partmetadata-v1.md#133-dimensions-and-tolerances-on-the-model). The server can search and compare
   it, and Ask Modelryx can answer from it, without opening a 3D file.
2. **Pictures** in a second file `pmi.glb`, next to `model.glb`. It has one node for each picture, with its
   lines, its filled letters and the direction from which it can be read, and one node for the faces that each
   annotation applies to. It is loaded only when the
   user turns PMI on, so other models do not get larger or slower. `model.glb` stays as it is.

The preview asks for the values with `GET /api/v1/revisions/{id}/preview/pmi`, which answers with
`{annotations, pictures}`, and for `pmi.glb` with `GET /api/v1/revisions/{id}/preview/pmi/model`. Both take
`snapshot_id` for an older version, and need read access to the revision. `front/src/viewer/annotations.ts` draws
the pictures, `front/src/pages/ModelPmi.tsx` is the panel, and `pmiText.ts` writes the values.
For the answers of Ask Modelryx, `services/model_annotations.py` on the server writes them in the same way and knows
the words for their kinds. The answers come from the stored list `pmi` (`assistant/drawing_questions.py`).

If an annotation cannot be read, the others are kept and the metadata has a warning. If reading fails as a whole,
the preview is made without PMI and the log of the worker says why. PMI must never be the
reason that a model has no preview.

A CAD worker offers the output role `pmi` ([worker contract](../../worker-sdk/README.md#generic-output-roles)).
Modelryx then asks for it with each model. The **Inventor** worker writes a model with annotations once more, as
STEP AP242, lets the STEP worker read it, and takes over the list `pmi` and `pmi.glb`. The preview comes from the
same files as before, because Inventor's AP242 also contains hidden construction surfaces.
If the annotations fail, the job is published without them and with a warning. Older versions of Modelryx, the
Inventor worker and the STEP worker can be combined with newer ones; there are only no annotations then.

In the preview of an uploaded file, the STEP worker leaves out construction surfaces and lines that the file marks as
hidden. If an annotation applies to such a surface, the surface is still marked when the annotation is chosen.

The IDs are only valid for one version of a model, since CAD systems number annotations anew in each export.
A comparison of revisions therefore has to match annotations by type, faces and value.

## Order of work

1. **Trial with Inventor** and with the NIST files. **Done.** It led to reading the annotations directly.
2. **STEP worker**: the list `pmi` and `pmi.glb`, with tests on the Inventor files from the trial and on NIST
   files. The server checks and stores both. **Done.** For two NIST files the values were compared with their pictures.
3. **Preview**: the toolbar button, the pictures, the list, and the highlighted faces. **Done.**
4. **CAD workers**: Inventor, for parts and, from 2026, assemblies. **Done.** Then Solid Edge and NX if their
   exports contain PMI.
5. **Ask Modelryx**: "which tolerances are on this part?", "show the position tolerances". **Done.** Drawing
   questions have PMI as a second source.

## Not included at first

- Highlighting the faces of a dimension that belongs to an assembly. They lie on its parts.
- The CAD system's own saved views as views in Modelryx. All 17 NIST files have some. They are the next step:
  see [views from the CAD file](model-cad-views.md).
- Differences in PMI between two revisions.
- Creating or changing PMI in Modelryx.
- Checking measurements against tolerances, or inspection plans.
- PMI from JT or 3D PDF files.
