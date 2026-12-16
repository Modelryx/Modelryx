# 8. Administration

[User guide](README.md) · Previous: [Engineering changes](07-engineering-changes.md)

**Administration** is visible to administrators (and, for their own groups, to group
administrators). It has eight tabs: **Operations**, **Users**, **Organization**, **Projects**,
**Items**, **Numbering**, **Audit** and **AI feedback**.

## Operations

**Operations** shows the system health at a glance: system status, queue depth, active staging,
stored artifacts and free storage.

![Operations tab with system health and CAD servers](images/80-admin-operations.png)

### CAD servers

Under **CAD server availability**, each CAD server (worker) is listed with its address, CAD
system, availability, slots and the jobs it completed in the last 24 hours. Select a server to
see its details on the right: endpoint, last check, worker version, check duration and load.

- **Register server** adds an external CAD server (for example the FreeCAD worker) with its
  URL and CAD system. The API must hold the same worker key for that URL (see
  [FreeCAD worker](../../workers/freecad/README.md)).
- **Default worker** shows or edits the server configured through the environment
  (`MODELRYX_CAD_WORKER_URL`), used when no registration exists.
- **Refresh** and **Auto-refresh** update the list.
- Filter with **All**, **Online**, **Needs attention** and **Disabled**, or by CAD system.

## Users

**Users** lists every account with its roles, groups, status and last sign-in. Search by name,
or filter by role, status or group.

![Users tab with three users](images/81-admin-users.png)

### Add a user

1. Select **Add user**.
2. Enter the **Username** (used to sign in) and **Display name**.
3. Choose a **First membership**: the group and role the user starts with. Leave it on
   **None (reader)** for read-only access. More memberships are added under **Organization**.
4. Enter a **Temporary password** and give it to the user; they change it under **My account**.
5. Select **Create user**.

![Create user dialog](images/87-admin-add-user.png)

Select **Manage** on a user to change the display name, untick **Active** to deactivate the
account, **Reset password**, **Unlock account** after too many failed sign-ins, or
**Sign out all sessions**.

## Organization: groups and roles

Roles come only from group memberships. A user's permissions are the union of all their
memberships.

| Role | Allows |
| --- | --- |
| Reader | Browse, search, view and download |
| Designer | Create items, check in, edit revisions, request approval, engineering changes |
| Reviewer | Approve or reject revisions and change packages |
| Administrator | Everything in **Administration** |

![Organization tab with two groups](images/82-admin-organization.png)

1. Open **Create group** to add a group, optionally under a parent group, and tick the roles it
   offers.
2. Select a group to see its details: **Rename**, **Move**, **Activity**, description,
   **Roles offered** and whether the group is active.
3. Under **Members**, select **Add member**, choose the user and the role they hold in this
   group. A member can also be made a group administrator, who can then manage that group's
   members.

![Mechanical Engineering group details](images/88-admin-group.png)

Roles that members still use cannot be unticked. Deactivating a group removes the roles its
members hold through it.

## Projects

Projects restrict who can read items. Items in no project (**General**) are visible to all
signed-in users.

1. Open **Create project**, enter a key and name.
2. Select the project and add members: users or whole groups (subgroups count too).
3. Under **Item access**, enter an item number and tick the projects that may read it. Leave all
   unticked to make the item General.

**Duplicate files across projects** lists identical files that were checked in separately
because their creators could not see each other's items. An administrator can merge or dismiss
them.

![Projects tab](images/83-admin-projects.png)

## Items

**Items** lists every item regardless of project, with filters for item number and name
(regular expressions). Use it to find and maintain items; the **⋯** menu on a row holds the
administrative actions.

![Items tab](images/84-admin-items.png)

## Numbering

**Numbering** defines how new item numbers are generated, with separate patterns for parts and
assemblies. Use `{year}` and `{sequence}` (for example `{sequence:06d}` for six digits). The
**Next** value shows the number the next item will get.

- **Add template** creates another scheme; users pick it on the **New item** page.
- **Edit** changes a template or makes it the default.

![Numbering tab with the default template](images/85-admin-numbering.png)

## Audit

**Audit** shows the most recent events: approvals, releases, check-ins, revision copies,
engineering changes and system maintenance, with the entity and time. Search by action or
entity.

![Audit tab with recent events](images/86-admin-audit.png)

## AI feedback

**AI feedback** collects the ratings and corrections users give to Ask Modelryx and engineering
search answers, so you can improve the AI configuration. See
[AI feedback](../ai/feedback.md).
