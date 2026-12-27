# Browser tests

These tests use Modelryx the way people do: they sign in, upload CAD files, look at the 3D preview,
ask questions, approve and release. They run in Chromium against a complete Modelryx of their own,
beside the one you work with. No AI provider, CAD program or license is needed.

## Run them

You need Docker and Node.js 22. The first start builds the STEP worker, which takes a while.

```powershell
cd front; npm ci; cd ../e2e      # once
npm ci
npx playwright install chromium
npm run stack:up                 # again after a change of the server
npm test
npm run stack:down               # deletes the stack and its data
```

`npm test` builds the current web app into `e2e/.web` each time. Add a file name to run one file, or
`--headed` to watch. After a failure, `npm run report` shows the steps and screenshots, and
`npm run stack:logs` the messages of the servers.

## What is real, and what is not

| Part | In the tests |
| --- | --- |
| Web app, API, database, general worker, STEP worker | The real ones, as Compose project `modelryx-e2e` with its own ports and volumes |
| Inventor worker | [`cad-worker/worker.py`](cad-worker/worker.py): follows the worker contract, but reads small JSON files instead of Inventor files |
| Local CAD Agent | Answered inside the browser by [`support/cad.ts`](support/cad.ts). An agent on your computer is never contacted |
| HTTPS address | The real web server of `compose.https.yaml`, at `https://modelryx.test:15443`, for `tests/https.spec.ts` |
| Address of the other tests | `http://modelryx.test:15173`, known only to the test browser. Plain HTTP on another name than `localhost`, because browsers leave out some functions there |

So the tests do not cover Inventor itself, the file dialog of the agent, or answers of an AI model.

## Add a test

- Use `test` from [`support/test.ts`](support/test.ts). It fails a test when the page throws an error.
- Describe new CAD files in `support/cad.ts`. Each upload gets other bytes, because Modelryx
  recognizes files that it already has. Tests must also pass on a stack with data of earlier runs.
- For a bug, undo the fix once and check that the test fails.
