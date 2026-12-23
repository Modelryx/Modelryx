# Modelryx API reference

The running [Swagger UI](http://localhost:8000/docs) and
[OpenAPI schema](http://localhost:8000/openapi.json) define current methods, parameters and responses.
The application base URL is `http://localhost:8000/api/v1`. CAD worker services use a separate API
and authentication contract.

## Authentication

```bash
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<configured-bootstrap-password>"}'
```

Login accepts `username` and `password`; it is not an email-registration API. The response includes
`access_token`, `token_type`, `expires_in`, `display_name`, `roles` and `permissions`. The
single `role` field is deprecated and kept only for older clients.

```bash
curl http://localhost:8000/api/v1/session \
  -H 'Authorization: Bearer <access_token>'
```

Any signed-in user can read and change their own display name with `GET` and
`PATCH /api/v1/me/profile` `{display_name}`, and change their password with
`POST /api/v1/me/password` `{current_password, new_password}`. A password change signs out
every session. Administrators reset other users' passwords with
`POST /api/v1/admin/users/{id}/password`.

There is no public `/auth/register` or refresh-cookie endpoint. Administrators manage users, groups and memberships.
Authorization is enforced on the server. Not every endpoint uses JSON: follow the declared
content types for native uploads, resumable chunks and downloads.

## Groups, roles and permissions

Access is organized like a PDM group tree. A **group** can have a parent group and offers a set
of roles (`reader`, `designer`, `reviewer`, `administrator`). A **membership** is one user holding
one of those roles in one group. A user can hold several memberships; one is marked as their
default (home) group, and a membership can be flagged as group administrator.

A user's roles are the union of the roles in all their memberships of active groups (everyone
also has `reader`). Roles map to permissions:

| Role | Permission |
| --- | --- |
| `designer` | `item.author` |
| `reviewer` | `revision.review` |
| `administrator` | `system.administer` |

`administrator` does not imply the other roles. Clients should gate features on the
`permissions` list from login or `/session`, not on role names.

| Action | API |
| --- | --- |
| List groups (admins: all; group admins: their subtree) | `GET /api/v1/admin/groups` |
| List active membership candidates | `GET /api/v1/admin/groups/member-options` |
| Get the 25 most recent changes (admin) | `GET /api/v1/admin/groups/{id}/activity` |
| Create a group (admin) | `POST /api/v1/admin/groups` `{name, description?, parent_id?, roles}` |
| Rename, move, (de)activate or change offered roles (admin) | `PATCH /api/v1/admin/groups/{id}` |
| Delete an empty, unreferenced group (admin) | `DELETE /api/v1/admin/groups/{id}` |
| Add a membership (admin or group admin) | `POST /api/v1/admin/groups/{id}/members` `{user_id, role, is_group_admin?, is_default?}` |
| Add up to 100 users in one transaction | `POST /api/v1/admin/groups/{id}/members/batch` `{user_ids, role, is_group_admin?}` |
| Change admin/default flags | `PATCH /api/v1/admin/groups/{id}/members/{user_id}/{role}` |
| Remove a membership | `DELETE /api/v1/admin/groups/{id}/members/{user_id}/{role}` |
| Approval routing targets | `GET /api/v1/approval-groups` `?item_id=` |

The session response includes `can_manage_groups` for system administrators and delegated
group administrators. Delegates can manage memberships in their own subtrees. Ancestors
appear for context without their member lists. The candidate directory contains only
`id`, `username` and `display_name`. Full account records at `GET /api/v1/admin/users`,
group settings, activity and administrator role changes require system administration rights.

New groups default to `reader` when roles are omitted or empty. Group updates must retain
at least one role and cannot drop a role in use. Only active users can join active groups.
The first active membership becomes the default. To switch, set `is_default` on the new
membership. Removing or deactivating the current default selects the oldest remaining
active membership, if any.

The built-in **System Administration** group cannot be deleted. The server refuses changes
that would leave no active administrator (`409`). Groups with children, direct memberships,
project links or approval history cannot be deleted. Admin responses include
`linked_projects` and `approval_count` to explain these restrictions.

Approval requests can target a group. Eligible approvers are the members holding `reviewer`
in that group or any active subgroup. `GET /api/v1/approval-groups` returns each active group
with its `path` and `eligible_member_count`. With `item_id`, only reviewers who can open that item
count.

For an item that is restricted to projects, only reviewers who can open it are notified, see the
request in their inbox and can decide it; others get `404`. A request is refused (`409`) when there
are not enough such reviewers.

Open notes on the revision's 3D model do not block an approval, but the reviewer must confirm them:
`POST /api/v1/approval-requests/{id}/decision` with `APPROVED` answers `409` until `open_note_ids`
names every open note. The inbox lists them as `open_notes`. A rejection does not need this.

Emergency approval requires an independent user with both administrator and
reviewer permissions. After a reviewer votes, the request leaves that user's
inbox even if another vote is required. The decision remains in the history.
Reviewers may release eligible revisions without a designer role.

## Notification pages

`GET /api/v1/me/notifications/page` accepts `state` (all, unread or read), `q` (up to
200 characters), `limit` (1 to 100, default 50) and `offset`. Search matches all terms
across the title, message and kind. The response includes `rows` in newest-first order,
the effective `offset`, and `total` and `unread` counts for the search before filtering by
state. An offset beyond the end returns the last page. The original list endpoint
`GET /api/v1/me/notifications` remains available.

## Operations monitoring

`GET /api/v1/operations/status` requires system administration rights. Its `cad_workload`
field contains a UTC `sampled_at`, queue summaries for `native`, `step` and `other`,
and an `endpoints` array. Each queue includes `pending`, `running`, `waiting_for_worker`
(a subset of pending), `succeeded_24h` and `failed_24h`. Each configured native URL appears
once with `occupied_slots`, `succeeded_24h` and a nullable `last_success_24h`. Only a
successful job with a recorded server contributes to that server's total.

Use `GET /api/v1/admin/external-workers/status` for each registration's `maxConcurrentJobs`
and `probeMs`. The default worker at `GET /api/v1/admin/cad-workers/status` reports
`max_concurrent_jobs` and `probe_ms` on its `worker` object. Missing or null limits mean
there is no confirmed capacity measurement. See [Operations monitoring](../operations/deployment.md#reading-the-operations-dashboard).

## Route families

Inspect the OpenAPI tags and modules under `server/src/server/modelryx/api` for exact contracts:

| Area | Source modules |
| --- | --- |
| Login/session | `auth.py`, `main.py` |
| Items/revisions | `items.py`, `parts.py`, `previews.py`, `revision_comparisons.py` |
| Files/snapshots | `artifacts.py`, `artifact_commits.py`, `attachments.py` |
| Staging/validation | `staging.py`, `staging_workflows.py`, `validation.py` |
| Managed structures | `assemblies.py`, `relationships.py`, `bom_analysis.py` |
| Part classification | `classification.py` ([rules and routes](../architecture/part-classification.md)) |
| Checkout/approvals | `checkouts.py`, `revision_approvals.py`, `approval_delegations.py` |
| Search/AI | `search.py`, `engineering_search.py`, `ai.py`, `assistant.py`, `knowledge.py` |
| Personal state/views | `personal.py`, `ui_views.py` |
| Administration | `admin.py`, `organization.py`, `operations.py`, `worker_health.py` |
| CAD dependency analysis | `cad.py` (editing session routes are disabled) |

The frontend Workspace label does not imply a generic `/workspaces` CRUD API. Revision content
uses immutable snapshots and controlled staging, validation and commit workflows. Item numbers,
source lineage and managed BOM identity are server-owned.

## Reading a versioned bill of materials

Use `GET /api/v1/items/{item_id}/revisions/{revision_id}/bom?depth=1` to load one
level at a time. When the response includes a non-null `release_root_id`, pass that
value as the `release_root_id` query parameter on every child BOM request in that
branch. This preserves the component versions recorded at release. Include the
release root in the cache key because a shared child can appear in multiple releases.

Use `snapshot_id` to read a specific content version. Attachment-only versions inherit
the most recent BOM at or before that version. Historical versions without a release
baseline expose only direct occurrences. The API rejects requests that specify both
`snapshot_id` and `release_root_id`.

## Saving a staging proposal

Send the last observed `snapshot_version` as `expected_snapshot_version` with
`PUT /api/v1/staging/{staging_id}/proposal`. If another writer saved first, the
server returns HTTP 409 and the current version in `detail.current_snapshot_version`.
Reload the proposal and reconcile the edits before submitting again.

For a historical edit, pass `source_snapshot_id` when opening the edit session.
Use the returned `destination.source_snapshot_id` as the BOM's `snapshot_id` even
after resuming the session. Preserve the destination when saving. Its
`base_snapshot_id` tracks the latest content at checkout for conflict detection.

To replace an already staged primary CAD file, upload and verify the new file
first. If the filename is unchanged, give it a unique temporary directory in
`logical_path` and keep the original `filename`. Submit the new file in the root
specification and pass the previous staged file ID as `replace_primary_file_id`
in the proposal update. The save removes the old file from staging and restores
the original path for a same-name replacement. Any remaining reference to the
old file prevents replacement.

## Worker selection and availability

- `GET /api/v1/workers/cad-systems`: catalog IDs, names, aliases, and configured worker coverage.
- `GET /api/v1/workers/external-formats`: enabled worker formats with the catalog system ID and
  label. The worker registration ID and advertised CAD system remain part of the upload contract.
- `GET /api/v1/workers/preflight?worker_type=FREECAD` checks whether any matching server is
  ready with verified capabilities. Add `worker_id` to check one specific registration.
- `POST /api/v1/cad/analyze?cad_system=inventor` rotates assembly dependency analysis across
  compatible servers. Pass `worker_id` to pin a registration. Omitting both parameters uses
  the configured default analyzer.
- `GET /api/v1/admin/external-workers`: administrator-managed registrations.
- `GET /api/v1/admin/external-workers/status`: registered-worker readiness/capability checks.
- `GET /api/v1/admin/cad-workers/status`: availability of the configured default external processing
  worker. Workstation preprocessors are accessed by the Local CAD Agent.

Independent workers implement the [SDK](../../worker-sdk/README.md), with multipart files named
`request`/`source`, scoped output manifests and `X-Modelryx-Worker-Key`. Client preprocessors use
a separate executable/report contract. Workers do not write Modelryx engineering records.

## Health and errors

`GET /health/live` checks API liveness. `GET /health/ready` checks database connectivity.
`GET /health` is broader health information; none proves every native CAD runtime is ready.
FastAPI errors generally use `detail`, which may be structured for validation failures. Do not
assume an invented common error envelope or identical status codes across endpoints.

Use the running schema and `server/tests` as examples. [Testing](testing.md) describes isolated
fixtures; do not execute destructive examples against production. Schema creation and upgrades are an
[operator command](../operations/database-migrations.md), not an API migration endpoint.
