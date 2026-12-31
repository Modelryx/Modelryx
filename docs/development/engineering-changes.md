# Engineering changes

A change can start with a **change request**: somebody describes a problem, reviewers approve it in stages,
and a change order is made from it. A change order can also be made directly, without a request.

## Change requests

Everybody who is signed in can ask for a change, under **Change requests > New request** or
**More > Request a change** on a revision. A request says what the problem is, what should change, and which items
(up to 20) it is about. For each item it keeps a revision: the one that the link names, otherwise the
released one, otherwise the current one.

| Status | Meaning | Next |
| --- | --- | --- |
| Draft | Only its author and administrators see it, until it is submitted for the first time | Submit, edit, delete |
| In review | The approval stages run one after another | Approve or reject the open stage; the author can return it to draft |
| Approved | Every stage is approved | A designer or reviewer makes a change order |
| Rejected | One stage rejected it. Later stages do not start | The author changes and submits it again, through all stages |
| Cancelled | The author gave it up | None |

After the first submission, a request is read by everybody who can open **all** its items.

### Approval stages

**Administration > Change requests** sets one to five stages. Each has a name, a group (or any reviewer) and
the number of approvals that it needs. Without a setting there is one stage, Engineering review, with one approval of any
reviewer. The stages are copied when a request is submitted, so a later change of the settings does not touch requests in review.

- Reviewers of the group and its subgroups can decide, and people to whom they
  delegated their reviews. They must be able to open every item.
- The author never decides on their own request, also not as an administrator. One person can decide in several stages.
- Who can decide is looked up each time, so a reviewer who joins the group later can decide on a waiting stage.
- A request cannot be submitted while a stage has too few reviewers.
- A group that a stage uses cannot be deleted, and an item in a request cannot be purged.

The people of a stage get a notification when it opens, and the author when a stage or the request is
decided. See [notifications](../operations/notifications.md) for email and webhooks.

### What is affected

The request shows the released and other assemblies that use its items, open change orders, other change requests
about the same items, revisions that wait for approval and checkouts. This list is read again each time, and only from records that the
reader can open.

With an AI model, a summary is written when a request is submitted, and again with **Write again**. The model gets the
request and the list, no CAD files. Each statement names the facts behind it. Modelryx leaves out a statement without facts,
and one with a part number, revision, state, measure or other number in digits that its facts do not have. It cannot
check everything: a wrong conclusion in words can remain, so the list is what counts. A summary is shown only to
people who can open every record that it was written from, and says when the list has changed since.

### From request to change order

**Make change order** opens a draft change order with the title, reason and priority of the request. Items whose current
revision is a working one are added. The page of the order names the others, which need a new revision first.
The order then has its own package review, as described below. If it is cancelled, another one can be made.

The API is under `/api/v1/change-requests`, and `/api/v1/admin/change-request-stages` for the stages. Tables:
`change_requests`, `change_request_items`, `change_request_stages` and `change_request_decisions` (migration `0024`).
The assistant action `create_change_request` opens a draft change **order**, not a request.

## Change orders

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
