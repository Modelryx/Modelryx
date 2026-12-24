# Ask Modelryx controls the 3D view

**Status:** step 1 of the [order of work](#order-of-work) is built: finding, highlighting and isolating
parts, with **Undo**. Steps 2 and 3 are planned.

Ask Modelryx highlights and isolates components: "isolate all bearings". It should also cut, explode
and color the model, and find parts by what Modelryx knows about them: "cut through the bearing",
"color by release state", "show what ECO-12 affects".

## Decisions

| Question | Decision | Not chosen |
| --- | --- | --- |
| 1. May the assistant change the view without asking? | Yes. Only the picture changes, nothing is stored. Every answer that changes it has **Undo** | It answers with a button **Show in 3D**, and nothing moves until the user presses it |
| 2. What may it do? | Everything that changes only the picture: select, isolate, hide, show, cut, explode, color, turn, fit | Also save views and write notes, after a confirmation as for other [prepared changes](controlled-actions.md) |
| 3. What does the AI provider see? | The question, the names of matching parts, and what the view is set to. No picture of the model | A picture as well. It could then answer "what is this part next to the pump?", but the shape of your product leaves the company if the provider does |

For decision 2, saving views and notes can follow later on the same base.

## What people can ask

Built so far: showing, highlighting and isolating parts, and highlighting modified components. The
rest comes with steps 2 and 3.

| Ask | What happens |
| --- | --- |
| "Show the bolts", "highlight BRK-200" | The parts are selected and brought into the picture |
| "Isolate the bearings", "hide the housing", "show everything" | Other parts, or these, are hidden; or all are shown |
| "Cut through the bearing", "cut along X", "remove the cut" | A section through the middle of the part or the model |
| "Explode it", "put it together" | The exploded view |
| "Color by material", "show the CAD colors" | [Coloring by data](../architecture/model-colors.md) |
| "Look from the top", "fit all" | The standard views |
| "Which parts are not released?", "show the obsolete parts", "show everything made of steel" | An answer with the number of parts, and these parts selected |
| "Show what ECO-12 affects", "highlight modified components" | The parts of the open assembly whose items are in the change, or that differ from the previous revision |
| "Isolate the bolts and look from the top" | Both, in one step with one **Undo** |

These phrases work without an AI provider, like the other fixed questions. With one, the wording is
free and can refer to earlier answers: "now hide those", "cut a bit further to the left".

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

The answer holds their IDs in the 3D file. If a name matches nothing, nothing changes, and the answer
says so and names a few parts that exist. If a name matches different kinds of parts, for example "pin"
for `Pin` and `Pinion`, whole words win over parts of words. A line of the parts list without a clear
3D part is named in the answer.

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
part. Without an axis it takes the one of X, Y and Z that faces the user the most, and removes the half
in front.

## How it is built

There is one action:

```json
{
  "type": "SET_VIEW",
  "snapshot_id": "…",
  "parts": {"ids": ["root/12", "root/13"], "do": "isolate"},
  "section": {"axis": "x", "through_parts": true},
  "explosion": 0.5,
  "color_by": "release",
  "look_from": "top",
  "fit": true
}
```

So far it has `snapshot_id` and `parts`, and `do` is `select` or `isolate`. The other fields come with
step 2 and are optional; `do` can then also be `hide` or `show`, and `section` and `color_by` can be
`null` to switch them off. Answers in the history keep their text and change nothing.

`front/src/assistant/viewerSteps.ts` keeps the steps of the open conversation and hands them to the
model when it is ready. `front/src/pages/useAssistantSteps.ts` carries them out and remembers the
[view state](../architecture/model-views.md) before each. `ViewerStepStatus.tsx` is the line below the
answer.

With step 3, the AI model gets one new tool, `set_3d_view`, offered only while a 3D preview can be
shown. Parts are described, not listed: by words, item numbers, or data such as `material`, `class`,
`standard_status`, `release_state` and `change_number`. The result tells the model how many parts were
found and up to 20 of their names. The tool is not part of the [MCP server](mcp-server.md), which has
no viewer.

The question is then sent with what the view is set to: selected parts, section, exploded view and
coloring. This is what makes "a bit further to the left" possible.

## Order of work

1. **Built.** The new action in the viewer, with **Undo**, for highlight and isolate, and with the
   better way to find parts.
2. The fixed phrases for cutting, exploding, coloring, turning, and finding by data.
3. The tool for the AI provider, with cases in the [evaluation set](model-evaluation.md).

Step 3 needs a run with your provider, which costs tokens.

## Not included

- Saving views, writing notes, and measuring.
- Animations and tours through a model.
- Control of the revision comparison and of drawings.
- Questions about the shape itself, such as "is there room for a wrench?".
