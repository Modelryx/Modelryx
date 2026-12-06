# Engineering changes

Open **Engineering changes** to create a numbered change record. The draft records the change
reason, owner, priority, impact and stock disposition. Add one resulting working revision per
affected item. Use a before revision when changing an existing design. Add implementation tasks
with assignees and due dates as needed.

1. Submit the change once the resulting revisions are ready. The order records the selected
   content versions and saves each available before-and-after revision comparison. It also shows
   any check-in validation tied to the resulting snapshot.
2. Request independent approval for each resulting revision through its revision review. A change
   requires those approvals even when standalone release approval is optional.
3. Complete the assigned tasks and release the change. All resulting revisions release in a
   single database transaction. A change in any submitted content or review evidence requires
   returning the order to draft and submitting it again.
4. Record the implementation verification and close the change. The effective date and
   applicability record the intended implementation scope. Release itself is an explicit action.

Release baselines retain the selected content snapshots, nested BOM views, verified file
identities, metadata fingerprints and the effective approval. The API exposes the baseline at
`GET /api/v1/items/{item_id}/revisions/{revision_id}/release-baseline`.

## Upgrade an existing database

Fresh installations create these tables normally. For an existing installation at the immediately
preceding schema, stop application and worker writers, build the updated server image, and run the
upgrade against the existing database. The explicit command creates only the three new tables in
one transaction. It returns successfully if the upgrade was already applied.

```powershell
docker compose build api
docker compose run --rm --no-deps api python -m modelryx.upgrade_change_management
```

The PostgreSQL service must be running. Start the updated application and workers after the
command succeeds. The upgrade preserves existing records. It cannot reconstruct historical release
evidence, and an older approval without captured evidence must be renewed for a new release.
