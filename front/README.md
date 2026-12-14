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

## Navigating the workspace

Press `/` to focus Library search or `Ctrl+K` to open Ask Modelryx. Select a Library row or press Space to inspect it. Double-click the row or press Enter to open its workspace. Back restores the selected item and page. On phones, use Menu to switch sections.

## Tables and previews

`DataTable` accepts TanStack column definitions, data, a stable `getRowId`, and optional per-row actions. It provides column visibility and sizing, sorting, client-side pagination, loading/error/empty states, right-click menus, Shift+F10 and an action button. The Library uses server-side pagination, sorting and multi-select filters. Structure loads one assembly level at a time; other tables paginate and sort supplied rows locally. Set `enableHiding: false` for required columns.

The 3D preview implementation lives in `src/viewer`. PDF previews use the browser PDF viewer.

The 3D preview includes an occurrence navigation list and a right-click menu; changes to selection and visibility affect the viewer only. The hierarchy is shown when the preview package or metadata provides it.

## AI assistant

The revision workspace has a collapsible AI Assistant drawer backed by the read-only
`/ai/assistant/messages` API. It sends the current Item and Revision identifiers on each question.
For assemblies, only uniquely mapped managed BOM occurrences are sent as selected-component context;
viewer highlight and isolate actions use that same mapping. Historical content versions disable the
assistant because the current assistant API has no snapshot-specific context. The standalone AI page
supports broad indexed questions and links evidence to the authorized Item Revision.
