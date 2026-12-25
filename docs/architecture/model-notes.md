# Notes on 3D models, and views in approval requests

**Status:** built. The page is `front/src/pages/ModelNotes.tsx`, the server `api/model_notes.py`.

A reviewer who finds a problem in the 3D preview has to describe the place in words today: "the wall
behind the left bracket". A note is pinned to that place instead. It has replies, and someone closes
it when the matter is settled. A person who requests an approval can also attach saved 3D views, so
that reviewers start with the right picture.

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. Who can write notes and reply? | Designers and reviewers (`item.author` or `revision.review`), the same people who can share a view. Everyone who can read the revision sees the notes | Readers too. Useful if production or purchasing should report problems here |
| 2. Who can close a note? | Its writer, the creator of the revision, and any reviewer. The note shows who closed it and on which version, and anyone who can write notes can reopen it | Only its writer or a reviewer. Stricter, but a note stays open while those people are away |
| 3. Do open notes stop an approval? | No, but the reviewer must confirm "Approve with 2 open notes", and the audit log records which ones | Open notes block approval. One forgotten note then holds up a release |

## Notes

### What a note keeps

| Kept | How |
| --- | --- |
| Number | 1, 2, 3 … within the revision. The pin shows it, so people can say "note 3" |
| Text | Plain text, up to 2,000 characters |
| Part | Occurrence ID, and the part's name for when the part is gone |
| Place on the part | A share of the part's box, along the part's own axes, and the size of that box. The pin moves with the part, also in the exploded view, and fits after a preview is generated again |
| Picture | The state of the view when the note was written, in the format of [saved 3D views](model-views.md). Opening the note restores it |
| State | Open or closed, with who, when and on which version |
| Replies | Text, writer and date, in one list. Replies have no replies of their own |

Every note is visible to everyone who can read the revision. There are no private notes; a personal
view with a description does that.

### Versions and revisions

A note belongs to the revision and records the version it was written on.

| Case | What happens |
| --- | --- |
| A newer version | Open notes stay visible, marked "written on version 2". The usual sequence is: reject, correct, commit a version, close the note |
| The part changed shape | The pin stays at the same share of the part and is marked "the part has changed" when its box has another size |
| The part is gone | The note stays in the list without a pin: "This part is not in this version" |
| A new revision | Notes are not copied. Revision B says "2 notes are still open on revision A" and links to them |
| A released revision | Notes can still be added. They do not change the revision |

### Changing and deleting

The writer can change the text, which is then marked as edited. Closed notes can still be answered. The writer can delete a note only
while it has no replies; administrators can delete any note. A deleted note's number is not used
again. Creating, closing, reopening and deleting are written to the audit log as `model_note.*`.

### Notifications

In the app only, as Modelryx does not send email. People are never told about their own actions, or
about items they can no longer open. The message names the note and the part, not the text, because
notifications stay after someone loses access.

| Event | Who is told |
| --- | --- |
| New note | The creator of the revision |
| Reply | The writer of the note and everyone who replied |
| Closed or reopened | The writer of the note |

Several events on one note give one unread notification, not one each. It opens the note.

### Interface

- A **Notes** button in the 3D toolbar shows how many are open. It opens a list of open notes, with
  closed ones behind a switch.
- **Add note**, then a click on the model, sets the pin and asks for the text.
- Pins are shown while the list or a note is open. They are numbered and keep their size. A pin behind the model is faint, and pins of hidden
  or cut-away parts disappear with them. Closed notes have no pin unless they are shown.
- A click on a pin or a row opens the note, restores its picture and shows the replies. **Back to
  my view** returns to the earlier picture.
- If the panel covers the place of the note that is opened, the picture is shifted a little.
- The page address names the open note (`…&note=…`), so a note can be linked. The link opens the
  current version; the note offers **Show on version 2** when it was written on another one.

## Views in an approval request

- The request form lists the views made on the version being submitted, shared and personal. Up to
  10 can be chosen. A view made on an older version can be tried on the current one and saved first.
- **The request keeps its own copy of each view.** A saved view can be changed or deleted by its
  owner at any time. Without a copy, reviewers could decide on a different picture from the one that
  was submitted.
- Choosing a personal view shows the copy to everyone who can read the revision. The form says so.
- The review inbox shows the views as links under the request's comment.
- After the decision the copies stay under **In approval requests** in the list of 3D views. Nobody
  can change or delete them; they are deleted with the revision.
- If a chosen view was deleted or moved to another version in the meantime, the request is refused
  with `409` instead of being sent without it.
- People who cannot read the revision do not get the names of the views either.
- Emergency requests can have views too. Requests made by the assistant cannot, to start with.

## Open notes in an approval

- The review inbox shows how many notes are open on the revision and links to the first one.
- The approval dialog lists them, and the reviewer confirms "Approve with 2 open notes". Rejecting
  needs no confirmation.
- The confirmation names each note. A note that was written, or reopened, in the meantime is not
  covered: the server answers `409`, and the dialog shows the new list.
- The audit log keeps the numbers of the notes that were open.
- Only notes on the revision itself count, on whichever version they were written.

## Data

Migration `0014` changes `model_views`: the new scope `REVIEW` for the copies, and
`approval_request_id`, which only copies have. A copy keeps the owner of the original.

Migration `0015`, for notes:

| Table | Columns |
| --- | --- |
| `model_notes` | `id`, `revision_id`, `snapshot_id`, `number`, `author_id`, `body`, `occurrence_id`, `part_name`, `place_json`, `state_json`, `preview_sha256`, `closed_at`, `closed_by`, `closed_snapshot_id`, `edited_at`, `created_at` |
| `model_note_replies` | `id`, `note_id`, `author_id`, `body`, `edited_at`, `created_at` |
| `revisions` (changed) | `last_note_number` |

Limits: 500 notes per revision and 200 replies per note. Permanent deletion of an item or revision
also deletes its notes.

## API

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/revisions/{id}/model-notes` | Notes without pictures and replies, `can_write`, and `other_revisions` with the number of notes that are still open on them |
| `POST /api/v1/revisions/{id}/model-notes` | `{body, snapshot_id, occurrence_id, part_name, place: {position, size}, state}` |
| `GET`, `PATCH`, `DELETE /api/v1/model-notes/{id}` | One note with its picture and replies; change the text; delete |
| `POST /api/v1/model-notes/{id}/close`, `…/reopen` | Closing a closed note changes nothing |
| `POST /api/v1/model-notes/{id}/replies` | `{body}` |
| `PATCH`, `DELETE /api/v1/model-note-replies/{id}` | The writer changes or deletes a reply |
| `POST …/approval-requests` (changed) | Accepts `view_ids`. Every answer about a request has its `views` with `id`, `name` and `description` |
| `POST /api/v1/approval-requests/{id}/decision` (changed) | Accepts `open_note_ids`, the open notes the reviewer confirmed. `409` if approving while other notes are open. The inbox gives each request its `open_notes` with `id`, `number`, `part_name` and the beginning of the `text` |

Every change of a note or reply answers with the whole note. Notes say what the caller may do:
`can_edit`, `can_delete`, `can_close`, `can_reopen` and `can_reply`.

Errors: `403` for a missing permission, `409` for a full list, a version without a 3D preview, or
deleting a note that has replies, and `422` for a malformed note.

As for views, every request first checks read access to the revision and answers `404` without it.

The last row affects other programs that approve through the API: approving with open notes fails
until they send the new field. Approvals without open notes work as before.

## Order of work

1. Views in approval requests. Small, and useful without notes. **Done.**
2. Notes on the server, with permissions and notifications. **Done.**
3. Pins and the notes panel in the viewer. **Done.**
4. Open notes in the review inbox and in the approval decision. **Done.**

Each step can be committed on its own.

## Not included

- Drawing on the picture, attached files, and mentioning people by name.
- Notes on drawings and on the revision comparison page.
- Assigning a note to someone, and due dates.
- Search over notes, and Ask Modelryx reading them.
