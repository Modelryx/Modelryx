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

Lifecycle changes, release, archiving, deletion, approvals and submitting a change for
review are not actions: they stay manual in their own pages. `GET /api/v1/ai/actions/tools`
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
`engineering_change.created`, ...) carries `ai_action_proposal_id`.

```bash
python -m modelryx.actions.audit_check
```

reports every audit row with an `ai_action_proposal_id` whose proposal does not exist, was
never confirmed, was confirmed by another user, or was confirmed after the write. It exits
1 on any finding; the L4 release gate is zero findings. Per-action acceptance tests are in
`server/tests/test_ai_controlled_actions.py`.

## Next

Ask Modelryx proposes these actions from a conversation ("set the category of PRB-100 to
Brackets", "open a change request for the cracked web") and shows the preview with
**Confirm** and **Cancel**. CAD editing beyond FreeCAD builds on the deferred CAD session
track.
