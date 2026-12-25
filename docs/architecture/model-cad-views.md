# Views from the CAD file

**Status:** all steps of the [order of work](#order-of-work) are done: the views are read, stored and shown in the 3D
preview, saved views remember them, and Ask Modelryx opens them and says what is in them.

A designer who puts [dimensions and tolerances](model-pmi.md) on a 3D model also saves views for them: one shows
the holes from the front, another the datums from below, a third a cut through the bore. Each view shows only its
own annotations. A part with 90 annotations is readable that way; all 90 at once are not.

STEP AP242 files contain these views. This document proposes to show them in the 3D preview, next to the
[saved views](model-views.md) that people make in Modelryx.

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. Where do they appear? | In the list of **Views**, as a group of their own, **From the CAD file**. They come with each version of the file and cannot be changed in Modelryx | They are copied to the saved views at check-in. Then every new version leaves old copies behind, and it is unclear who may rename or delete them |
| 2. Which ones? | Only views with annotations | All views. Most files also have Front, Top, Isometric and so on, which the **View** menu has already. One file has 23 views, of which 4 are useful |
| 3. What does a view set? | The direction, what is up, the cut, and which annotations are shown. Modelryx chooses the size, so that all of them are in the picture | The size from the file as well. It cannot be trusted, see below |

## What the files contain

The 17 AP242 test files from NIST were checked, which come from different CAD systems, and three files from
Inventor 2027.

| Question | Result |
| --- | --- |
| Do the files have views? | All 17 NIST files have 1 to 23 of them. In 14 files, more than one view has annotations, up to 5 |
| Are all annotations in a view? | Nearly all that have a picture, 2 to 32 for each view. One can be in several views |
| Is the direction right? | In nearly all views, the camera looks at the annotations from the side from which they can be read. One camera, in STC-10, is behind them. A few single annotations are placed so that they cannot be read in their view |
| Is the side right from which an annotation is read? | In FTC-09, no: the planes of most annotations point to the wrong side. Modelryx showed their text mirrored |
| Is the model upright? | Not always in our sense: in 10 files, a view stands on its head or on its side. What is up is always one of the axes X, Y or Z, in either direction, within about 4 degrees |
| Is the size right? | No. It ranges from a tenth of the model to 18 times its size |
| Are there cuts? | In one file: one view with one plane across X |
| Are there duplicates? | In two files the last picture on the screen is saved as a copy, such as "MBD_A(Work)" |
| Are parts hidden in a view? | Not in these files, which are single parts. In the Inventor assembly below, yes |
| Inventor | The three files have no views, because none was published in them. See the next section |

The views also explain why some files hide so much. In 8 files the CAD system marks annotations as hidden, in
one 78 of 94, because it shows only those of the view that was open last. Today the user has to tick "Also show 78
that are hidden" and then sees everything at once.

## The trial with Inventor

A part and an assembly were given views in Inventor 2027.1, and exported in the way the Inventor worker does it.

| Question | Result |
| --- | --- |
| Do its views get into the file? | Yes, with name, direction and their own annotations, if **Publish** is on for the view in Inventor. A view that is not published stays out. The worker only has to pass on the list of views |
| Is the direction right? | Yes, for a view from a corner, from below and from the side |
| Does the cut get into the file? | **No.** The view is there, but without its cut. The Inventor worker reads it from Inventor itself |
| Are parts that a view hides in the file? | Yes, for an assembly, tied to that one view. The normal preview still shows all parts, as it should |
| Is there something extra? | As soon as one view is published, the view "[Primary]" is written too. It has all annotations, and its direction depends on how the file was opened |

The trial also found an error in the STEP worker. In a file with views, a datum can have two pictures: its own label,
and the frame of a tolerance next to it. The worker took the first one, so the datum had the wrong picture, and its
label was a nameless "other symbol". Now it takes the one that stands for nothing else.

## What the user sees

- **Views** in the toolbar has the group **From the CAD file** above the shared and own views. A row has the name
  from the file and the number of annotations: "MBD_B · 28".
- A click turns the model, applies the cut, switches PMI on, and shows only the annotations of this view, also those
  that the CAD system hides at first. The PMI panel lists the same ones, with **Show all**, as it does after a
  question to Ask Modelryx.
- A view of an assembly shows all parts except those that it hides in the CAD system. The list says how many: "2 parts
  hidden". **Show all** in the toolbar brings them back.
- The PMI panel has a choice at the top, **All** or one of these views, if the file has any. It is where somebody
  who reads tolerances is already.
- As with other views, the name is shown above the model. When the user turns it, it says "changed" and offers
  **Reset**.
- **Copy link** opens this view of this version for everybody who can read the revision.
- **Save this view** makes a saved view of one's own from it, for example with a part selected. It remembers which view
  of the CAD file it came from, and so which annotations are shown. The same is true of the views in approval requests
  and of the picture of a note. On a version that has no view of that name, the usual annotations are shown, and a
  message says so.
- Ask Modelryx understands "show view MBD_B", "which tolerances are in view MBD_B?" and "which views does the CAD file
  have?". See [viewer control](../ai/viewer-control.md#views-from-the-cad-file).
- In the exploded view, annotations are hidden, as today.

The address of the page has the name of the open view (`cadView`), so it is found on another version too. If that
version has none of that name, a message says so.

## How it is built

**STEP worker.** `step_annotations.py` already reads the text of the file. It also reads each drawing model with a
camera (`DRAUGHTING_MODEL`, `CAMERA_MODEL_D3`) and writes a list `pmi_views` to the metadata, next to `pmi`. An
example of a view with a cut:

```json
{
  "stable_id": "view-21132",
  "name": "MBD_B",
  "direction": [0.57, 0.57, 0.59],
  "up": "y",
  "section": {"axis": "x", "position_mm": 0, "removed": "above"},
  "annotations": ["pmi-18373", "pmi-18405"]
}
```

- `direction` points from the model to the reader. `up` is one of `x`, `-x`, `y`, `-y`, `z` and `-z`.
- `section` is only there for a cut with one plane across an axis, which is what the viewer can show. For
  other cuts the view is shown uncut, and the metadata has a warning.
- `hidden_parts` is only there if a view of an assembly hides parts, with the ID of each in the 3D preview and its names
  from the top down: `{"id": "step-root/1/2", "path": ["Frame:1", "Pin:2"]}`. A part whose name is not unique next to
  its neighbors is left out, with a warning, because the wrong part could be hidden. Hidden bodies of a part stay
  visible.
- If a camera is behind all its annotations, the view is turned round.
- Views without annotations and copies of another view, such as "MBD_A(Work)", are left out, and so is "[Primary]" of Inventor if there are
  others. Two views with the same name get a number.
- At most 200 views. A view that cannot be read does not cost the others.
- In an assembly only its own annotations count, and so only views that show some of them.

The side from which annotations are read is corrected if most of a file has the same contradiction: the text runs to the
right in its view, but upside down and as seen from behind. Single ones are left as they are, because designers do place
some like that. A plane that does not contain the letters of its annotation is ignored; the annotation can then be seen
from every side.

**Server.** The list is checked and stored with the metadata ([contract](partmetadata-v1.md)). `GET
/api/v1/revisions/{id}/preview/pmi` also returns `views`. An older server refuses metadata with the list, so it has to be
updated before or together with the workers. The state of a [saved view](model-views.md) has two additions: four new
directions for what is up, and `cadView` with the name of a view, which needs `pmi`. The name is kept and not the
annotations, because these get new IDs with every version. No new table or migration is needed.

**Inventor worker.** It takes the list over from the STEP worker, like the annotations. The hidden parts get their IDs in
the preview of Inventor. The cuts are not in the file, so the worker asks Inventor for them
(`GetSectionViewInfo`), and adds them by the names of the views. Inventor keeps the side that the normal of the plane
points to. A half section across an axis is shown; quarter and three quarter sections and other planes are not, and the
metadata has a warning.

**Viewer and page.** The viewer can turn the model with any axis up, in both directions (`viewer/upAxis.ts`).
`showAnnotationView` sets the direction and the cut; the size follows when the pictures of the annotations are loaded.
`pages/useCadViews.ts` keeps the open view. The page otherwise uses what was there: the section, the choice of
annotations from Ask Modelryx, and the list of views.

Files without views are not affected. Existing models need a new preview to get theirs.

## Order of work

1. **Trial with Inventor. Done.** Its published views are in the AP242 file.
2. **STEP worker: the list `pmi_views`. Done**, with the server that stores it and the Inventor worker that passes it on.
   Also the right picture for a datum, and the right side of the annotations in FTC-09.
3. **Preview: the group in Views, the choice in the PMI panel, and links. Done.**
4. **Saved views and approval requests** that remember a view of the CAD file. **Done**, also for notes.
5. **Ask Modelryx**: "show view MBD_B", "which tolerances are in view MBD_B?". **Done.**
6. **Parts that a view of an assembly hides. Done** for files that are written like those of Inventor. **The cut of an
   Inventor view. Done.** Both were checked with files from Inventor 2027, also for a part in a subassembly.

## Not included

- Parts that have another color or position in one view only.
- Cuts with several planes, or with a plane that is not across an axis.
- Views from the older AP203 files. Modelryx reads no annotations from them, so the views would be empty.
- Changing views or writing them back to the CAD file.
- Small pictures in the list, as for saved views.
