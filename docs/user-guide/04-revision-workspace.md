# 4. Work with a revision

[User guide](README.md) · Previous: [Create a new item](03-new-item.md) · Next: [Change a design](05-change-a-design.md)

Open a revision from the Library (double-click a row, or **Open revision** in the inspector). The
revision workspace is where you look at everything Modelryx knows about one revision.

## The header

![Revision overview for Motor mount, revision A](images/30-revision-overview.png)

- **Breadcrumb**: Library / item number / revision. Select the item number to open the
  [item page](#the-item-page).
- **Revision** and **Version** pickers switch to another revision, or to an earlier content
  version of this revision.
- **Status chips**:
  - lifecycle: **Working**, **Released** and so on;
  - processing: **Ready**, **Ready with warnings**, **Processing** or **Failed**;
  - checkout: **Available**, or who has it checked out;
  - review: **No review requested**, a pending request, or the approval result.
- **Compare**, **More** and a primary action button. The primary action depends on the state:
  **Request approval** for a working revision, **Release revision** once approved.

The **More** menu holds the other actions you are allowed to take:

![More menu with Edit revision, Generate metadata & preview and Release revision](images/37-revision-more-menu.png)

- **Edit revision** checks the revision out and opens the editor (see
  [Change a design](05-change-a-design.md)).
- **Generate metadata & preview** reruns processing, for example after a CAD server update.
- **Release revision** is a controlled lifecycle step (see [Review and release](06-review-and-release.md)).

## Overview

The **Overview** tab shows the current 3D representation, the key **Details** (item number, type,
CAD system, native format, created date, description), **Key properties** and **Recent activity**.
The buttons under the preview jump to **BOM**, **Where used**, **Files** and **Versions**.

## Model: the 3D viewer

Select **Model** (or **Open preview**).

![Model tab with structure tree, 3D view and component details](images/31-revision-model.png)

1. **Rotate** by dragging, **zoom** with the mouse wheel, and use **Fit all** to frame the model.
2. The **Structure** tree on the left lists every component. Filter it with **Find component**,
   double-click an entry to fit it, and use the eye icons to hide or show components.
3. Select geometry or a tree entry to see its details on the right. `Ctrl`-click (or `Cmd`-click)
   adds to the selection.
4. The toolbar has **View** presets, the shading mode, **Isolate**, **Show all** and **Measure**.
5. The bottom panel shows **BOM**, **Occurrences**, **Validation** (ambiguous or missing links),
   **Where used** and **History** for the open revision.
6. Drag the panel dividers to resize them; double-click a divider to restore it. The full-screen
   button keeps the revision and version visible.

## Properties

**Properties** shows the metadata extracted from the CAD file: identity, geometry (overall size,
volume, surface area, solids, faces, edges), features and assembly information. If extraction was
partial, **Extraction warnings** explains why.

![Properties tab with identity and geometry](images/32-revision-properties.png)

## Files

**Files** lists the CAD files (**Artifacts**) and other documents (**Attachments**) of this
revision, with their role, state and size.

- Select **Download** on a row for a single file.
- Choose a **CAD package version** and select **Download all CAD files** for a ZIP that opens
  directly in the CAD system, with child revisions pinned as they were when you requested it.

![Files tab with the four FreeCAD documents](images/33-revision-files.png)

## Structure

**Structure** shows the bill of materials of an assembly.

- **BOM** › **Hierarchy** expands one assembly level at a time. **Direct components** lists only
  the first level. Search with **Occurrence, item or revision**.
- **Relationships** shows **Where used** (parent assemblies), **References** and **Referenced by**.
- **BOM intelligence** analyzes the BOM of this revision.
- **Open model** jumps to the same components in the 3D viewer.

![Structure tab with the Motor mount bill of materials](images/34-revision-structure.png)

## Activity

**Activity** has three views:

- **Processing**: every upload, conversion and metadata job for this revision, with per-file
  results. Select a job to see its files and messages.
- **Versions**: the immutable content snapshots. Each check-in creates a new version; the
  revision's lifecycle applies to the current one.
- **History**: who did what and when.

![Activity › Processing for Motor mount](images/35-revision-activity.png)

![Activity › Versions](images/36-revision-versions.png)

## Compare

Select **Compare** to review only the engineering information that changed between two
revisions. Choose the **From revision** and **To revision**, then select **Compare**. The
**Versions** view compares content versions of the same revision.

## The item page

Select the item number in the breadcrumb to open the item page. It holds what does not change
between revisions: item number, name, type, status and description, plus **Revisions**,
**Item attachments** and **History** tabs.

![Item page for Motor mount](images/38-item-overview.png)

- **Edit item** changes the name, category and description.
- **Create revision** starts a new revision (see [Change a design](05-change-a-design.md#create-a-new-revision)).
- **Open revision** picks a revision to open.
