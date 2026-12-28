# Controlled actions (L4, assistant phase 3.7)

Controlled actions let Modelryx AI move from answers to work without ever changing a record
on its own. Every action is a **typed proposal**: exact arguments, a preview of the change,
and a fingerprint of the target's state. Nothing changes until the person who asked for it
confirms that proposal, and the confirmation is refused when the target changed meanwhile.

## Actions

| Tool | Risk | What it does on confirmation | Who can use it |
| --- | --- | --- | --- |
| `request_validation` | Low | Runs deterministic validation on your staging session | Designers (`item.author`) who own the session |
| `update_item_properties` | Medium | Changes an item's name, description and/or category | Designers who can read the item |
| `create_change_request` | Medium | Opens a **draft** engineering change (title, reason, priority, affected working revisions); it is not submitted | Designers who can read every affected revision |
| `request_review` | Medium | Submits the item's current working revision for review (optional comment and reviewer group) and notifies the reviewers | The designer who created the revision |

`request_review` applies exactly the rules of the revision page's **Request review**: only the
revision's creator, a working revision whose processing has finished, the item's current
revision, a committed content snapshot, and no pending review of the same content (a pending
review of older content is marked stale, and the preview says so). The proposal's fingerprint
covers the revision state, the content snapshot and any pending review, so a new upload or a
review requested meanwhile makes it stale. Emergency reviews stay manual.

Lifecycle changes, release, archiving, deletion, approving or rejecting a review and submitting
an engineering change for review are not actions: they stay manual in their own pages. `GET /api/v1/ai/actions/tools`
lists the actions a user may use, with their input schema.

## Lifecycle of a proposal

1. **Propose** (`POST /api/v1/ai/actions/proposals` with `tool_name` and `arguments`).
   The arguments are validated strictly (unknown fields are rejected), the target is read
   with the same visibility and role rules as the regular API, and the proposal is stored as
   `PENDING` with a preview (for example each field's before and after value) and a
   SHA-256 fingerprint of the target's state. Proposing writes only the proposal and an
   `ai_action.proposed` audit row; the target is untouched.
2. **Review**: the preview shows exactly what will change. Proposals expire after 15 minutes.
3. **Confirm** (`POST .../proposals/{id}/confirm` with `confirmed: true` and an
   idempotency key) or **cancel** (`POST .../proposals/{id}/cancel`). Only the person who
   proposed it can confirm (administrators can read any proposal). On confirmation Modelryx
   checks again: the proposal is still pending and unexpired, the user still holds the role,
   the target is still readable, and its fingerprint still matches. Otherwise the proposal
   becomes `EXPIRED` or `STALE` and nothing runs (HTTP 409).
4. **Execute**: the change runs inside a savepoint, so a failure leaves no partial change
   and the execution is recorded as `FAILED` with the reason. A repeated confirmation with
   the same idempotency key returns the first execution.

An action that creates a record (a draft change) gives it the proposal's id, so a retried
confirmation can never create two.

## Audit and the "zero unconfirmed writes" gate

Each proposal writes `ai_action.proposed`, `ai_action.confirmed` (or `ai_action.cancelled`)
and `ai_action.executed`. The domain audit row the action writes (`item.updated`,
`engineering_change.created`, `revision.approval_requested`, ...) carries
`ai_action_proposal_id`.

```bash
python -m modelryx.actions.audit_check
```

reports every audit row with an `ai_action_proposal_id` whose proposal does not exist, was
never confirmed, was confirmed by another user, or was confirmed after the write. It exits
1 on any finding; the L4 release gate is zero findings. Per-action acceptance tests are in
`server/tests/test_ai_controlled_actions.py` and `server/tests/test_ai_request_review.py`.

## In Ask Modelryx

With a chat provider and tools on, Ask Modelryx offers the model three proposal tools, for users
with the designer role only: `propose_item_update` (an item's name, description or category),
`propose_change_request` (a draft engineering change) and `propose_review_request` (submit the
current working revision for review). An edit request such as "Set the category of PRB-100 to
Brackets", "Open a change request for the cracked web" or "Submit this revision for review"
goes to the model, which
reads the item through the read-only tools first and then calls a proposal tool. The tool
creates a `PENDING` proposal exactly as `POST /api/v1/ai/actions/proposals` does (same checks,
same `ai_action.proposed` audit row) and returns it as evidence; the answer cites it and the
response lists it under `proposals` (id, evidence ID, tool, risk, status, preview, expiry).

The panel shows each proposal as a card with the preview and **Confirm** and **Cancel**, which
call the confirm and cancel endpoints. The model can never confirm: confirmation is a separate
request the user makes, with the checks above. A reopened conversation shows each proposal's
current state.

- `MODELRYX_AI_ASSISTANT_ACTIONS_ENABLED=false` keeps Ask Modelryx strictly read-only (the
  `/api/v1/ai/actions` API stays available).
- The [MCP server](mcp-server.md), evaluations and every other tool registry never offer
  proposal tools.
- Without a provider the deterministic assistant answers edit requests read-only, except a request
  for a drawing (below).

With controlled CAD editing on (`MODELRYX_CAD_EDITING_ENABLED`), Ask Modelryx can prepare
`edit_cad_parameter` for one eligible parameter or material on a FreeCAD, Inventor, Solid Edge
or SolidWorks part. For a standalone SolidWorks part, editable parameters include driving
dimensions and verified literal global variables. AutoCAD supports a title block value
(`target_id` `title-block`, `parameter` = the tag, `text` = the new value) or a parameter.
Confirming starts the CAD worker on a working copy. The designer then reviews the result
and confirms saving it as a new version or revision. See [Controlled CAD editing](../workers/cad-editing.md).

`make_drawing` adds a [drawing page](../workers/cad-editing.md#drawing-of-a-part) to a FreeCAD part, if
the worker offers `drawing.create`. "Make a drawing of this part", with the part open, or "Make a drawing
of PART-000123" leaves nothing to decide, so Modelryx prepares the proposal itself
(`assistant/drawing_requests.py`, intent `MAKE_DRAWING`), also without a provider. Other wordings, such as
"with tolerances" or "of the bracket", go to the model, which has the tool `propose_drawing`. An item
number that is not found is never replaced by the part that is open. The confirmation carries `local_date`,
the day where the user is, for the title block.

`create_part` builds a [new part from a form](../workers/cad-editing.md#new-parts-from-a-form), if a worker
offers `part.create`. "Make a 100 x 60 x 10 mm plate with a 6 mm hole in every corner" (intent `NEW_PART`,
`assistant/part_requests.py`) does not go through the question loop. It needs a provider, and works like this:

1. The model gets the user's messages about this part and one tool, `fill_in_part_form`. It fills in the shape,
   the sizes and where the holes are. It never writes program code or the text of the answer.
2. Modelryx looks up every size in the user's own words, with units. **A main size that they did not write is
   asked for, also if the model made one up**: the sizes of the shape, the diameter of a hole, and the size and
   depth of a pocket (or the size of a slot). A small one is used but marked "assumed": positions, corner
   radii, and clearance holes and counterbores for screws (ISO 273 medium, DIN 974-1).
3. Modelryx works out holes in the corners and in rows, and checks the form as the worker does. The model can
   correct its mistakes, in at most 3 calls. A problem that comes from the user's own sizes is shown to them.
4. The proposal lists every size. The next message can answer the question or correct the part ("No, make it
   120 wide"); a correction withdraws the proposal before it.

After **Confirm**, the CAD worker builds the part as a part draft with the ID of the proposal. It is no Item until
somebody checks it in. Requests are recognised in English only.

`python -m modelryx.assistant.part_evaluation --cases tests/ai_eval/new_part_eval_v1.json` (from `server/`) measures
the configured model with 30 descriptions. It makes about 35 paid calls and needs no database.
