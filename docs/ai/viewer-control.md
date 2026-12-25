# Ask Modelryx controls the 3D view

**Status:** built. The table below works with fixed phrases, without an AI provider. With one, the
[wording is free](#free-wording-with-an-ai-provider). The [evaluation](model-evaluation.md) has results for
one model.

Ask Modelryx shows and hides parts, cuts, explodes, colors and turns the model, and finds parts by what
Modelryx knows about them: "isolate all bearings", "cut through the bearing", "which parts are not
released?", "show what ECO-12 affects".

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. May the assistant change the view without asking? | Yes. Only the picture changes, nothing is stored. Every answer that changes it has **Undo** | It answers with a button **Show in 3D**, and nothing moves until the user presses it |
| 2. What may it do? | Everything that changes only the picture: select, isolate, hide, show, cut, explode, color, turn, fit | Also save views and write notes, after a confirmation as for other [prepared changes](controlled-actions.md) |
| 3. What does the AI provider see? | The question, the names of matching parts, and what the view is set to. No picture of the model | A picture as well. It could then answer "what is this part next to the pump?", but the shape of your product leaves the company if the provider does |

For decision 2, saving views and notes can follow later on the same base.

## What people can ask

| Ask | What happens |
| --- | --- |
| "Show the bolts", "highlight BRK-200" | The parts are selected and brought into the picture |
| "Isolate the bearings", "hide the housing", "show everything" | Other parts, or these, are hidden; or all are shown |
| "Hide these", "cut through this part" | The same with the parts that are selected in the view |
| "Cut through the bearing", "cut along X", "remove the cut" | A section through the middle of the part or the model |
| "Explode it", "put it together" | The exploded view |
| "Color by material", "show the CAD colors" | [Coloring by data](../architecture/model-colors.md) |
| "Look from the top", "fit all", "reset the view" | The standard views, or the model as it was opened |
| "Which parts are not released?", "show the obsolete parts", "show everything made of steel" | An answer with the number of parts, and these parts selected |
| "Show what ECO-12 affects", "highlight modified components" | The parts of the open assembly whose items are in the change, or that differ from the previous revision |
| "Check for clashes", "does the bolt overlap the cover?" | The [clash check](../architecture/clash-check.md) of all parts, of some with all others, or of two kinds. The page does it, and shows the result below the answer |
| "Show the position tolerances", "show the PMI", "hide the PMI" | The [dimensions and tolerances](../architecture/model-pmi.md) on the model: only these, all, or none. The answer lists them too |
| "Show view MBD_B", "show the position tolerances in view MBD_B" | A [view from the CAD file](../architecture/model-cad-views.md): its direction, its cut and its dimensions and tolerances, or only these of them |
| "Isolate the bolts and look from the top" | Both, in one step with one **Undo** |

These phrases work without an AI provider, like the other fixed questions. Every piece of a sentence must
be understood (`assistant/view_requests.py`). Otherwise the sentence is not about the view, and the other
question types get their turn: "show the drawing notes" is still about the drawing.

## Finding the parts

The server finds the parts (`services/viewer_parts.py`):

- Parts are found by the names in the **3D file** as well as by item number, name, class and reference.
  Assemblies without a parts list in Modelryx, such as ASM-000003 and ASM-000004 in the development
  database, can be controlled too, and so can the bodies of a single part.
- Lines inside subassemblies are found through the [links](../architecture/model-colors.md#linking-comes-first)
  that coloring uses.
- Up to 2,000 parts. A subassembly counts as one, and what is inside it is not counted again.
- Several kinds at once: "isolate the bolts and the pin". If one of them matches nothing, the others
  are shown, and the answer says which one is missing.
- If the user may not read a component, the whole parts list is closed, as everywhere else. Then only
  the names in the 3D file count, which the preview shows anyway.

What Modelryx knows about the parts is that of today, as for coloring:

- **State:** released, not released, in work, in approval, approved, superseded or obsolete; for standard
  parts also preferred and restricted. "Obsolete" finds both obsolete revisions and obsolete standard
  parts.
- **Material:** from the 3D file, otherwise from the metadata of the item. "The steel bolts" also works.
- **Without** a material or a class.
- **Engineering change:** the parts whose items are in it. The beginning of its number is enough if no other
  readable change begins with it. A change with an item that the user cannot read does not exist for them.

State, material and class are those of single parts. If a subassembly itself is not released, the answer
says so, but it is not selected as a whole, because the parts inside can be released.

A word like "working" can also be part of a name. It is a state only after "are", or when no other name is
there: "working parts", but not "working cylinder".

The answer holds the IDs of the parts in the 3D file. If a name matches nothing, nothing changes, and the answer
says so and names a few parts that exist. If a name matches different kinds of parts, for example "pin"
for `Pin` and `Pinion`, whole words win over parts of words. A line of the parts list without a clear
3D part is named in the answer.

## Dimensions and tolerances

"Show the position tolerances" is answered like a
[question about them](assistant.md#drawing-and-pmi-questions-l2), with the list of values. If the page has a 3D
view, the answer also shows them there. A single one turns the model so that it can be read. The panel next to the
model then lists only these, with a button **Show all**.

These kinds are known: dimensions, also only those with a tolerance, basic ones, diameters, radii and angles;
geometric tolerances, all or by their kind, such as flatness or runout; datums; and "CAD notes". "Show the notes"
does not mean them, because Modelryx has [notes](../architecture/model-notes.md) of its own. A question changes
nothing in the view: "which tolerances are on this part?" only lists them.

### Views from the CAD file

A sentence has to say "view", because the names are free text: "show view MBD_B", "open the MBD_B view". Capital
letters, spaces, "_" and "-" do not matter, and a part of a name is enough if only one view has it. If there is no
such view, the answer names those that exist. "Top view" and the like are still the standard views; "CAD view top" is
one with this name. "Which tolerances are in view MBD_B?" and "what is in view MBD_B?" list what is in it and leave the
picture alone, "in this view" means the open one, and "which views does the CAD file have?" lists them all
(`assistant/cad_views.py`).

## The rules

- **One step, one undo.** The view before the answer is kept. **Undo** below the answer returns to it,
  also after several answers, back to the first. **Show again** repeats an undone step. When the model
  is closed or loaded again, there is nothing left to undo.
- **The answer says what was done, not what was meant.** The server cannot know whether the page shows
  the parts. So the page adds a line below the answer: "Shown in the 3D view", with the number of parts
  that have no shape there, or why nothing was changed.
- **The user goes first.** While a note is being written, a place is being chosen or something is being
  measured, the change waits behind a button **Show in 3D**.
- **Only the open model.** If another tab of the revision is open, the 3D preview is opened. The
  assistant does not open another item to show something there, and leaves older versions alone. If the
  revision has a newer version than the page, the answer asks to reload.
- **Only typed actions.** The model calls one tool with fixed fields. The server checks every field and
  finds the parts itself. Text from the model never reaches the viewer.
- **Read access** is that of the parts list and the preview, as everywhere else.

## Cutting through a part

"Cut through the bearing" needs the place of the bearing, which only the viewer knows. The server
therefore sends the part and, if it was named, the axis. The viewer puts the cut through the middle of the
part, and removes the half that faces the user. Without an axis it takes the one of X, Y and Z that faces
the user the most; in a view from a corner, X. Of several parts, the cut goes through as many as it can.
"Cut along X" is the same as **Cut across X** in the toolbar.

## How it is built

There is one action:

```json
{
  "type": "SET_VIEW",
  "snapshot_id": "…",
  "show_all": false,
  "parts": [{"ids": ["root/12", "root/13"], "selected": false, "do": "isolate"}],
  "section": {"axis": "x", "through": {"ids": ["root/12"], "selected": false}},
  "explosion": 0.5,
  "color_by": "release",
  "look_from": "top",
  "fit": true,
  "cad_view": "MBD_B",
  "pmi": {"ids": ["pmi-110"]},
  "clashes": {"first": {"ids": ["root/12"], "selected": false}, "second": null}
}
```

What is `null` stays as it is. `do` is `select`, `isolate`, `hide` or `show`; several can follow each other.
With `selected`, the page takes what is selected in the view. `section` can be `"off"`, `explosion` 0
puts the model together, and `color_by` can be `"cad"`. `section` also takes a `position`, a `move` or `flip`,
which only an AI model asks for. `pmi` shows these dimensions and tolerances on the model, without IDs all of
them, and `"off"` hides them. `cad_view` opens a view of the CAD file before everything else, with all of its
annotations, or with `pmi` only these. `clashes` starts the clash check: `first` against `second`, without
`second` against all others, and without both for all parts. Answers in the history keep their text and
change nothing.

`front/src/assistant/viewerSteps.ts` keeps the steps of the open conversation and hands them to the
model when it is ready. `front/src/pages/useAssistantSteps.ts` carries them out and remembers the
[view state](../architecture/model-views.md) before each. `ViewerStepStatus.tsx` is the line below the
answer.

## Free wording with an AI provider

With a [provider](providers.md), a request that the fixed phrases do not understand completely goes to the
model: "cut a bit further to the left", "get rid of those for a moment", "the housing is in the way". So
does a name that matches nothing, because the user may call the part something else. Fixed phrases that are
understood stay fast and cost nothing. If the provider does not answer, the part that the fixed phrases
understood is done.

The model gets one tool, `set_3d_view` (`assistant/view_tool.py`), only on a page with a 3D view and if the
revision has a preview. Its fields are those of the action, but parts are described, not listed: by
names, release states, standard status, materials, engineering change, or as what is selected. The server
finds them as for the fixed phrases. A cut can also be moved `left`, `right`, `up`, `down`, `nearer` or
`farther`, as the user sees it; the viewer translates that to the axis of the cut, because the model does
not know from where the user looks. With `check_clashes` the model starts the clash check, but it does not
get the result; it can only say that the result is below the answer. With `show_pmi` it names kinds of
dimensions and tolerances, and gets their number and up to 20 of their texts. With `show_cad_view` it opens a view of
the CAD file by its name. Several calls for one answer become one step with one **Undo**. The
tool is not part of the [MCP server](mcp-server.md), which has no viewer.

What the provider gets, besides the question and earlier requests:

- what the view is set to: the cut, how far it is exploded, what it is colored by, whether dimensions and
  tolerances are shown, and the number of selected parts with the names of up to 20 of them;
- the names of the views in the CAD file, up to 50, and which one is open;
- for each request, how many parts match and up to 20 of their names, never the names of others.

It gets no picture and no IDs from the 3D file. To look for another name, the model can read the parts list
with `get_bom`, as for other questions.

## Order of work

1. **Built.** The new action in the viewer, with **Undo**, for highlight and isolate, and with the
   better way to find parts.
2. **Built.** The fixed phrases for cutting, exploding, coloring, turning, and finding by data.
3. **Built.** The tool for the AI provider, with cases in the [evaluation set](model-evaluation.md).

## Not included

- Saving views, writing notes, and measuring.
- Animations and tours through a model.
- Control of the revision comparison and of drawings.
- Questions about the shape itself, such as "is there room for a wrench?".
