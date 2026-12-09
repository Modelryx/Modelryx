# Read access: projects and drafts

Modelryx decides who can read an item with two rules, applied together on every read path.

1. **Project scope.** Every item belongs to exactly one project.
   - An *open* project is readable by every signed-in user.
   - A *closed* project is readable only by its members.
   - Administrators can read every project.
2. **Revision state.** Revisions that are `READY` or `READY_WITH_WARNINGS` are readable by
   anyone who can read the item. Drafts and revisions still processing are visible only to the
   item's creator and to administrators. Membership does not reveal other people's drafts.

A request for something the caller cannot read answers `404`, so closed projects and their
items are not disclosed. Item numbers are still unique across all projects, so creating an
item whose number exists in a closed project reports a conflict.

## Defaults and upgrades

The built-in **General** project (key `GENERAL`) is open and cannot be deleted. Migration `0004`
creates it and places every existing item in it, so upgrading does not change who can read
what. Items created by check-in or by `POST /api/v1/items` without a `project_id` go into
General. Access changes only when an administrator creates a closed project, adds members and
moves items into it.

## Managing projects

Administrators use **Admin → Projects** in the web app, or the API:

| Action | API |
| --- | --- |
| List projects you can read | `GET /api/v1/projects` |
| Create a project (admin) | `POST /api/v1/projects` `{key, name, description?, is_open}` |
| Open or close, rename (admin) | `PATCH /api/v1/projects/{id}` |
| Delete an empty project (admin) | `DELETE /api/v1/projects/{id}` |
| List members | `GET /api/v1/projects/{id}/members` |
| Add or remove a member (admin) | `POST /api/v1/projects/{id}/members` `{user_id}`, `DELETE /api/v1/projects/{id}/members/{user_id}` |
| Move an item | `PUT /api/v1/items/{id}/project` `{project_id}` |
| Create an item in a project | `POST /api/v1/items` with `project_id` |

An item can be moved by an administrator, or by its creator into a project the creator can
read. Every change is written to the audit log (`project.*`, `item.project_changed`).

## Where the rule is enforced

The policy lives in one module, `server/src/server/modelryx/core/access.py`:
`can_access_item` and `can_read_revision` for single objects, and `item_scope_condition` and
`readable_revision_condition` for list and search queries. Every router uses them, including
item and part reads, lists, history, keyword search, engineering search and AI search,
duplicate detection, previews, metadata, artifacts and downloads, BOMs and where-used,
comparisons, and the assistant's tools and stored history. `server/tests/test_project_access.py`
checks the read paths and that the Python check and SQL predicate agree.

Assemblies: a BOM is shown only when the caller can read every component. If a component is in
a project the caller cannot read, the BOM, its download bundle and its comparison answer `403`
("A referenced component is not authorized"). Where-used results leave out parents the caller
cannot read.

## Limits

- Membership grants read access. What a member can change still depends on their role
  (reader, designer, reviewer, administrator).
- AI search indexes are shared, but results are filtered by project at query time, so a
  closed item never appears in another user's results or assistant answers.
