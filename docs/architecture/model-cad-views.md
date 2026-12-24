# Views from the CAD file

**Status:** proposed. Nothing is built yet.

A designer who puts [dimensions and tolerances](model-pmi.md) on a 3D model also saves views for them: one shows
the holes from the front, another the datums from below, a third a cut through the bore. Each view shows only its
own annotations. A part with 90 annotations is readable that way; all 90 at once are not.

STEP AP242 files contain these views. This document proposes to show them in the 3D preview, next to the
[saved views](model-views.md) that people make in Modelryx.

## Decisions to agree on

| Question | Proposal | Not chosen |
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
| Is the direction right? | In 14 files, each camera looks at its annotations from the side from which they can be read. In the other 3, some annotations seem to face away from the camera (all views of FTC-09, one view of CTC-02 and of STC-10). There, Modelryx probably reads the wrong side of the annotation, which would already affect the preview today. To be checked in step 2 |
| Is the model upright? | Not always in our sense: in 10 files, a view stands on its head or on its side. What is up is always one of the axes X, Y or Z, in either direction, within about 4 degrees |
| Is the size right? | No. It ranges from a tenth of the model to 18 times its size |
| Are there cuts? | In one file: one view with one plane across X |
| Are there duplicates? | In two files the last picture on the screen is saved as a copy, such as "MBD_A(Work)" |
| Are parts hidden in a view? | Not seen. All of these files are single parts |
| Inventor | The three files have no views. No view was saved in them, so this has to be tried |

The views also explain why some files hide so much. In 8 files the CAD system marks annotations as hidden, in
one 78 of 94, because it shows only those of the view that was open last. Today the user has to tick "Also show 78
that are hidden" and then sees everything at once.

## What the user sees

- **Views** in the toolbar has the group **From the CAD file** above the shared and own views. A row has the name
  from the file and the number of annotations: "MBD_B · 28".
- A click turns the model, applies the cut, switches PMI on, and shows only the annotations of this view, also those
  that the CAD system hides at first. The PMI panel lists the same ones, with **Show all**, as it does after a
  question to Ask Modelryx.
- The PMI panel has a choice at the top, **All** or one of these views, if the file has any. It is where somebody
  who reads tolerances is already.
- As with other views, the name is shown above the model. When the user turns it, it says "changed" and offers
  **Reset**.
- **Copy link** opens this view of this version for everybody who can read the revision.
- **Save this view** makes a saved view of one's own from it, for example with a part selected. It remembers which
  view of the CAD file it came from, and so which annotations are shown. The same is true of views in approval
  requests.
- In the exploded view, annotations are hidden, as today.

**On another version** a view is found by its name. If the new version has none of that name, the camera and the cut
are still applied, all annotations are shown, and a message says so.

## How it would be built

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
- Views without annotations and copies of another view are left out. Two views with the same name get a number.
- At most 200 views. A view that cannot be read does not cost the others.
- In an assembly only its own views count, as for annotations.

**Server.** The list is checked and stored with the metadata. `GET /api/v1/revisions/{id}/preview/pmi` also returns
`views`. The state of a saved view gets two additions: the four new directions for what is up, and `cadView` with
the name of a view. No new table or migration is needed.

**Viewer and page.** The viewer learns to turn the model with X, or the negative axes, up. The page uses what
exists: the section, the choice of annotations from Ask Modelryx, and the list of views.

Files without views are not affected. Existing models need a new preview to get theirs.

## Order of work

1. **Trial with Inventor**: which of its views get into the AP242 file, and what has to be set. If they are not
   exported, check whether the Inventor worker can read them itself. Needs Inventor on this computer.
2. **STEP worker**: the list `pmi_views`, tested with the NIST files, and the side from which the annotations of the
   3 files above are read.
3. **Preview**: the group in **Views**, the choice in the PMI panel, and links.
4. **Saved views and approval requests** that remember a view of the CAD file.
5. **Ask Modelryx**: "show view MBD_B", "which tolerances are in view MBD_B?".

Steps 2 and 3 are useful without step 1, for STEP files that people upload.

## Not included

- Parts that are hidden, or have another color or position, in one view only. None of the files has this; assemblies
  should be looked at again when there are examples.
- Cuts with several planes, or with a plane that is not across an axis.
- Views from the older AP203 files. Modelryx reads no annotations from them, so the views would be empty.
- Changing views or writing them back to the CAD file.
- Small pictures in the list, as for saved views.
