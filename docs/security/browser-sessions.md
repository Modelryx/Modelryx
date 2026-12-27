# Browser sessions and web app security headers

How the web app signs in, where its credentials live, and which security headers the API and
the web app host send. This closes architecture review finding M8 ("JWT in localStorage, no
refresh, no CSP or security headers for the SPA host").

## How a browser session works

1. The sign-in form posts to `POST /api/v1/auth/login` with `"session": true` and the
   `X-Modelryx-Session: 1` header.
2. The API answers with a short-lived access token (15 minutes by default) in the JSON body
   and sets an **HttpOnly** refresh cookie, `modelryx_session`, scoped to `/api/v1/auth`.
3. The web app keeps the access token **in memory only**. Nothing secret is written to
   `localStorage` (it still remembers the server address and user name).
4. About two minutes before the access token expires, after a reload, when the tab becomes
   visible again, or after any 401, the web app calls `POST /api/v1/auth/refresh`. The API
   rotates the refresh cookie and returns a new access token. Tabs take turns through a Web
   Lock, and a tab that sends the previous cookie within 60 seconds of a rotation still
   succeeds. A rotated cookie replayed later revokes the whole session.
5. **Sign out** calls `POST /api/v1/auth/logout`, which revokes the session and clears the cookie.

The refresh token is stored only as a SHA-256 hash in the `auth_sessions` table (migration
`0006`). A session ends when it has not been used for `MODELRYX_SESSION_IDLE_HOURS`, at
`MODELRYX_SESSION_MAX_DAYS` after sign-in, at sign-out, or when the account is disabled, its
password is reset or its roles change (anything that bumps the user's `auth_version`).

Scripts, the CAD workers and other API clients are unchanged: a plain `/auth/login` without
`"session": true` returns a bearer token for `MODELRYX_JWT_EXPIRY_MINUTES` and sets no
cookie. Worker keys are not involved.

### Upgrading

A user who was signed in with an older build keeps working: on the first load the web app
moves the old token from `localStorage` into memory and deletes it. When that token expires
(at most `MODELRYX_JWT_EXPIRY_MINUTES` later) the user signs in once more and gets a session.

### Protection against cross-site requests

The cookie is `HttpOnly` and `SameSite=Strict` by default, and is only sent to `/api/v1/auth`.
`/auth/refresh`, `/auth/logout` and session sign-ins also require the `X-Modelryx-Session`
header (a page on another origin cannot add it without passing CORS) and, when the browser
sends `Origin`, an origin listed in `MODELRYX_CORS_ORIGINS` or the address of the API itself.
Behind a proxy in `MODELRYX_TRUSTED_PROXIES`, that is the HTTPS address the browser uses.

### Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_SESSION_ACCESS_TOKEN_MINUTES` | `15` | Lifetime of access tokens issued to the web app (1-60). |
| `MODELRYX_SESSION_IDLE_HOURS` | `8` | Session ends after this long without a refresh. |
| `MODELRYX_SESSION_MAX_DAYS` | `7` | Session ends this long after sign-in, used or not. |
| `MODELRYX_SESSION_COOKIE_SECURE` | auto | Empty: `Secure` when the API sees HTTPS (directly, or `X-Forwarded-Proto: https` from a `MODELRYX_TRUSTED_PROXIES` address). Set `true` when TLS ends at a proxy the API does not trust. |
| `MODELRYX_SESSION_COOKIE_SAMESITE` | `strict` | `strict` or `lax` when the web app and API share a site; `none` (requires HTTPS) only when they do not. |

### The web app and API must share a site

Cookies with `SameSite=Strict` are sent only when the web app and the API are on the same
*site*: the same host name (or registrable domain), any port. These work:

- `http://localhost:5173` and `http://localhost:8000`
- `https://pdm.example.com` and `https://pdm.example.com:8443`
- `https://app.example.com` and `https://api.example.com`

Mixing names does **not** work, for example `http://localhost:5173` with
`http://127.0.0.1:8000`, or `http://pdm-server` with `http://192.168.1.20:8000`. Sign-in still
succeeds, but the session cannot be refreshed, so users are asked to sign in again every
`MODELRYX_SESSION_ACCESS_TOKEN_MINUTES` and after each reload. Enter the API address in the
sign-in form with the same host name the browser uses for the web app. If the two really are
on different sites, serve both over HTTPS and set `MODELRYX_SESSION_COOKIE_SAMESITE=none`.

Over plain HTTP the cookie is not `Secure`; browsers accept that for `localhost` and for
private-network testing, but production should use [HTTPS](../operations/https.md).

## Security headers

### API

Every API response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and
`Referrer-Policy: no-referrer`. JSON responses also carry
`Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; ...`, `/api/v1/auth/*`
responses carry `Cache-Control: no-store`, and responses served over HTTPS carry
`Strict-Transport-Security`. File downloads keep their own headers.

### Web app

`npm run build` writes a Content Security Policy into `dist/index.html` as a `<meta>` tag, so it
applies on any web server:

```
default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline';
img-src 'self' blob: data:; font-src 'self' data:; connect-src 'self' http: https:;
worker-src 'self' blob:; frame-src 'self' blob: modelryx-cad:; object-src blob:; base-uri 'self';
form-action 'self'
```

No inline or remote script can run. `'wasm-unsafe-eval'` is for the Draco mesh decoder in 3D
previews and the PDF.js image decoders in drawings, and `blob:` workers are for Draco. `blob:`
images show PNG previews; `blob:` frames and objects let the browser's own PDF viewer show a
drawing opened in a new tab. The drawing viewer does not run scripts contained in PDFs.
`connect-src` allows any http(s) origin because the API address is typed into the sign-in form.

#### Web app host headers

A `<meta>` policy cannot stop other sites from framing the app, and it cannot be narrowed to
your API. Have the web server send these headers as well (browsers apply both policies):

- `Content-Security-Policy`: the policy above with `connect-src` narrowed to
  `'self' https://<your API origin> http://127.0.0.1:47832` (the last one is the Local CAD
  Agent) and `frame-ancestors 'none'` added
  (`frame-src` needs `modelryx-cad:` in both, or **Open CAD File** cannot start that agent)
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: no-referrer`
- `Strict-Transport-Security: max-age=31536000` (HTTPS only)

The web server of [`compose.https.yaml`](../operations/https.md) already sends them. Examples for others: [`front/deploy/nginx.conf`](../../front/deploy/nginx.conf) and,
for IIS on Windows, [`front/deploy/web.config`](../../front/deploy/web.config).
`npm run preview` sends the same headers (with the wide `connect-src`) for local checks.
