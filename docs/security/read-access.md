# Read access: projects and drafts

Modelryx decides who can read an item with two rules, applied together on every read path.

1. **Project restriction.** An item can be restricted to zero or more projects.
   - An item with no projects is **General**: every signed-in user can read it.
   - An item restricted to one or more projects is readable by members of *any* of them.
   - Administrators can read every item.
2. **Revision state.** Revisions that are `READY` or `READY_WITH_WARNINGS` are readable by
   anyone who can read the item. Drafts and revisions still processing are visible only to the
   item's creator and to administrators. Membership does not reveal other people's drafts.
   An item that was [imported from a list](../architecture/item-import.md) has no revision until
   its first CAD file is added; until then everyone who can access the item can read it.

A [change request](../development/engineering-changes.md#change-requests) is read by everybody who can access
all its items. Until it is submitted for the first time, only its author and administrators see it. Its AI summary is shown only to
people who can read every record that it was written from.

A request for something the caller cannot read answers `404`, so restricted items are not
disclosed. Item numbers are still unique across all projects, so creating an item whose number
exists in a restricted item reports a conflict.

## Defaults and upgrades

Migration `0004` (after `0003`, login throttling) creates the `projects`, `project_members` and
`item_projects` tables. It restricts nothing, so every existing item stays General and upgrading
does not change who can read what. Items created by check-in or by `POST /api/v1/items` without
a project are General.

## Check-in and reuse of existing parts

The check-in page has a **Project** picker listing the projects you are a member of, plus
"General (everyone can read)". New items in the upload are restricted to the chosen project.
When you edit an assembly, new components default to the projects of the edited assembly.

When an uploaded file matches an existing item that the uploader **can read** (duplicate
detection or reconciliation):

1. If the existing item is General, or already shares a project with the upload, it is reused
   with no access change.
2. If its projects differ from the upload's, the uploader must choose:
   - **Add my project**: the upload's project is added to the item's restriction list. The
     uploader must be a member of that project. Existing readers keep access.
   - **Make General**: all restrictions are cleared. Allowed for administrators, the item's
     creator, or a member of every project the item is restricted to.
3. If the upload is General, the only choice is **Make General** (same permission as above).

## Identical files the uploader cannot read

Items the uploader cannot read are never offered as duplicates, not even exact file matches,
and the API refuses to reuse them (`404`). The uploaded file becomes an **independent item**
with its own number, owner, projects and revision lifecycle. Nothing about the restricted item
is revealed to the uploader.

Behind the scenes the two items share storage:

- CAD source files are stored once per content (SHA-256 and size) as an immutable
  `content_blobs` object. Every file record with those bytes points at the same object, in any
  project. Migration `0005` makes `artifact_files.storage_key` non-unique for this.
- Purging an item or revision never deletes a shared object. The reconciler
  (`python -m modelryx.services.reconcile --delete`) deletes a blob only once no file
  references it, and sweeps the redundant staged copy of an upload whose bytes were already
  stored, after the orphan grace period.
- Backups and the restore check already include `content_blobs`, on local disk and S3.
- Only uploads committed after this change share storage. Existing files keep their own copies.

The new item is linked to the item it duplicates in `item_duplicate_links`. Administrators see
these pairs under **Admin → Projects → Same file in different projects**
(`GET /api/v1/admin/duplicate-links`), can merge the items if they are the same part, and
dismiss the entry (`DELETE /api/v1/admin/duplicate-links/{item_id}/{duplicate_of_item_id}`).

## Managing projects

Administrators use **Admin → Projects** in the web app, or the API:

| Action | API |
| --- | --- |
| List projects (admins: all; others: their own) | `GET /api/v1/projects` |
| Create a project (admin) | `POST /api/v1/projects` `{key, name, description?}` |
| Rename (admin) | `PATCH /api/v1/projects/{id}` |
| Delete a project that restricts no items (admin) | `DELETE /api/v1/projects/{id}` |
| List members | `GET /api/v1/projects/{id}/members` |
| Add or remove a member (admin) | `POST /api/v1/projects/{id}/members` `{user_id}`, `DELETE /api/v1/projects/{id}/members/{user_id}` |
| List member groups | `GET /api/v1/projects/{id}/groups` |
| Add or remove a member group (admin) | `POST /api/v1/projects/{id}/groups` `{group_id}`, `DELETE /api/v1/projects/{id}/groups/{group_id}` |
| Read an item's projects | `GET /api/v1/items/{id}/projects` |
| Set an item's projects (empty list = General) | `PUT /api/v1/items/{id}/projects` `{project_ids}` |
| Create an item in a project | `POST /api/v1/items` with `project_id` |

Setting an item's projects needs the same permission as **Make General** above, and every
project set must be one the caller can access. Every change is written to the audit log
(`project.*`, `item.projects_changed`, and reuse changes during check-in).

## Where the rule is enforced

The policy lives in one module, `server/src/server/modelryx/core/access.py`:
`can_access_item` and `can_read_revision` for single objects, `item_scope_condition` and
`readable_revision_condition` for list and search queries, and `reuse_needs_choice` /
`apply_reuse_access` for reuse during check-in. Every router uses them, including item and part
reads, lists, history, keyword search, engineering search and AI search, duplicate detection,
previews, metadata, artifacts and downloads, BOMs and where-used, comparisons, approval requests,
attachments, processing jobs, checkouts, and the assistant's tools and stored history. `server/tests/test_project_access.py` checks the read
paths, the reuse rules, and that the Python check and SQL predicate agree.

The same rule applies to changes: uploading, checking out, adding a revision or restarting a job on
an item needs access to it, in addition to the role. `server/tests/test_attachment_access.py` checks
this and calls every GET page that takes the ID of an item, revision or file as an outsider, so a
new page without the check fails the test.

- **Unfinished revisions.** The author of a revision can see its attachments before it is ready,
  also when someone else created the item (`can_follow_revision`). Processing jobs are visible to
  everyone who can open the item.
- **Leaving a project.** People can still release their own checkouts, and cancel their own uploads
  and approval requests, on an item they can no longer open. Nothing else.
- **Known checksums.** Reusing stored content without uploading it works only for content the caller
  can already read. Otherwise the file is uploaded again; the bytes are still stored once.

Approval requests of a restricted item reach only reviewers who can open the item:
`item_reader_condition` chooses them for notifications, reviewer groups and the number of available
reviewers. Access is checked again when someone decides, so a reviewer who has left the project
cannot approve. People can always withdraw their own request.
`server/tests/test_approval_access.py` checks this.

Assemblies: a BOM is shown only when the caller can read every component. If a component is
restricted to projects the caller is not in, the BOM, its download bundle and its comparison
answer `403` ("A referenced component is not authorized"). Where-used results leave out parents
the caller cannot read.

## Limits

- A user is a project member if they are added directly, or if they hold any membership in a
  group added to the project or in one of its subgroups. Membership grants read access. What a
  member can change still depends on the roles from their group memberships (reader, designer,
  reviewer, administrator).
- AI search indexes are shared, but results are filtered at query time, so a restricted item
  never appears in another user's results or assistant answers.
- The edit-assembly flow has no per-component access choice yet. Reusing a component that is
  restricted to projects other than the assembly's is refused with a message saying why.
