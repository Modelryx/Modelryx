# 3. Create a new item from CAD files

[User guide](README.md) · Previous: [Find items](02-find-items.md) · Next: [Work with a revision](04-revision-workspace.md)

You need the **designer** role. Modelryx reads the CAD files on your computer, finds every file
the root document references, and uploads them together so that an assembly arrives complete.

## Before you start

**Open CAD File** works through two programs on your own computer:

- the **Local CAD Agent**, which opens the file dialog and packages the files, and
- a **preprocessor** for your CAD system (for example the FreeCAD preprocessor), which resolves
  references.

An administrator must also register a CAD server for that CAD system (see
[Administration](08-administration.md#cad-servers)). Installation steps are in
[Enable Open CAD File for FreeCAD](../../DEVELOPMENT.md#enable-open-cad-file-for-freecad) and the
[Local CAD Agent guide](../../local_cad_agent/README.md). If the agent is missing, the page tells
you so when you select **Open CAD File**.

## Step 1: choose the project and numbering

1. Select **New item** in the sidebar (or **New item** on the Library page).
2. Under **Project**, keep **General (everyone can read)** or choose a project to restrict the
   new items to its members.
3. Under **Item-number template**, keep the default or choose another numbering scheme.

![New Item page before a file is selected](images/10-new-item.png)

## Step 2: open the root CAD file

1. Select **Open CAD File**.
2. In the desktop dialog, choose the CAD system if asked, then select the **root** document: the
   top assembly, or the part itself. In this example: `MotorMount.FCStd`.
3. Wait while the page shows *Analyzing references…*. Large assemblies can take a few minutes.

When the analysis finishes, a green message confirms how many files were packaged and that the
package reopened in isolation. The counters show **Total files**, **Duplicates**,
**Ready to upload** and **Completed**.

![Assembly references resolved: four files packaged](images/11-new-item-analyzed.png)

If a referenced file is missing, the page lists it and nothing is uploaded. Fix the reference in
the CAD system and open the file again.

## Step 3: review the files and fill in item details

The **Assembly contents** list shows every file with its proposed item number and status.

1. Check **Main assembly file**. It must be the top-level document.
2. Select each row and fill in the details on the right:
   - **Item Number** is proposed from the template; change it only if your process requires it.
   - **Item Name**, **Description** and **Category**.
   - **Revision** is usually **A** for a new item.
3. If Modelryx finds an existing item with identical content, the file counts as a **duplicate**
   and you can reuse the existing item instead of creating a new one.
4. Select **Remove** to leave a supporting file out of the upload.

![Assembly contents with item details for Motor mount](images/12-new-item-properties.png)

**Validate staging** runs the server checks (file verification, metadata, geometry, duplicates)
on the staged files and lists findings. **Propose AI validation** asks the AI for a review when
an AI gateway is configured. Both are optional; the server always validates on commit.

## Step 4: commit

1. Select **Commit Assembly** (or **Commit New Item** for a single part).
2. The files upload, and the page confirms: *Assembly upload complete. Validation and publication
   are running in the background.*
3. Select **Monitor stage** to follow processing, or open the Library. The new items appear
   immediately; the 3D preview and properties appear once processing finishes, usually within a
   minute.

![Upload complete message with four completed files](images/14-new-item-committed.png)

If an upload is interrupted, open **Processing**, select the stage and choose **Resume upload**.
Select the same file or folder; files already verified are not sent again.
