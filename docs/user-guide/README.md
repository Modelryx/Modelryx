# Modelryx user guide

This guide walks through the Modelryx web app (`front/`) step by step, from signing in to
releasing a revision. Every page has screenshots taken from a running Modelryx installation
with a FreeCAD worker and the Local CAD Agent.

The examples follow one small project: a **Motor mount** assembly made of a base plate, a drive
shaft and two mounting brackets. Three people use it:

| User | Role | What they do in this guide |
| --- | --- | --- |
| Alex Chen | Designer | Checks in CAD files, edits revisions, requests approval, opens engineering changes |
| Sam Rivera | Reviewer | Reviews and approves revisions |
| Modelryx Administrator | Administrator | Manages users, groups, projects and CAD servers |

What you can see and do depends on your roles. A reader can browse and search; a designer can
also create and change items; a reviewer can also approve revisions; an administrator can open
**Administration**.

## Chapters

1. [Getting started](01-getting-started.md): sign in, find your way around, Home, themes
2. [Find items](02-find-items.md): Library, filters, the inspector, engineering search, Recent and Favorites
3. [Create a new item from CAD files](03-new-item.md): Open CAD File, review references, commit
4. [Work with a revision](04-revision-workspace.md): overview, 3D model, properties, files, BOM, activity
5. [Change a design](05-change-a-design.md): edit a revision, create a new revision, Workspace and Processing
6. [Review and release](06-review-and-release.md): request approval, review, approve, release
7. [Engineering changes](07-engineering-changes.md): plan a change across affected revisions
8. [Administration](08-administration.md): CAD servers, users, groups, projects, numbering, audit

For questions in plain language about your data, see the [Ask Modelryx user guide](../ai/user-guide.md).
To install and run Modelryx, see [DEVELOPMENT.md](../../DEVELOPMENT.md) and the
[front-end README](../../front/README.md).

## Keyboard shortcuts

| Key | Where | Action |
| --- | --- | --- |
| `/` | Any page | Focus the search box in the top bar |
| `Ctrl+K` (`Cmd+K` on a Mac) | Any page | Open Ask Modelryx |
| `Space` | Library | Inspect the selected row |
| `Enter` or double-click | Library | Open the selected item's revision |
| `Shift+F10` | Any table | Open the row's action menu |
| `Esc` | Dialogs and menus | Close |
