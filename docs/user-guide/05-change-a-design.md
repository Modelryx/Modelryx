# 5. Change a design

[User guide](README.md) · Previous: [Work with a revision](04-revision-workspace.md) · Next: [Review and release](06-review-and-release.md)

There are two ways to change a design:

- **Edit the working revision** when the revision is not released yet. Your change becomes a new
  *version* of the same revision.
- **Create a new revision** (B, C, …) when the current revision is released or you want to keep
  it as it is.

## Edit a working revision

1. Open the revision and select **More** › **Edit revision**.
2. Modelryx checks the revision out to you, so nobody else can change it at the same time. The
   **Edit Item Revision** panel opens.
3. Under **Staged content**, each file shows whether it is **Retained**, a **New version**, or
   **Linked from Item**.
4. Add your changes:
   - **Add CAD file** replaces or adds a file from your computer.
   - **Import CAD package** opens an updated root document through the Local CAD Agent, so the
     references are analyzed again.
   - For an assembly, **Assembly structure** lets you check out sub-components that you change too.
5. Select **Review changes**. Modelryx lists what will change, including new, removed and changed
   references, and blocks the commit while something needs a decision.
6. Commit. A new version is created, and the previews and properties are regenerated.
7. Select **Cancel** instead to release the checkout without changes.

![Edit Item Revision panel with staged content](images/51-edit-revision.png)

Only working revisions can be checked out. A part checked out by another user shows who has it.

## Create a new revision

1. Open the item page (select the item number in the breadcrumb).
2. Select **Create revision**.
3. Choose the **Source revision** and confirm the **New revision code** (Modelryx suggests the next
   letter or number).
4. Select **Copy revision** to start from the same files, and confirm. Or select **Upload new
   files** to check in new CAD files as the new revision, using the same steps as
   [Create a new item](03-new-item.md).

![Create revision with source revision A and new code B](images/39-create-revision.png)

The new revision starts as **Working**. Edit it as described above, then
[request approval](06-review-and-release.md).

## Workspace: your checkouts and tasks

**Workspace** collects your own work in progress:

- **Checked out**: revisions you have checked out, with when the checkout expires. Select
  **Edit** to continue, or open the revision to finish or cancel.
- **Tasks**, **In progress**, **Failed**, **Archived**, **All tasks**: your uploads and
  processing tasks, with progress and the next action (**Open revision**, **Continue**).

![Workspace with one checked-out part](images/60-workspace.png)

## Processing: uploads and conversions

**Processing** shows every upload, commit, conversion, metadata and preview job you can see.
Filter by **Status** (**Ongoing** by default), select a stage on the left to see its files on the
right, and use **Resume upload** for an interrupted upload.

![Processing page with an edit stage](images/61-processing.png)

If a job fails, open it to read the message. **More** › **Generate metadata & preview** on the
revision runs processing again once the cause is fixed.
