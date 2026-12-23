# Modelryx frontend

This standalone frontend uses the Modelryx API for sign-in, Home, Library, engineering search, Recent, Favorites, Workspace, Item and revision workspaces, staging, engineering editing, reviews, comparison, notifications, CAD review, AI, and administration. Revision sections include versions, scoped attachments, artifacts, properties, structure, relationships, history, and 3D/2D previews. Library views are account-backed; administrators can publish views for all users. Existing browser-local views remain available until saved to the server.

## Local development

Use Node.js 22.15.0 or a later 22.x release and a running Modelryx API. This directory contains the complete client, package lock and license notices. It can be copied to a separate checkout.

On Windows, stop any development or preview servers running from this folder with Ctrl+C before running `npm ci`. Windows locks `esbuild.exe` while it is running. For everyday development, run `npm run dev` directly once dependencies are installed.

For a clean setup, run these commands from this folder.

```sh
npm ci
npm run dev
```

Open http://localhost:5173 and enter the reachable API address in the sign-in form
(default: `http://localhost:8000`). Allow the frontend origin through the API's
`MODELRYX_CORS_ORIGINS`; recreate affected API containers after changing Compose settings.

## Checks and production build

```sh
npm run typecheck
npm run lint
npm test
npm run test:api
npm run test:upload
npm run build
```

`npm test` runs the Vitest unit tests (jsdom + Testing Library). Tests live next to the
code they cover as `*.test.ts` or `*.test.tsx`; shared helpers are in `src/test/`. Use
`npm run test:watch` while developing, or `npx vitest run src/components` to run one folder.

The build writes `dist/`. Configure the deployment web server for single-page
application routing and allow the deployed frontend origin in the API's CORS settings.

The development server binds to loopback by default. To run alongside another app on port 5173, use `npm run dev -- --port 5174` and include `http://localhost:5174` in the API CORS origins.

## Code layout and theming

`src/main.tsx` only restores the session and chooses between `pages/SignIn.tsx` and
`AppShell.tsx`, which holds the top bar and routes. Pages other than Home and Library load on
demand behind `LazyPage`, which shows a shared loading state and an error boundary.
UI permissions come from `src/permissions.ts`; the API still enforces access on every request.

Theme colors, spacing and status colors (`--success`, `--warning`, `--danger` and their
`-soft` backgrounds) live in `src/tokens.css`. `src/theme.ts` sets `data-theme` on `<html>`,
following the system setting until the user picks light or dark. Use the tokens instead of
hex colors so new styles work in both themes.

## Navigating the workspace

Press `/` to focus Library search or `Ctrl+K` to open Ask Modelryx. Select a Library row or press Space to inspect it. Double-click the row or press Enter to open its workspace. Back restores the selected item and page. On phones, use Menu to switch sections.

## Tables and previews

`DataTable` accepts TanStack column definitions, data, a stable `getRowId`, and optional per-row actions. It provides column visibility and sizing, sorting, client-side pagination, loading/error/empty states, right-click menus, Shift+F10 and an action button. The Library uses server-side pagination, sorting and multi-select filters. Structure loads one assembly level at a time; other tables paginate and sort supplied rows locally. Set `enableHiding: false` for required columns.

### Model workspace

Open **Model** on a revision, or use **Open preview** from a Library row menu. Switch between ready representations in the preview header. Full screen, in the preview header and at the bottom right of the 3D view, keeps the revision and version visible.

Select geometry, a tree entry, or a linked row to inspect it. Ctrl-click or Cmd-click adds to the selection. Double-click a tree entry to fit the selection. Filter the tree by name, item number, or reference. Drag a divider or focus it and press the arrow keys to resize a panel. Double-click or press Enter to restore its original width. Narrow screens use the Structure and Component details buttons to open one panel at a time.

A dashed cube marks an item without a shape in the preview, usually because it is hidden in the CAD file (for example, a cutting body that was subtracted from the part). It has properties but cannot be shown, hidden or fitted. **Hide items without a 3D shape** removes these items from the tree.

The **view cube** at the top right turns with the model. Click a face, edge or corner to look from that side. It is hidden when the 3D view is narrow; the View menu has the standard views.

**Views** saves the picture with its camera, section, exploded view, hidden parts, selection and measurements, and lists the saved ones. A view is private until a designer or reviewer shares it with everyone who can open the revision. The name of the open view is shown above the model, with **Reset** and, for its owner, **Update view** after a change. A view keeps the content version it was made on; **Try on the current version** shows it on the newest one and says which parts are missing. The open view is in the page address (`view`). **Request approval** can send saved views along; reviewers open them from the review inbox, and the request keeps its own copies. See [saved 3D views](../docs/architecture/model-views.md).

**Notes** pins a question or a problem to a place on a part. Choose **Add note**, click the place and write; dragging still turns the model. The note keeps the picture as it is when you save. Pins have the number of the note, follow their part in the exploded view, and turn faint behind other parts. A click on a pin or on a row of the list opens the note with its picture and replies; **Back to my view** returns to the picture before. Designers and reviewers write and reply, everyone who can open the revision reads. The writer, the creator of the revision or a reviewer closes a note. Open notes stay visible on newer versions, and a new revision says how many are open on the others. The open note is in the page address (`note`). See [notes](../docs/architecture/model-notes.md). The place on a part is worked out in `src/viewer/pins.ts`.

**Color** paints the parts by material, class, standard status or release state. The legend counts each value; a click selects its parts and the checkbox hides them. Light gray parts have no such data. "Not linked to an item" means that Modelryx does not know which BOM line a 3D part is, so only a material from the CAD file can be shown. The data is that of today, also in an older version, a saved view or a note. Closing the panel brings the CAD colors back. See [coloring by data](../docs/architecture/model-colors.md).

**Section** cuts the model across its X, Y or Z axis and fills the cut faces with the color of each part. Drag the slider to move the cut, or flip it to keep the other side. Parts can be selected and measured on the cut face. Flat shapes without thickness, and parts whose surface has gaps, are cut but not filled. **Explode** moves the components of an assembly apart; subassemblies move as a group and also come apart, and the bodies of one part stay together. Changing the distance clears measurements. Both affect only the open view and are not saved.

**Measure** shows what it will measure before you click. Distance, angle and point coordinates snap to corners and edges; point at a round edge to show its center, which can be picked too. Hold Shift to pick a place without snapping. **Edge length** measures the whole CAD edge, including around a circle, and marks the length of a freeform curve as approximate (≈). **Diameter or radius** gives the diameter of a hole or shaft and the radius of a rounding. Edges and circles are recognized from the lines drawn on the model, so a very small rounding can be taken for a straight edge.

The **3D comparison** of two revisions or versions colors what happened to each part: added, removed, changed, moved, nearly the same or unchanged. On a changed part only the new surface is orange; the surface that is gone is see-through red. The list next to the model finds a part, and the checkboxes choose what is shown. **Before**, **Overlay** and **After** show the two models in one color each. Parts are matched by their exact shape and place first, then by ID, then by name, so a renamed part is not a difference. "Nearly the same" means that the surfaces are within the distance shown, which usually comes from previews made with a different detail; a real change smaller than that is listed there too. Very large parts are marked as a whole. The matching is in `src/viewer/partComparison.ts` and runs in the browser.

STEP previews made before the converter wrote meters are 1,000 times too large. The viewer recognizes and corrects them when they load (`legacyUnits.ts`).

**BOM** totals direct components by referenced revision. **Occurrences** lists each direct reference. **Validation** shows ambiguous or missing links and revision differences. Only uniquely mapped direct occurrences link to the model: by the ID from the CAD system or, without one, by a name that no other occurrence has. The component panel says when a link rests on the name. Use **Full structure** to explore additional levels. The component panel shows the selected component's current usage and history. The bottom panel shows usage and history for the open revision.

The 3D renderer lives in `src/viewer`. Models with 150 or more meshes are drawn from merged copies of their parts (`partBatches.ts`). The parts themselves stay in the scene for picking and measuring but are not drawn. A new material that draws the whole scene, such as an override material, needs `PartBatches.support()`. Transparency, wireframe and comparison draw the parts separately.

### Drawings

Drawing PDFs open in the PDF.js viewer in `src/drawing`. Drag to pan, or choose **Select text** to
copy text. Ctrl+wheel zooms at the pointer; with the drawing focused, `+`, `-` and `0` zoom in, zoom
out and fit the page. Search finds only text stored as text: CAD fonts exported as lines, and scans,
have none. **Open original to print** shows the file in the browser's own PDF viewer.

PDF.js loads on demand. The build copies its character maps, fonts and image decoders to
`dist/assets/pdfjs-<version>/`; the web server must serve them, including `.bcmap`, `.pfb` and
`.icc` files (see `deploy/web.config` for IIS). When updating `pdfjs-dist`, also update its notices
in `licenses/third-party`.

The 3D preview includes an occurrence navigation list and a right-click menu; changes to selection and visibility affect the viewer only. The hierarchy is shown when the preview package or metadata provides it.

## AI assistant

The revision workspace has a collapsible AI Assistant drawer backed by the read-only
`/ai/assistant/messages` API. It sends the current Item and Revision identifiers on each question.
For assemblies, only uniquely mapped managed BOM occurrences are sent as selected-component context;
viewer highlight and isolate actions use that same mapping. Historical content versions disable the
assistant because the current assistant API has no snapshot-specific context. The standalone AI page
supports broad indexed questions and links evidence to the authorized Item Revision.
