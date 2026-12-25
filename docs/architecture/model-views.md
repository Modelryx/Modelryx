# Saved 3D views

The viewer saves and restores the state (`front/src/viewer/viewState.ts`), the server stores it
(`api/model_views.py`), and the page is `front/src/pages/ModelViews.tsx`.

A saved 3D view keeps what someone is looking at in the 3D preview, so that they or a colleague
can return to exactly that picture: "the crack is behind the left bracket, cut at 62 mm". Notes
pinned to a part, the next step of the 3D review work, will be attached to these views.

The name in the interface is **3D views**, and in code `model_views`. "Saved views" is already
used for table layouts in the Library (`ui_saved_views`).

## What a view keeps

| Kept | How |
| --- | --- |
| Camera | Direction, up axis, perspective or parallel. The target (from the middle of the model) and the size of the picture (the largest ball around the target that fits) are shares of the model's diagonal. `top` is the upper side of the screen, only if the model was turned so that it does not stand upright |
| Section | Axis, position as a share of the model, and which side is removed |
| Exploded view | Distance from 0 to 1 |
| Parts shown | The hidden parts, or the only visible ones, whichever list is shorter |
| Display | Shaded, edges, metal or wireframe, and transparency |
| Colors | What the parts are [colored by](model-colors.md), not the colors: opening the view shows the data of that day |
| PMI | Whether [dimensions and tolerances](model-pmi.md) are shown, also with the hidden ones, or only those of a [view from the CAD file](model-cad-views.md), by its name (`cadView`) |
| Selection | The selected parts |
| Measurements | Type and points, in meters. A round edge is kept as its center, axis and angle, and a freeform edge as up to 49 points and its length |

Theme, other open panels and measuring units stay as each user has them.

Shares are used instead of coordinates because a preview can be generated again with a different
scale. The STEP worker's change from millimeters to meters would have broken every stored
camera position.

## Versions

A view belongs to a revision and to the content version (snapshot) it was made on. It always
opens with that version by default, so a view cited in a review keeps showing what was reviewed.
A newer version adds the action **Try on the current version**, which follows these rules:

| Part of the view | On another version |
| --- | --- |
| Camera, section, exploded view, display | Applied |
| Hidden and selected parts | Matched by occurrence ID. Parts that no longer exist are counted: "2 parts are not in this version" |
| Measurements | Left out, with a message. The points may no longer be on the part |
| View from the CAD file | Found by its name. If there is none, the usual dimensions and tolerances are shown, with a message |

Measurements are also left out when the preview of the same version was generated again, because
the new surface can differ. The view stores the checksum of the preview file to notice this.

A view does not change the revision, so views can be added to released revisions.

## Who can do what

| Action | Who |
| --- | --- |
| See a shared view | Everyone who can read the revision |
| See a personal view | Its owner only, administrators included |
| Save a personal view | Everyone who can read the revision |
| Share a view | `item.author` or `revision.review` |
| Rename, update or delete | The owner; administrators can delete shared views |

Every request first checks read access to the revision and answers `404` without it, as
described in [read access](../security/read-access.md). Creating, sharing and deleting shared
views is written to the audit log as `model_view.*`.

## Data

Migration `0013` adds one table:

| Column | Notes |
| --- | --- |
| `id` | |
| `revision_id` | |
| `snapshot_id` | The content version |
| `preview_sha256` | Checksum of the preview the view was made on |
| `owner_id` | |
| `scope` | `PERSONAL`, `SHARED`, or `REVIEW` for the copy in an approval request |
| `approval_request_id` | Only for `REVIEW` (migration `0014`) |
| `name` | Up to 100 characters; unique per revision among shared views, and per owner among personal ones |
| `description` | Optional, up to 2,000 characters |
| `state_json` | The view itself, with a `version` number for later changes |
| `created_at`, `updated_at` | |

Permanent deletion of an item or revision also deletes its views (`ON DELETE CASCADE`). Archiving
an item keeps them.

`state_json` is checked field by field and unknown fields are refused. Limits: 256 KB per view,
2,000 part IDs, 50 measurements, and for each revision 100 personal views per user and 200 shared views. A
hidden assembly is stored as one ID instead of all its parts, so large assemblies fit.

```json
{
  "version": 1,
  "camera": {"direction": [0.58, -0.58, 0.58], "target": [0, 0, 0], "size": 1.2,
             "projection": "perspective", "up": "z"},
  "section": {"axis": "x", "position": 0.62, "flipped": false},
  "explosion": 0,
  "parts": {"hidden": ["model/Housing:1"]},
  "display": {"mode": "shaded-edges", "transparency": 0},
  "selected": ["model/Bracket:2"],
  "measurements": [
    {"type": "distance", "points": [[0.01, 0, 0], [0.04, 0, 0]]},
    {"type": "diameter", "points": [[0.02, 0, 0]],
     "circle": {"center": [0.01, 0, 0], "normal": [0, 0, 1], "sweep": 6.283185307}}
  ]
}
```

## API

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/revisions/{id}/model-views` | Shared views, copies in approval requests, and the caller's own, without the state |
| `POST /api/v1/revisions/{id}/model-views` | `{name, description?, scope, snapshot_id, state}` |
| `GET /api/v1/model-views/{id}` | One view with its state |
| `PATCH /api/v1/model-views/{id}` | `{name?, description?, scope?, snapshot_id?, state?}`; a new state needs the version it was made on |
| `DELETE /api/v1/model-views/{id}` | |

The list also says whether the caller `can_share`. Every view has the owner's name, its
`version_number`, `can_edit`, `can_delete`, and `same_preview`, which is false when the preview of
its version was generated again. The server sets `preview_sha256` from the stored preview.

Errors: `404` for anything the caller may not see, `403` for a missing permission, `409` for a name
that is taken, a full list or a version without a 3D preview, and `422` for a malformed view.

## Interface

- A **Views** button in the 3D toolbar opens a list: shared views first, then your own, with
  owner, date and version. A click opens a view; **Save view** asks for a name and whether to
  share it.
- The open view is named above the model. After the user turns or changes something, it says
  "changed" and offers **Reset** and, for the owner, **Update**.
- The page address names the open view, so reloading and the back button work. It leaves the version
  out while the current one is shown.
- **Copy link** gives `…?section=preview&version=…&view=…`, always with the version of the view.
  Whoever opens it sees the view if they can read the revision. A personal view cannot be linked;
  the button offers to share it first. Browsers copy only over HTTPS or on `localhost`; otherwise the
  link is shown to be copied by hand.
- If the CAD file has [views of its own](model-cad-views.md), they are in a group at the top.
- An approval request can be sent with views. It keeps its own copies, which are listed under
  **In approval requests**; see [notes and approval requests](model-notes.md).

## Not included yet

- Notes pinned to a part, and drawing on the view (next step of 3D review).
- Small pictures in the list. They need image storage and upload checks; names are enough to start.
- Views on the revision comparison page and for drawings.
- Ask Modelryx opening or creating views.
