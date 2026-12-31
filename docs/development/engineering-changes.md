# Engineering changes

Open **Engineering changes** to create a numbered change record. The draft records the change
reason, owner, priority, impact and stock disposition. Add one resulting working revision per
affected item. Use a before revision when changing an existing design. Add implementation tasks
with assignees and due dates as needed.

1. Submit the change once the resulting revisions are ready. The order records the selected
   content versions and saves each available before-and-after revision comparison. The active
   released revision is the default comparison baseline. An alternate baseline requires a reason
   and the package still captures the released assemblies affected by the production revision.
   The revision's Relationships page also offers a **Released** where-used view based on pinned
   BOMs. Legacy releases without baselines use their latest stored BOM and show a warning.
2. Request independent approval for each resulting revision through its revision review. A change
   requires those approvals even when standalone release approval is optional. A reviewer also
   approves or rejects the submitted change package, including its impact, disposition, and tasks.
   The requester, owner, and submitter cannot approve or reject their own package. Returning the
   change to draft preserves the prior decision in the audit log and requires a fresh package review.
3. Complete the assigned tasks and release the change. All resulting revisions release in a
   single database transaction. A change in any submitted content or review evidence requires
   returning the order to draft and submitting it again.
   The change page shows the first release blocker and can refresh it after a reviewer or task
   assignee acts. A resulting revision in an active change links back to the change order from
   its release actions.
4. Record the implementation verification and close the change. The effective date and
   applicability record the intended implementation scope. Release itself is an explicit action.

Before a release, the **Release revision** dialog and the change page list the components, at any level,
that are still in work. This is a warning: the release stays possible, because its baseline pins the exact
versions. Components that are released by the same change are not listed, and components that the reader
cannot open are only counted. The API returns it as `release_warning`, in the action availability of a
revision and in a change. The audit event of the release records the number.
The same warning lists restricted or obsolete standard parts at any level, with a preferred replacement
when one is known ([part classification](../architecture/part-classification.md#restricted-and-obsolete-parts-in-use-c4)).

Release baselines retain the selected content snapshots, nested BOM views, verified file
identities, metadata fingerprints and the effective approval. The API exposes the baseline at
`GET /api/v1/items/{item_id}/revisions/{revision_id}/release-baseline`.

## Upgrade an existing database

Fresh installations create these tables normally. Databases created before schema migrations
existed, from the first engineering change schema or the schema immediately before engineering
changes, need an additive pre-migration step once, run with an older build that still ships
`modelryx.upgrade_change_management`. See
[installations created before migrations](../operations/database-migrations.md#installations-created-before-migrations).
The upgrade preserves existing records. It cannot reconstruct historical release
evidence, and an older approval without captured evidence must be renewed for a new release.
For an existing change in review, return it to draft and resubmit it to start package review.
