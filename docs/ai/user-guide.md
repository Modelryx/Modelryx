# Ask Modelryx user guide

Ask Modelryx answers questions about the engineering data you can read in Modelryx: parts,
assemblies, revisions, BOMs, where-used, CAD features and processing results. It is read-only.
It never changes, releases, deletes or exports records, and it never runs CAD operations.

## Where to ask

- **Any page:** select the **Ask Modelryx** box in the top bar, or press Ctrl+K (Cmd+K on a
  Mac). On a wide screen the pane docks beside the page and stays open as you move between
  pages; on a narrower one it opens over the page. The pane knows what the page shows: the open
  item and revision, whether it is an assembly, and the component selected in the 3D viewer.
  With nothing open it answers library-wide questions.
- **Full size:** the **Ask Modelryx** page (`/ai`) shows the same conversation.
- **What can I ask?** The panel's **Guide** button lists the questions below; select one to ask it.
- **History** reopens or deletes your earlier conversations. **New** starts a fresh one.
  Conversations are private to you and expire after a period without new questions.

Moving to another page keeps the conversation; each question uses the page it was asked on.

## Questions you can ask

Every question in these tables works without an AI provider. Replace `PF-100` with a real part
number. A test runs each one against the assistant, so the list stays accurate.

### Anywhere

| Ask | What you get |
| --- | --- |
| "Find aluminum parts heavier than 2 kg" | Matching parts, with the filters that were applied |
| "Find parts with holes" | Parts with recorded holes, plus the assemblies that use them |
| "Which parts are made of stainless steel?" | A library search on material |
| "Find parts without material" | Parts that have no recorded material |
| "Which released assemblies use PF-100?" | Released parent assemblies and quantities for each revision of PF-100 |
| "What material is PF-100 made of?" | Opens PF-100's current revision and answers about it |
| "Which gearbox covers have a gasket groove?" | Revisions whose indexed text (names, descriptions, notes, metadata) matches; if nothing matches, suggested questions |

### With a part or assembly open

| Ask | What you get |
| --- | --- |
| "Summarize this item" | Part number, name, revision, state and key metadata |
| "What material is this?" | The recorded material, or a note that none is recorded |
| "Show revision history" | Every revision you can read, newest first |
| "What changed from the previous revision?" | Metadata and file differences, and the recorded reason if there is one |
| "Which current assemblies use this revision?" | Parent assemblies, direct and indirect |
| "Which released assemblies use this revision?" | The same, limited to released assemblies |
| "What is affected if I change this revision?" | Current and released assemblies that use it, open engineering changes, pending approvals, checkouts and newer revisions, with a coverage note |
| "Does this part have holes?" | Recorded hole count and diameters, or "unknown" when the CAD data has no feature record |
| "How many fillets and chamfers are there?" | Each feature counted on its own |
| "Find similar parts" | Parts with similar recorded metadata (needs the AI index) |
| "Find parts with a similar shape" | Parts (not assemblies) whose recorded geometry has a similar form at any size, with a shape score; add "and similar size" to keep parts within 25% of its size |
| "Which tolerances are on this part?" | Geometric tolerances and toleranced dimensions from its drawing and from its 3D model, if the CAD system [placed them there](../architecture/model-pmi.md) (PMI). Name a kind to get only that: "which flatness tolerances are there?" |
| "What tolerances are on the drawing?" | Toleranced dimensions and GD&T frames recorded from its Inventor or AutoCAD drawing, with the verified tolerance count; ask "Is there an 8 mm dimension?" to check one value |
| "Show the drawing notes" | The notes text recorded on its drawing (ask for the title block the same way) |
| "Why did validation fail?" | The failed stage, recorded errors, source files and what to fix |
| "How do I fix this?" | Numbered fix steps for the failure or the metadata issues, written for its CAD application (for example Rebuild All and Pack and Go in Inventor, AUDIT in AutoCAD), saying when an administrator must act |
| "Anything unusual about this part?" | What Modelryx noticed after upload: a likely duplicate nobody has reviewed yet, a part with no material, or a hole/thread/fillet count or material that differs from most parts with a similar shape and size; the same notes appear on the revision Overview |

### With an assembly open

| Ask | What you get |
| --- | --- |
| "What components are in this assembly?" | The BOM with quantities and component revisions |
| "Export the parts list" | A button that saves the BOM as an Excel file; say "as CSV", "the structure", "the direct components" or "of revision B" for another file. It also works with an item number: "Export the parts list of ASM-1001" |
| "How many holes are in this assembly?" | Holes in all components, multiplied by quantity |
| "Highlight all bearings" | Selects matching parts in the 3D view |
| "Isolate all bearings" | Shows only matching parts |
| "Highlight modified components" | Selects components added or changed since the previous revision |
| "Which parts are not released?" | Counts and selects them, also "obsolete", "in approval" or "without material" |
| "Show everything made of steel" | Selects parts by their material |

Name parts by their name in the 3D model, item number, name or class, also several kinds at once:
"isolate the bolts and the pin". Parts inside subassemblies are found too. "Highlight" and "Isolate" also
work for the bodies of a single part.

Below the answer you see whether the parts are shown. **Undo** returns to the view before that answer,
also when you asked for more since. While you write a note or measure, the view does not change until
you press **Show in 3D**.

### In the 3D view of a part or assembly

| Ask | What you get |
| --- | --- |
| "Hide the bearings" | Hides matching parts. "Show everything" brings them back |
| "Cut through the middle" | A section view, also "along X" or "through the bearing" |
| "Explode it" | The exploded view, also "by 30%". "Put it together" closes it |
| "Color by release state" | [Colors](../architecture/model-colors.md) by release state, material, class or standard status |
| "Look from the top" | Turns the model, also "isometric view" or "fit all" |
| "Check for clashes" | Finds parts that take up the same space, also "does the bolt overlap the cover?" |
| "Show the position tolerances" | Lists them and shows only these on the model, also "show the dimensions", "show the datums" or "show the PMI" for all. "Hide the PMI" switches them off |
| "Which views does the CAD file have?" | Lists the [views from the CAD file](../architecture/model-cad-views.md). "Show view MBD_B" opens one, with its direction, cut, dimensions and tolerances, and "which tolerances are in view MBD_B?" or "in this view?" says what is in one |

Say several things at once: "isolate the bolts and look from the top". That is one step with one
**Undo**. "Hide these" and "cut through this part" are about the parts you have selected. "Show what
ECO-12AB affects" selects the parts of an assembly that are in an engineering change; the beginning of
its number is enough. "Reset the view" shows the model as it was when you opened it.

With an AI provider you can also ask in your own words, and refer to what is there: "cut a bit further to
the left", "get rid of those for a moment", "the housing is in the way".

### With a component selected in the 3D viewer

| Ask | What you get |
| --- | --- |
| "What is this selected component?" | Its part number, revision, quantity and reference designator |
| "Where else is this selected component used?" | Other assemblies that use it |

### Follow-up questions

Short follow-ups build on the previous answer in the same conversation:

- "Now only the released ones" or "only the steel ones" after a search
- "What about rev A?" after a question about one item
- "What about PF-200?" to ask the same question about another part
- "Where is it used?" after a question about one part

The answer starts with a line that says how the follow-up was read, for example
*Follow-up: refined your previous search with "only the steel ones".*

## With an AI provider configured

When your administrator connects a chat model, the assistant can also answer questions that
combine steps or are worded freely, for example:

- "Find aluminum parts heavier than 2 kg and list the released assemblies that use them"
- "Which of those is the lightest?" (after a search)
- "Which assemblies use aluminum housings?" (by description instead of part number)
- "What torque do we use for the gearbox bracket fasteners?" or "Is there a known issue with
  these housings?" (answered from published procedures, standards, known issues and change
  notices)

The model reads data only through the same read-only tools, with your permissions.

## Preparing changes (designers)

With an AI provider, designers can ask Ask Modelryx to **prepare** three kinds of change:

- An item's name, description or category: "Set the category of this part to Brackets",
  "Fix the description of PRB-100".
- A draft engineering change: "Open a change request to thicken the web of this bracket".
- A review request for a revision you created: "Submit this revision for review", "Send
  PRB-100 for approval with the comment 'ready for release'".

The answer shows a card with exactly what will change (the current and new values, the
change's title, reason and affected revisions, or the reviewers, approvals needed and comment) and **Confirm** and **Cancel** buttons. Nothing
changes until you press **Confirm**. If the record changes in the meantime, or 15 minutes
pass, the card says so and nothing is applied: ask again. A draft change is created but not
submitted; submit it from the Engineering Changes page when it is ready. Every confirmed change
is recorded in the audit log with the proposal it came from.

When your administrator has switched on [controlled CAD editing](../workers/cad-editing.md),
you can also ask for a FreeCAD part change with the part open: "Change the pad length to 12 mm",
"Make the hole diameter 12", "Set the material to Steel". **Confirm** lets FreeCAD apply it to a
working copy; **Follow the CAD change** opens the revision's edit panel, where you review the
result and save it as a new version or revision.

You can also ask for a drawing of a FreeCAD part: "Make a drawing of this part" with the part open, or
"Make a drawing of PART-000123". This works without an AI provider too. After **Confirm**, **Follow the
drawing** opens the panel where you wait for the drawing, review it and save it. The sheet always has the
same content; add anything else in FreeCAD.

With an AI provider you can also describe a new part: "Make a 100 x 60 x 10 mm plate with a 6 mm hole in every
corner". Modelryx makes plates, blocks, L brackets, U channels and discs, with holes, threads, pockets and
slots. It asks for main sizes that you did not give, and marks small ones that it chose as **assumed**. Check them
all before **Confirm**, or say what to change: "No, make it 120 wide". When the part is built, **Look at
it and check it in** shows it in 3D with its sizes. **Continue to check-in** takes it to the check-in page, where you
give it a number and a project. Until then it is no Item, and it is deleted after 7 days.

## Reading an answer

- **Progress.** While an answer is worked out, the panel says what Modelryx is doing ("Searching
  parts", "Checking assembly usage (2 of 12)"). With an AI provider, the answer appears as it is
  written; the checked answer replaces it when it is done. **Stop** cancels the question, saves
  nothing, and leaves the question in the box so you can change it and ask again.
- **Links** under the answer open the items and revisions it used. Check them before you make an
  engineering decision.
- **Citations** such as `[T1]` point to the evidence behind a statement. If a cited statement does
  not match its evidence, the answer says so in a warning. With an AI provider, statements such
  as counts and comparisons are also checked by the model against their evidence.
- **Knowledge sources** under the answer list the procedures, standards, known issues and change
  notices it cites, with their section. A draft source is labelled "(draft)": it is not yet
  approved.
- **Warnings** tell you when results are partial, truncated, unknown or could not be checked.
  "Unknown" never means zero.
- **Try asking** buttons appear when a question could not be answered; they offer phrasings that
  work where you are.
- **Report or correct this answer** sends a private correction. You choose whether
  administrators can see it.
- **Company words.** If your organization's glossary defines a word, such as "SS" for stainless
  steel, search reads it that way and the answer says so ("Organization glossary: read "ss" as
  "stainless steel"."). Shared corrections of searches help administrators add such words.
- **Preview** next to the Ask Modelryx title means it is still in its pilot: its accuracy has not
  yet been signed off for your deployment. Check important answers against their cited sources.

## What it can't do

- Change anything on its own. It can only prepare the changes above for you to confirm; releases,
  approving or rejecting reviews, emergency reviews, lifecycle changes, deletes, exports and CAD
  operations stay manual.
- Guess: missing material, missing feature data and unrecorded change reasons are reported as
  missing.
- Show records you cannot open elsewhere in Modelryx.

For administrators: [providers](providers.md) and [tools](tools.md) explain how to connect a
model; [assistant](assistant.md) describes the full behavior.
