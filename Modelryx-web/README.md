# Modelryx website

Static documentation and downloads site for Modelryx. Plain HTML, CSS and JavaScript:
no build step and no dependencies, so it works on GitHub Pages or any static host,
and you can open `index.html` straight from disk.

## Pages

| File | Content |
| --- | --- |
| `index.html` | AI-powered positioning, Ask Modelryx, AI capabilities, PDM foundation, supported CAD systems |
| `getting-started.html` | Prerequisites, configuration helper, Compose startup, sign-in |
| `configuration.html` | `.env` settings, worker keys, networking, AI, production checklist |
| `architecture.html` | Components, data model, processing flow, security boundaries |
| `cad-worker-guide.html` | Designing a CAD worker against the worker contract |
| `worker-setup.html` | Installing, keying, registering and verifying AutoCAD/Inventor/FreeCAD workers |
| `downloads.html` | CAD worker packages (rendered from `assets/downloads.js`) |
| `faq.html` | FAQ and troubleshooting |
| `changelog.html` | Highlights from `changelog.md` |

## Publishing a worker package

1. Attach the worker ZIPs to a GitHub release (or any HTTPS location).
2. In `assets/downloads.js`, set the worker's `version`, `releaseNotes`, and each package's
   `url` and `sha256`. Packages with an empty `url` show as "coming soon".

## Preview locally

```sh
python3 -m http.server 8000 --directory Modelryx-web
```

## Deploying

`.github/workflows/pages.yml` publishes this folder to GitHub Pages when it changes on `main`
(or when run manually). Enable it once in the repository's **Settings → Pages** by choosing
**GitHub Actions** as the source.

## Editing

Each page carries the same header, navigation and footer. When you add a page, add it to the
`<nav>` in every page. The "On this page" list is built automatically from `h2` headings
that have an `id`. Keep content in step with the repository docs it summarizes, which remain
authoritative.
