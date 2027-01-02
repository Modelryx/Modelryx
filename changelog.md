# Changelog

Changes for the first public release are tracked under Unreleased. Package versions
currently identify the development series as 0.1.0; a public release version and
date have not yet been assigned. Earlier pre-publication notes were development
summaries, not evidence of a shipped 1.0.0 release.

## [Unreleased]

### Added

- **Change requests with approval stages**: everybody can ask for a change of one or more items, under **Change requests** or
  **More > Request a change** on a revision. Reviewers approve it in stages that an administrator sets under
  **Administration > Change requests**, then a change order is made from it. The page lists what is affected, with an AI
  summary whose statements name their facts. **Upgrade the database** (revision 0024).
  See [engineering changes](docs/development/engineering-changes.md#change-requests).
- **Restricted and obsolete parts in use** (part classification C4): **Release revision** and the change order page list
  restricted or obsolete standard parts at any level, with a preferred or approved replacement of the same sizes when one
  is known. The release is still possible, and its history records how many there were. The **Insights** of such a part,
  and of an assembly that uses them, say so too. See
  [part classification](docs/architecture/part-classification.md#restricted-and-obsolete-parts-in-use-c4).
- **ISO/DIN starter class tree**: **Administration > Classification > Add ISO/DIN starter classes** adds 28 classes for
  screws, nuts, washers, pins, retaining rings, bearings, keys and O-rings, with their attributes. Existing classes are
  kept. Classification suggestions now also match the standard numbers in a class name, such as "ISO 4762 M6x20".
- **Emails and webhooks**: Modelryx can email people when a review is requested, a revision is released, or processing or a
  check-in fails, and call other programs with a signed webhook. Releases and failures are new in the web app's notifications
  too. Set a mail server in `.env`, and webhooks under **Administration > Notifications**; both are off until then. People
  enter their address and choose topics under **My account**. **Upgrade the database** (revision 0023).
  See [notifications](docs/operations/notifications.md).
- **Import of items from Excel or CSV**: **Import** on the Library page adds existing parts and assemblies with their
  properties, up to 10,000 in one file, and can change items that are already there. The list is checked first and shows
  what is new, what will change and what has a problem. Imported items are in the Library for everybody, also before
  they have a CAD file. A file from **Export** can be changed in Excel and imported. Database migration `0022`.
  See [import of items](docs/architecture/item-import.md).
- **Warning before a release with components in work**: **Release revision** and the page of a change order list the
  components, at any level, that are not released. The release is still possible, and its history records how many there were.
- **STEP files from FreeCAD**: the FreeCAD worker makes a STEP file of every part and assembly, for suppliers and other
  CAD programs. It has what the preview shows, without hidden parts, and is listed under **Artifacts**.
  **Re-register the FreeCAD worker** after rebuilding it; until then Modelryx sends it no jobs.
  See [STEP files](workers/freecad/README.md#step-files).
- **Sizes of a FreeCAD part**: a part with a configuration table has **Model > Sizes**, with the dimensions, weight and
  STEP file of every size. Select sizes there to make an Item of each. **Update the server first**, then rebuild and
  re-register the FreeCAD worker, and generate the preview of existing parts again. See
  [Sizes](workers/freecad/README.md#sizes).
- **STL and 3MF files from FreeCAD**: the FreeCAD worker makes both of every part with a solid, for 3D printing. They
  are listed under **Artifacts**. Update as above. See [Files for 3D printing](workers/freecad/README.md#files-for-3d-printing).
- **Weight of FreeCAD parts with a material**: the weight now uses the density of the material that was chosen in FreeCAD.
  Before, it was missing. Rebuild the FreeCAD worker and generate the metadata again.
- **Holes of FreeCAD parts**: circles in the sketch of a pad or pocket are listed as holes, with diameter, count and
  depth, so that a search finds them. Copies made by a pattern or mirror count too. Before, only a pocket with one circle counted. Rebuild the FreeCAD worker and
  generate the metadata of existing parts again.
- **Drawing of a FreeCAD part**: **More > Make drawing** adds an A3 sheet with views, overall size, holes, slots, pockets and radii, to review
  before it is saved. Later edits in Modelryx make it again, and their review page shows it. You can also ask
  Ask Modelryx "Make a drawing of this part", with or without an AI provider.
  **Update the server first**, then rebuild and re-register the FreeCAD worker. See
  [Drawing of a part](docs/workers/cad-editing.md#drawing-of-a-part).
- **New FreeCAD parts from a description**: ask Ask Modelryx "Make a 100 x 60 x 10 mm plate with a 6 mm hole in every
  corner". It asks for missing main sizes, marks small ones it assumed, and builds the part after **Confirm**. This
  needs an AI provider. The page of the part shows it in 3D with its sizes, and **Continue to check-in** makes it an
  Item, or finds an Item with the same shape. The API also takes a form. **Update the server first**, with
  its general worker, then rebuild and re-register the FreeCAD worker. See
  [New parts from a form](docs/workers/cad-editing.md#new-parts-from-a-form).
- **Edited FreeCAD parts keep their STEP file and drawing**: a version or revision that was saved from an edit had
  neither until its preview was generated again.
- **Overall dimensions of FreeCAD drawings**: horizontal and vertical extent dimensions are listed with their values, so
  that Ask Modelryx can answer questions about them. Rebuild the FreeCAD worker and generate the metadata again.
- **Configurations of FreeCAD parts and assemblies**: choose a row of a FreeCAD configuration table under
  **Generate metadata & preview**. The preview, metadata, STEP file and drawing then show it. Rebuild and re-register
  the FreeCAD worker. See [Configurations](workers/freecad/README.md#configurations).
- **Drawings inside FreeCAD parts**: drawing pages in the file of a part or assembly are shown with its 3D preview.
  **Open CAD File** no longer takes such a file for a drawing, so an assembly with pages gets its components and parts
  list. Rebuild the worker and the FreeCAD preprocessor, and re-register the worker.
- **FreeCAD 26.3**: the FreeCAD worker runs with 26.3 or, as before, with 1.1.3. Set `MODELRYX_FREECAD_VERSION=26.3` in
  its `.env` and rebuild it, and install 26.3 on the computers of the designers at the same time. **Open CAD File**
  opens each file with the installed release that saved it, or the next newer one, and names a damaged file. See [FreeCAD version](workers/freecad/README.md#freecad-version).
- **Daily backups**: `scripts/modelryx_backup.py schedule` backs up Modelryx every day, puts an encrypted copy into a
  folder on another computer, removes old backups and tests a restore every month. Administrators see the result under
  Operations and get a notification when a backup fails or is overdue. See
  [backup and restore](docs/operations/backup-and-restore.md#back-up-every-day).
- **HTTPS for other computers**: `compose.https.yaml` adds a web server that serves the web app and the API together
  at one HTTPS address, with a certificate of its own or yours. It is off until you set it up; see
  [HTTPS](docs/operations/https.md).
- **Import of standard parts**: **Import parts** on the Standard parts page adds the rows of an Excel or CSV list,
  such as one exported from the library of a CAD system. The list is checked first. A part that is already in the
  library is not added again, but keeps the name that each CAD system uses for it. Imported parts need no CAD file;
  **Add CAD file** adds it later. Reviewers can set the status of several parts at once.
  Update the server together with the web app (migration `0017`).
- **Reuse hints**: the Insights of a part, and Ask Modelryx, say when a preferred or approved standard part with the
  same sizes, or with this name in a CAD system, already exists. No AI provider is needed.
  See [part classification](docs/architecture/part-classification.md#reuse-hints-c4).
- **CAD servers** in Administrator shows when a CAD worker cannot reach the STEP server, or when that refuses its
  key, so that 3D previews are missing although the worker is online. Needs an updated AutoCAD or Inventor worker;
  registrations stay valid.
- The **overview image** of a revision without a 3D model, such as a 2D AutoCAD drawing, is the first page of its
  first drawing. The item inspector in the Library shows it too. Existing revisions need no new preview.
  When processing left no image, the overview gives the reason, such as a STEP server that could not be reached.
- The **overview image** of a 3D model looks like the 3D preview: from the same side, with its colors, edges and a soft
  shadow. Faces no longer shine through each other, and pockets and holes are shown. It also fits the dark theme.
  On the overview page it is smaller, and leaves room for the details and key properties side by side.
  Existing revisions need no new preview; only for files over 64 MB, the image changes with the next one.
  The server now needs `numpy` (BSD 3-Clause). Rebuild the server and the general worker.
- **BOM export**: **Export** on the Structure page of an assembly saves an Excel or CSV file with the parts list and its
  total quantities, the structure with all levels, or the direct components.
  On the server, `GET /api/v1/items/{item}/revisions/{revision}/bom/export`.
- **Ask Modelryx** answers "export the parts list" with a button that saves the file, also "as CSV", "the structure",
  "of revision B" or "of ASM-1001". It works without an AI provider.
- **Library export**: **Export** on the Library page saves all items that match the search and filters, up to 10,000,
  in the order of the list, as an Excel or CSV file. On the server, `POST /api/v1/search/export`.
  New dependency `XlsxWriter` (BSD 2-Clause). See [BOM and list export](docs/architecture/bom-export.md).
- **PMI** in the 3D preview shows the dimensions, tolerances, datums and notes that a CAD system placed on the
  model, with a list that finds them and the faces that each applies to. The STEP worker reads them from STEP
  AP242 files, with their units and the signs of their limits. Models from Inventor bring them along
  with an updated Inventor worker. Update the server together with the STEP worker,
  now version 2.2.0; existing models need a new preview. Ask Modelryx answers "which tolerances are on this
  part?" from the model as well as from its drawing, and "show the position tolerances" shows only these on the
  model. See [dimensions and tolerances on the model](docs/architecture/model-pmi.md).
- The 3D preview shows the **views from the CAD file**: a designer saves them with the dimensions and tolerances, each
  with its own direction, cut and annotations. They are in **Views** and at the top of the PMI panel, and can be linked
  to. A saved view, a view in an approval request and a note remember which one they were made from.
  In an assembly, a view also hides the parts that it hides in the CAD system (STEP worker 2.3.0).
  Views from Inventor have their half sections, with an updated Inventor worker.
  Ask Modelryx opens one with "show view MBD_B" and answers "which tolerances are in view MBD_B?".
  From STEP AP242 files, and from Inventor for design views with **Publish** on. Needs STEP worker 2.2.0 and a new
  preview of existing models. See [views from the CAD file](docs/architecture/model-cad-views.md).
- The 3D preview **turns freely**, as in CAD systems: a drag turns the model around the screen in any direction and
  further on, over the top and upside down, and follows the pointer without running on. The middle mouse button turns
  as well; with Ctrl or Shift, and with the right button, the model moves. The view cube and the standard views set it
  upright again. Only a click selects a part or measures a point; a drag leaves them as they are.
  Saved views, notes and approval requests keep a tilted view. Update the server together with the web app.
- The 3D preview of **AutoCAD solids and surfaces** draws the edges that AutoCAD knows, also where a rounding runs
  smoothly into a flat face, and measures them. Spheres, tori and meshes keep the edges that the viewer finds.
  Needs an updated STEP worker and AutoCAD worker, in any order, and a new preview of existing drawings.
- **Clashes** in the 3D preview finds parts of an assembly that take up the same space, lists them with the
  thickness of the overlap, and shows each place, where a note can be started. Intended overlaps, such as a
  screw in its thread, can be marked and are left out for everybody (migration `0016`). Ask Modelryx
  answers "check for clashes" and "does the bolt overlap the cover?". The check runs in the browser for
  every CAD system. It is a quick check of the 3D file and does not find press fits. New dependency
  `manifold-3d` (Apache 2.0). See [clash check](docs/architecture/clash-check.md).
- With an AI provider, the 3D view follows free wording: "cut a bit further to the left", "get rid of those
  for a moment". The provider gets names of matching parts and what the view is set to, but no picture.
  See [viewer control](docs/ai/viewer-control.md).
- Ask Modelryx controls the 3D view: "cut through the bearing", "explode it", "color by release state",
  "look from the top", "hide these", also several at once. It finds parts by what Modelryx knows about
  them: "which parts are not released?", "show everything made of steel", "show what ECO-12AB affects".
- Ask Modelryx finds parts of a 3D model by their name in the CAD file as well as by item number, name
  and class, also inside subassemblies, in single parts and in assemblies without a BOM. "Isolate the
  bolts and the pin" shows both. Every answer that changes the 3D view has **Undo**, and waits while
  you write a note or measure. **Programs that read the assistant's answers** get one action
  `SET_VIEW` with part IDs of the 3D preview instead of `HIGHLIGHT_OCCURRENCES` and
  `ISOLATE_OCCURRENCES` with BOM line IDs. See [viewer control](docs/ai/viewer-control.md).
- **Color** in the 3D preview paints the parts of a model by material, class, standard status or release
  state, with a legend that selects and hides them. Saved views and notes keep the choice. See
  [coloring by data](docs/architecture/model-colors.md).
- Notes on the 3D model. Designers and reviewers pin a numbered note to a place on a part, with the
  picture that shows the problem, and answer and close it. The people involved are told in the app.
  The review inbox shows the open notes, and an approval must confirm them. **Programs that approve
  through the API** get `409` when notes are open until they send `open_note_ids`. Migration `0015`.
  See [notes](docs/architecture/model-notes.md).
- 3D views in approval requests. Whoever requests an approval can choose saved 3D views, and
  reviewers open them from the review inbox. The request keeps copies, so a view that is changed or
  deleted later does not change what was submitted. Migration `0014`. See
  [notes and approval requests](docs/architecture/model-notes.md).
- Comparison colors. The 3D comparison of two revisions or versions shows which parts were added,
  removed, changed or moved, marks the changed surface of a part, and lists the differences. Click
  one to find it in the model. The two models can still be laid over each other.
- Saved 3D views. **Views** in the 3D preview saves the camera, section, exploded view, hidden parts,
  selection and measurements under a name, private or shared, and gives a link that opens exactly
  that picture. A view keeps its content version and can be tried on the current one. Migration `0013` adds the `model_views` table. See
  [saved 3D views](docs/architecture/model-views.md).
- Large assemblies turn more smoothly in the 3D preview, because small parts are drawn together. A
  test assembly with 2,000 parts needs 4 drawing steps instead of 4,002.
- View cube in the 3D preview: click a face, edge or corner to look from that side. Opening a model
  shows how much of it has been downloaded.
- **Diameter or radius** in the 3D measuring tools. Measuring points also snap to corners, edges and
  the centers of round edges, and the edge that will be measured is highlighted.
- Section and exploded views in the 3D preview. **Section** cuts the model across X, Y or Z with
  filled, hatched cut faces that can be selected and measured. **Explode** moves the components of
  an assembly apart, level by level.
- Drawing viewer. Drawing PDFs on a revision's preview now open in a PDF.js viewer that looks the
  same in every browser: pan, zoom at the pointer, fit page or width, rotate, page navigation and
  text search. The original can still be opened in the browser's PDF viewer to print, or
  downloaded. Web servers must serve the new `assets/pdfjs-<version>/` files; IIS needs the added
  types in `front/deploy/web.config`.
- The 3D preview's structure tree marks items that have no shape in the preview with a dashed
  cube, says why their view actions are unavailable (for example, hidden in the CAD file), and
  can hide them with **Hide items without a 3D shape**.
- Classification suggestions (part classification phase C3). The item's Classification section
  has **Suggest class**, which proposes a class and attribute values from the item's name,
  description, category and CAD metadata and from similarly named classified items, and says
  where each value came from. With a chat provider the AI model refines the suggestion and
  handles standard numbers and synonyms ("ISO 4762 M6x20"). **Standard parts > Classify items**
  lists unclassified items with suggestions to accept one by one or all high-confidence ones.
  Nothing is saved until a designer accepts. New `POST /api/v1/items/{id}/classification/suggest`
  and `GET /api/v1/classification/suggestions`, setting
  `MODELRYX_AI_CLASSIFICATION_SUGGESTIONS_ENABLED`, and an evaluation runner
  (`python -m modelryx.classification_eval`). See
  [part classification](docs/architecture/part-classification.md#classification-suggestions-c3).
- Standard parts library (part classification phase C2). A **Standard parts** page lists
  classified parts by class and attribute values (list values with counts, number ranges, text),
  Preferred first and Obsolete last, backed by `POST /api/v1/classification/library/search`.
  Engineering search's `classification` filter now also matches part classes and their
  subclasses, and Ask Modelryx has a `find_standard_parts` tool. See
  [part classification](docs/architecture/part-classification.md#standard-parts-library-c2).
- Part classification (phase C1). Administrators build a class tree with typed attributes under
  **Administration > Classification**; subclasses inherit their parents' attributes. Designers
  classify an item and fill in its attribute values on the item's **Properties** tab, and
  reviewers or administrators mark standard parts as Preferred, Approved, Restricted or
  Obsolete. Preferred and Approved parts need every required attribute, and only reviewers or
  administrators change a standard part's classification. `GET /api/v1/items` filters by
  `class_id` (with subclasses) and `standard_statuses`. Migration `0012`; see
  [part classification](docs/architecture/part-classification.md).
- The web app in `front/` now has every feature of the retired `front-end/` app: Ask Modelryx action
  proposal cards (Confirm/Cancel), **More > Edit CAD dimensions** and the CAD result review page,
  revision insights on the Overview, the search glossary under **Administration > AI feedback**,
  and **Connect AI tools** (personal MCP tokens) in the user menu. The newer Ask Modelryx starters
  and Guide questions (change impact, similar shape, drawing questions, fix guidance) are included.
- Controlled CAD editing of AutoCAD drawings. With the AutoCAD worker's
  `ContractWorker__Editing__Enabled=true`, designers can change a title block attribute value
  (every copy of the tag) or a Parameters Manager variable set by a plain number, from the edit
  panel or Ask Modelryx. New plan operation `attribute.set_value` (target `title-block`); edit
  workers may now advertise the `drawing` document kind, and drawing edit reports may have no
  solids. Revisions whose own file is a DWG drawing can be edited; the result stays a drawing.
  The edit panel hides Material when the worker cannot change it. Edit jobs upload the source
  under its own file name.
- Controlled CAD editing of Inventor parts. With the Inventor worker's
  `Worker__Editing__Enabled=true`, designers can change a model or user parameter set by a plain
  number (length in mm or angle in deg) or the part material, from the edit panel or Ask
  Modelryx, with the same two confirmations as FreeCAD. Parameters set by relations, tables or
  reference dimensions are listed but not offered. Edit contract version 1 now also accepts
  workers that return separate conversion outputs (no preview package); the GLB is optional for
  an edit result. Migration 0011 allows the `parameter.set_value` and `attribute.set_value`
  plan operations. See docs/workers/cad-editing.md.
- Controlled CAD editing of FreeCAD parts (L4). Designers change a dimension (named sketch
  dimensions, pad length, pocket depth, hole diameter, fillet radius) or the material from
  **More > Edit CAD dimensions** on a working revision, or by asking Ask Modelryx ("Change the
  pad length to 12 mm"). The FreeCAD worker applies the change to a working copy and checks the
  rebuild after the first confirmation; the result becomes a new version or revision only after
  the designer reviews it and confirms again. Failures explain which features broke. Edit
  contract version 1 adds an optional `editPlan` and the `edited-source` and `edit-report`
  outputs to the external worker job. New settings `MODELRYX_CAD_EDITING_ENABLED` (server,
  default false) and `MODELRYX_FREECAD_EDITING_ENABLED` (FreeCAD worker, default false). Other
  CAD workers stay conversion-only. See docs/workers/cad-editing.md.
- Controlled actions (L4, assistant phase 3.7). Ask Modelryx can prepare an item name,
  description or category fix and a draft engineering change for designers. Each proposal shows
  exactly what will change with **Confirm** and **Cancel**; nothing changes until the requester
  confirms, a proposal goes stale if the record changed and expires after 15 minutes, and every
  write is audited with its proposal (`python -m modelryx.actions.audit_check` reports any
  unconfirmed write). The MCP server and evaluations stay read-only. New setting
  `MODELRYX_AI_ASSISTANT_ACTIONS_ENABLED` (default true). Designers can also ask it to submit
  a revision they created for review ("Submit this revision for review"): the `request_review`
  action applies the same rules as the revision page's **Request review**.
- Streamed Ask Modelryx answers (S8, AI-10). The panel shows what the assistant is doing
  ("Searching parts", "Checking assembly usage (2 of 12)") and, with a provider, the answer as
  the model writes it; the checked answer replaces the draft when it is saved. **Stop** cancels
  the question (provider and tool calls stop, nothing is saved). New endpoint
  `POST /api/v1/ai/assistant/messages/stream` (server-sent events read with `fetch`);
  `POST /api/v1/ai/assistant/messages` and `POST /api/v1/ai/query` are unchanged. OpenAI,
  compatible gateways, Claude and Gemini tool turns stream once tool evidence exists; model text
  is never shown before then. New setting `MODELRYX_AI_CHAT_STREAMING_ENABLED` (default true).
- Follow-up questions in Ask Modelryx (AI-06). In one conversation, "Now only the released
  ones" refines the previous search, "What about rev A?" / "What about OSP-1001?" asks the
  previous question again for that revision or part, "Only the released ones" after a where-used
  answer switches to released assemblies, and "Where is it used?" carries the previous part over.
  The answer says how the follow-up was read (`follow_up` field). Each answer stores a turn state
  (validated requests and evidence IDs, never answer text) that is re-authorized before use; with
  tools on, the model gets recent turn states as `previous_turns`. New setting
  `MODELRYX_AI_ASSISTANT_FOLLOW_UP_TURNS` (default 5, 0 turns it off). Item questions that name
  one part number with nothing open are answered by the deterministic handlers. The assistant
  evaluation set has 8 multi-turn `follow_up` cases (0/8 before, 8/8 after).
- One Ask Modelryx assistant on every page (AI-05). An **Ask Modelryx** button opens the same
  conversation from any page; the item workspace, item pages and saved comparisons pass in what
  they show. The panel has conversation history (reopen, delete, start new), works on historical
  content versions (answers use the revision's current content, viewer commands off), and `/ai`
  shows the same conversation full size. The `/ai` page's separate question and assembly-impact
  forms are replaced by assistant questions: library-wide searches, "Which assemblies use
  PF-100?" (intent `ASSEMBLY_IMPACT`, works without a provider) and free-text questions answered
  from indexed revision text (intent `DOCUMENT_SEARCH`; new read-only tool `search_documents`
  when tools are on). The conversation list returns a `preview` of the first question.
  `POST /api/v1/ai/query` is unchanged for API clients.
- Web app sign-in sessions. The access token is kept in memory instead of `localStorage` and
  lasts 15 minutes; the web app renews it through an HttpOnly, `SameSite=Strict` refresh cookie
  that rotates on every use (`POST /api/v1/auth/refresh`), and sign-out revokes the session
  (`POST /api/v1/auth/logout`). New `auth_sessions` table (migration `0006`) and
  `MODELRYX_SESSION_*` settings. Plain `/auth/login` for scripts is unchanged, and users signed in
  with an older build stay signed in until their old token expires. The web app and API must use
  the same host name; see docs/security/browser-sessions.md.
- Security headers: the API sends `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, a
  deny-all CSP on JSON and `no-store` on auth responses; the built web app carries a Content
  Security Policy, and `front-end/deploy/` has nginx and IIS header examples.
- Database connection pools are sized to the deployment instead of 20 + 40 per process. Set a
  connection budget (`MODELRYX_DATABASE_MAX_CONNECTIONS`, default 80) and how many API processes
  and general worker replicas share it (`MODELRYX_API_PROCESSES`, defaulting to
  `WEB_CONCURRENCY`, and `MODELRYX_GENERAL_WORKER_REPLICAS`); workers size their pool to their
  slots and API processes split the rest. AI admission connections count toward the budget.
  Processes log their pool at startup and warn when the plan exceeds the budget or PostgreSQL's
  limit; `python -m modelryx.core.db_pool` prints the plan. Explicit
  `MODELRYX_DATABASE_POOL_SIZE`/`MAX_OVERFLOW` still apply.
- Sign-in throttling. Failed sign-ins are counted per client address and per account and address
  (HTTP 429 with `Retry-After` past the limit), and an account lock no longer blocks addresses
  that signed in to that account in the last 30 days, so failed guesses cannot lock the owner or
  the administrator out. New `login_attempts` table (migration `0003`), `MODELRYX_LOGIN_*`
  limits and `MODELRYX_TRUSTED_PROXIES` for deployments behind a reverse proxy.
- The general worker runs jobs in parallel: `MODELRYX_GENERAL_WORKER_CONCURRENCY` job slots
  (default 2) plus a separate knowledge refresh lane (`MODELRYX_GENERAL_WORKER_REFRESH_CONCURRENCY`).
  Several replicas can share one database: claims use `SKIP LOCKED`, jobs of one revision never run
  at the same time, recovery skips every claim a live worker reports, and one replica (elected by
  an advisory lock) runs maintenance. The worker stops cleanly on SIGTERM.
- Frontend unit tests with Vitest and Testing Library (`npm test` in `front-end/`, run in CI).
  They cover the API client's address and error handling, upload model helpers (BOM instance
  names, support-file filtering, occurrence matching, SHA-256), and the shared `DataTable`,
  `ResourceState`, `ActionDialog` and `Button` components.
- `scripts/configure-project.ps1` generates the STEP worker keys and, with `-CadWorkers`, a
  separate key pair for each Windows CAD worker (Inventor, AutoCAD, Solid Edge, SolidWorks, NX).
  The server side goes into `.env`; each worker's lines go to `.worker-keys/<worker>.env`.
- Backup and restore: `scripts/modelryx_backup.py` takes a consistent backup of PostgreSQL and
  the object volume in a quiesced window, restores it into an empty stack, verifies it with
  `python -m modelryx.services.restore_check` (stored object hashes, downloads, previews,
  history), and runs restore drills in an isolated Compose project.
- Alembic schema migrations. `python -m modelryx.migrate` (run by the Compose `initialize-db`
  service) creates the schema, upgrades existing installations, adopts databases created by the
  earlier initializer, and verifies the result. `/health/ready` reports an outdated schema, and
  CI upgrades a database created by the previous commit.
- CAD data management API and React/TypeScript frontend, with PostgreSQL/pgvector
  and persistent local object storage.
- Built-in FreeCAD and STEP processing, plus an external CAD worker contract and
  a worker SDK. Proprietary worker implementations are maintained separately.
- Optional OpenAI-compatible gateway configuration for AI-assisted features.
- PowerShell project configuration helper and manual environment setup guidance.
- Third-party license reference collection, notices, and release packaging guidance.
- Frontend license notices delivered with the production build.

### Changed

- **Resume an upload without its file**: if the server already has the whole file of a new Item, the check-in page loads
  it by itself. Before, you had to select the same file again. Uploads of several files still need the original folder.
- **For developers**: the tests use pytest 9, which fixes a security warning of pytest 8. It is not part of what users
  install. Git no longer tracks the generated `egg-info` files of `worker-sdk`.
- The **Local CAD Agent** and the FreeCAD preprocessor use .NET 10, because .NET 8 gets no more security fixes. Install
  the agent again on each computer, with `-BuildFromSource` from the repository. Settings and registered preprocessors are kept. The
  FreeCAD preprocessor now includes its .NET runtime, so a computer needs no .NET for it. Rebuild and register it.
- The 3D viewer draws parts more clearly. Curved faces are smooth, holes and joints have contact
  shading, parts have a soft ground shadow, and lights follow the camera. Colors stay closer to the
  CAD colors, and models open with edges shown when that is quick. Models stand upright: Z is up,
  or Y for Inventor and SolidWorks, and **View** can switch it. **View** also has a parallel
  (orthographic) camera. Moving the pointer over large models with edges shown is no longer slow.
  Existing previews get all of this without being generated again.
- Controlled CAD editing is now on by default: `MODELRYX_CAD_EDITING_ENABLED` (server) and
  `MODELRYX_FREECAD_EDITING_ENABLED` (FreeCAD worker) default to true, as do the Inventor and AutoCAD
  worker editing settings. Set any of them to false to switch editing off there. Re-register an
  existing worker under **Administration > Operations** so Modelryx stores its editing capabilities.
- The revision assistant no longer rejects questions it cannot route. Without AI tools it answers
  with up to four clickable phrasings close to the question (intent `GUIDANCE`, new `suggestions`
  response field), and questions that do not fit the open item (no revision open, viewer command on
  a part, nothing selected) get the same guidance instead of a 422 or 409 error. Starter prompts in
  the assistant drawer and on the Ask Modelryx page now cover similar parts, validation results,
  modified components, materials and more.
- Worker credentials are now per worker and per direction (H5). The server uses
  `MODELRYX_STEP_WORKER_KEY` for the STEP worker and `MODELRYX_CAD_WORKER_KEYS` (by worker origin)
  for other workers, and accepts heartbeats only with that worker type's key
  (`MODELRYX_STEP_HEARTBEAT_KEY`, `MODELRYX_WORKER_HEARTBEAT_KEYS`). Workers accept a list of
  caller keys in `MODELRYX_WORKER_API_KEYS`. The shared `MODELRYX_INTERNAL_WORKER_KEY` keeps
  working while set; see the upgrade steps in docs/security/worker-security.md.
- Compose publishes the API and STEP worker on `127.0.0.1` by default. Set
  `MODELRYX_API_BIND_ADDRESS` / `MODELRYX_STEP_WORKER_BIND_ADDRESS` to expose them on a private
  interface. **Upgrade note:** installs that relied on ports 8000/8080 being reachable from other
  hosts must set these before restarting.
- Reviewed setup, API, security, database, and worker documentation against current
  source and corrected obsolete protocol and migration examples.
- Clarified external versus embedded FreeCAD processing and CAD-session limits.

### Fixed

- **CAD worker that becomes unavailable during an upload**: a worker can now refuse the job with `WORKER_NOT_ACCEPTED`, and
  Modelryx sends it again later without using an attempt. Needs a worker that sends this answer; `not_accepted()` of the
  worker SDK 0.2.1 builds it. See [the worker guide](docs/workers/new-cad-worker-guide.md#http-lifecycle-and-reliability).
- **Ask Modelryx and drawings**: a general answer lists weld symbols and surface finishes. When related drawings could not
  be exported, the answer names them with the reason of the CAD worker. Process the revision again to get the names.
- **Rejected assembly reports**: the message says what is wrong in the configuration graph, and the server logs it.
- **Change requests**: the page shows the latest state when a decision is refused. Change orders keep the line breaks of
  their reason.
- **Drawing notes**: an answer lists at most 40 notes of a drawing and says how many more there are, also for AutoCAD.
- **Items made from sizes**: the link that marks a size as made cannot be added by hand, and only an administrator can
  delete it.
- **Uploads while a worker is off**: when a CAD or STEP worker cannot be reached, its jobs wait for it, by default up to
  15 minutes. Before, they failed after about 6 seconds, for example when the CAD computer was restarted.
- **Slow STEP files**: the STEP worker stops after the first conversion that takes too long. Before, it tried three
  times, and one file could hold a slot for about 30 minutes. Rebuild the STEP worker.
- **Creo files with a save number**: the file dialog of the Local CAD Agent shows and opens files such as
  `bracket.prt.3`, and **Add CAD file** takes them as `bracket.prt`. **Update the Local CAD Agent.**
- **Creo in the setup script**: `configure-project.ps1 -CadWorkers creo` makes its keys. Its port is now 5095, because
  Solid Edge uses 5092.
- **Busy FreeCAD worker**: further jobs wait in Modelryx until it is free, and are not refused. Rebuild the FreeCAD worker.
- **Cancelling an assembly edit**: after an error, **Cancel** can be used again. Before, it could stop at a part that was
  already released.
- **Local CAD Agent**: packages of pages that were closed before the download are removed after an hour. Before, they
  stayed on the disk until the agent was restarted.
- **Reasons from CAD workers**: a failed job shows why a worker refused it or is not ready, and jobs that a worker
  refused are not sent again. Timeouts, missing licenses and unreadable files of all CAD workers get matching advice.

- **Files kept when a CAD edit is saved**: a new version or revision keeps the Additional Files, other drawings and
  linked files of the revision. Before, it had only the edited file and what was made from it. The files that earlier
  edits left out are still in the earlier versions.
- **BOM kept when a CAD edit is saved as a new revision**: the new revision of an assembly had no components. Revisions
  that were saved this way before are not repaired; the BOM is still in the revision that was edited.
- **Check-ins no longer wait for long CAD jobs**: the general worker has a slot for them. It uses one more database
  connection per general worker.
- **Check-ins of a crashed worker** are tried again after a few minutes instead of one hour, and fail after three
  attempts instead of being repeated for ever.
- **Late workers**: with several general workers, one that lost contact for a while can no longer change a job that
  another one has taken over.
- **Released revisions stay unchanged**: the API also refuses a CAD edit and Additional Files for them. An edit of a
  revision that was released meanwhile can still be saved as a new revision.
- **Finished uploads stay closed**: a late request can no longer reopen one, which made it possible to delete the CAD
  file of a saved revision. Files that a saved revision uses are never deleted with an upload.
- **CAD edits that stayed locked or could not be saved**: an edit closes when its worker is lost for the last time, does
  not expire while the CAD system works, and leaves the full time for the review. The files of expired edits are removed.
- **Short network failures** no longer end a CAD or STEP job that is still running. If a CAD worker stays away, the job
  is cancelled there.
- **Jobs of a crashed worker** are tried again after a few minutes instead of one hour, and a failing cleanup step no
  longer stops job recovery and notifications.
- **BOM links to restricted components**: a designer can link a component by its ID only with access to it.
- **Lists of engineering changes** no longer have short or empty pages because of changes that the reader cannot see.
- **Check-in of the same new item number by two people** at the same moment gives the second one the reason instead of a
  server error.
- **Settings in `.env` that Docker ignored**: 31 settings now reach the server, such as the largest upload, how long a
  checkout lasts and the limits of duplicate detection. **Check your `.env` before you update**, since a value that had no
  effect until now will be used. `MODELRYX_MAX_ASSEMBLY_FILES`, `MODELRYX_MAX_ASSEMBLY_OCCURRENCES` and
  `MODELRYX_MAINTENANCE_CLEANUP_FAILURE_THRESHOLD` did nothing anywhere and are gone.
  The API also counts the database connections of a general worker correctly when
  `MODELRYX_GENERAL_WORKER_CONCURRENCY` is changed.
- **Storage clean-up** (`modelryx.services.reconcile --delete`) no longer deletes files and then stops with an error when
  someone had cancelled an additional file. It repairs the records of files that this removed, also deletes the files of
  cancelled uploads, and changes nothing without `--delete`. Do not use `--delete` with an older version. See
  [Storage clean-up](docs/operations/storage-cleanup.md).
- **Check-in of a new part** that is refused gives the reason instead of a server error, and leaves no file behind.
- **STEP worker on Windows**: a job could stay queued or in progress forever when its status was read at the moment it
  was saved. The worker now tries again. The Docker image was not affected.
- **Check-in finds duplicates of drawings**: uploading a file that already exists as a drawing item offers that item.
  Only parts, assemblies and STEP files were compared before. Update the server.
- **Open CAD File** starts the Local CAD Agent again when the web app is served over HTTPS or by your own web server.
  The security rules of the page blocked it, so it only worked while the agent was already running. Rebuild the web
  app; if you copied `front/deploy/nginx.conf` or `web.config`, add `modelryx-cad:` to `frame-src` there.
- **FreeCAD worker**: rebuild the worker to get these fixes, and generate existing drawing PDFs again.
  - Drawing PDFs show the views of the model. Before, they had only the frame, title block and notes. Files that
    were saved without the FreeCAD window, such as by a script, also get their frame and title block.
  - An edit no longer removes features of a newer FreeCAD, or the link to an add-on that the worker does not have.
    The worker refuses such an edit and says why.
  - An edited part keeps its colors and its hidden objects. Before, every edit removed these settings.
  - A late drawing PDF no longer throws away the finished model.
  - A damaged job file or a full disk no longer stops the queue.
  - Sketches show their remaining degrees of freedom, and a sketch or a joint assembly alone no longer makes a
    result "partial".
  - Errors give a reason and a code, and a missing part is named by its file.
- **Settings in `.env` that had no effect** now reach the server: the MCP server, the embedding provider, address and key,
  `MODELRYX_AI_ASSISTANT_ACTIONS_ENABLED`, the log level and several time limits. Check these values in your `.env`
  before you update, because they start to work.
- The **history of an item** no longer shows entries about unfinished revisions of other people.
- The installers of the Local CAD Agent replace an agent that is running. On Linux, `--allowed-origins` sets the web
  addresses that it accepts.
- A mistake in the backup settings is written to `backup.log` and reported, instead of silently stopping daily backups.
- Docker keeps at most 100 MB of messages per service, and checks for expiring checkouts that found nothing no longer
  fill the audit log. Update the server (migration `0018`).
- A **restore on a new computer** no longer stops with "The target object volume is not empty" the first time, when
  Docker still has to build an image.
- The overview image of a very detailed part needs much less memory. A part with more than 1.5 million triangles is
  simplified before it is drawn, and each process draws one image at a time.
- Looking for a CAD worker that is offline no longer holds up all other requests to the server.
- The API and the database start again after a crash or a restart of the computer, like the workers.
- Builds of the server image install exact, hashed package versions, so two builds of one commit get the same.
  See [server dependencies](docs/development/dependencies.md).
- **Security**: a long `X-Request-ID` header no longer prevents the lock of an account after too many failed
  sign-ins. The server replaces IDs that it cannot store. Rebuild the server.
- CAD packages sent to `POST /api/v1/cad/analyze` go through a scratch file and no longer into memory, and the MCP
  server stops reading a request at its size limit.
- An automatic retry of a failed STEP conversion converts the file again. Before, the STEP worker only repeated the
  first failure. A conversion can also be cancelled while the worker repeats it. Rebuild the STEP worker.
- `GET /api/v1/revisions/{revision}/bom?view=parts_only` keeps an assembly whose components are not known as one line.
  It left it out without a word. A BOM that uses a subassembly many times is read several times faster.
- A Solid Edge drawing that is stored together with its models can be edited. The edit job sent only the
  drawing, which the worker refuses, and the new version or revision would have lost the models.
- A part whose dimension or material was changed from Modelryx keeps the dimensions and tolerances on its 3D
  model (PMI), with their new values. Before, the new version had none. The Properties tab names the CAD
  system that processed a file, instead of always FreeCAD.
- The preview of a STEP file no longer shows construction surfaces and lines that the CAD system hides. They
  were also counted in the size, the surface area and the volume of the part. Needs STEP worker 2.1.1; existing
  models need a new preview.
- Annotations of some STEP files were shown mirrored, because the file has the wrong side for their planes, and a datum
  could get the picture of a tolerance next to it. Needs STEP worker 2.2.0; existing models need a new preview.
- Attachments, processing jobs and checkouts follow project access. Anyone signed in who knew the ID
  could list and download the attachments of a restricted item, and designers could change them.
  Check-in no longer names restricted items as duplicates, adds revisions to items the uploader
  cannot open, or hands out stored content to someone who only knows its checksum.
- Approval requests follow project access. Reviewers outside an item's projects saw its requests in
  the review inbox and could decide them, and anyone signed in could read the requests of a revision
  by its ID. A restricted item now needs enough reviewers in its projects; otherwise the request is
  refused with an explanation.
- Older previews converted from STEP are shown and measured in their real size. They were 1,000
  times too large, and content versions keep their preview, so the viewer now corrects them.
- The 3D comparison colors parts that have their own CAD color, too.
- Assemblies with many equal parts open faster in the 3D viewer, because their edge lines are
  found only once.
- The BOM of a large assembly loads faster. A test assembly with 2,000 lines needs 0.3 instead of 2.6 seconds on the server.
- Components of FreeCAD and SolidWorks assemblies are linked to their BOM lines again in the 3D preview, so that a selected component shows its item, revision and quantity. A component without a CAD ID is linked by its name if no other has the same one, and the panel says so.
- The structure tree of an older version's 3D preview shows part names instead of internal IDs.
- Measuring recognizes small round edges far from the model's origin. It could follow only part of the circle.
- Curves in FreeCAD previews are round. The worker gave FreeCAD its angle limit in degrees instead of radians, so a small hole could have as few as 5 sides. Edge lines now follow the surface. Rebuild the FreeCAD worker and generate a preview again to see this.
- Edge lines on models converted from STEP follow the surface exactly. Small holes look round instead of angular, and previews of large parts are smaller. Rebuild the STEP worker and generate a preview again to see this.
- Selecting a large assembly no longer freezes the 3D preview for several seconds.
- Measurements on models converted directly from STEP were 1,000 times too large, because the STEP worker wrote millimeters where the 3D format uses meters. Rebuild the STEP worker, then generate existing STEP previews again; until then, an old and a new preview cannot be compared by size.
- **Edge length** measures the whole CAD edge. On a round hole it returned one short straight piece instead of the circumference. Measured values are shown on the model again, and models without part IDs can be measured.
- The 3D view has one full screen button, at the top right of the preview.
- Drawing questions no longer fail when a CAD worker records a tolerance as text, such as `H7`,
  `0.05 mm` or an empty value. The text is shown as recorded.

- AI search with a chat provider keeps the parser's critical constraints (AI-07). When the model's
  reading of a question misses or contradicts what the parser extracts with high confidence
  (identifiers, material and "no material", feature presence and counts, sizes and mass in
  canonical units, lifecycle, status, revision, dates, approval and artifact filters, BOM
  relationships, "top N"), the parser value is used; a contradiction adds a warning ("AI reading
  of hole presence (present) conflicted with the question; kept absent") and lowers confidence.
  Parser warnings are no longer dropped on the model path, and negated values such as "not
  released" are left to the model. With a stand-in model that makes typical slips the search
  corpus goes from 96/252 to 252/252 cases.
- Stop large or slow uploads from stalling the API. Staging, attachment and Additional
  File uploads, and CAD dependency analysis, now run their database, disk and hashing
  work in the worker thread pool, release their database connection while the body
  streams, and re-check that the target is still accepting uploads before publishing.
- Wait for pending TechDraw background work before closing native documents in
  extraction, controlled CAD edits, and dependency preprocessing. This prevents
  base-view objects being freed while detail-view tasks still use them.
- Bind the frontend development server to loopback by default; trusted LAN access
  requires an explicit host override.
- Pin the STEP worker Miniforge base by release tag and digest.

### Removed

- The original web app in `front-end/`. The web app is now `front/` only (run `npm ci` and
  `npm run dev` there); CI's `frontend` check now builds and tests `front/`.
- Database backup, restore, and backup-verification scripts. Built-in backup and
  restore support is deferred beyond the first public release.

### Limitations

- Database initialization creates a fresh schema or verifies a matching schema;
  there is no shipped Alembic migration or automatic upgrade workflow.
- Worker authentication uses the contract's shared-key mechanism. The platform
  does not claim HMAC request signing or cryptographic replay prevention.
- Native CAD output support depends on qualified worker runtimes. A health check
  alone does not establish conversion correctness or native licensing suitability.
- Third-party reference license texts are not a complete binary inventory. Image
  and installer publication requires artifact-specific notice and source review.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and contribution guidance.
See [SECURITY_POLICY.md](SECURITY_POLICY.md) for private vulnerability reporting.
