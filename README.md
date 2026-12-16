# Modelryx Platform

**An open-source, AI-powered engineering data management platform** that brings together product data management (PDM), multi-CAD integration, intelligent search, automated CAD processing, and interactive 3D visualization—helping engineering teams manage models, assemblies, revisions, and related information in one collaborative environment.

**Website:** [modelryx.vercel.app](https://modelryx.vercel.app/)

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Contributions Welcome](https://img.shields.io/badge/contributions-welcome-brightgreen.svg)](CONTRIBUTING.md)

![Revision page with 3D model, details, and insights](docs/images/revision-overview.png)

## What is Modelryx?

Modelryx gives engineering teams a shared workspace for CAD models and the product
information around them: Items, revisions, immutable content versions, assemblies,
attachments, reviews, and approvals. Teams can inspect models in the browser,
search engineering metadata, and automate conversion and validation through CAD workers.
Optional AI assistance helps find and explain authorized engineering data.

The current focus is engineering data management and PDM. The extensible architecture
provides a foundation for broader product lifecycle management (PLM).

## Key Features

| Capability | What you can do |
| --- | --- |
| Product data management | Organize Items, revisions, CAD files, metadata, managed BOMs, and product relationships. |
| Engineering collaboration | Coordinate checkout, comments, reviews, and approvals with access controls. |
| CAD processing | Extract metadata, analyze geometry, validate data, and generate previews using STEP and independently deployed native CAD workers. |
| Browser visualization | Inspect 3D models and assembly occurrences, and view available drawing PDFs. |
| Engineering search and AI | Search structured engineering data; optionally add natural-language interpretation, semantic retrieval, and evidence-backed assistance. |
| Integration and extension | Use the REST API and worker protocol to connect applications, automate workflows, and integrate additional CAD systems. |
| Self-hosted deployment | Run the backend with Docker Compose, PostgreSQL with pgvector, and persistent local file storage. |

## Screenshots

| Library | Edit CAD dimensions with a review step |
| --- | --- |
| ![Library of parts and assemblies](docs/images/library.png) | ![Checking a FreeCAD dimension change before it is applied](docs/images/cad-edit-review.png) |

## Quick Start

You need Docker with Docker Compose v2 and Node.js 22.12+.

```bash
git clone https://github.com/Modelryx/Modelryx.git
cd Modelryx
cp .env.example .env        # then fill in the secrets; on Windows run .\scripts\configure-project.ps1 instead
docker compose up --build   # API, database, and workers
```

In a second terminal, start the web app:

```bash
cd front-end
npm ci
npm run dev
```

Open http://localhost:5173, use `http://localhost:8000` as the server URL, and sign in
with the bootstrap administrator from `.env`.

The [getting started guide](docs/getting-started.md) has the full steps: generating
secrets, every setting, AI providers, the FreeCAD server, and production deployment.

## Architecture

A React frontend talks to a FastAPI server backed by PostgreSQL with pgvector. A general
worker and a STEP worker run in Docker Compose; native CAD workers (FreeCAD is included
as the reference) run as separate HTTP services. See the
[platform architecture](docs/architecture/platform-architecture.md).

## Documentation

- [Getting started](docs/getting-started.md): install, configure, and deploy
- [Documentation index](docs/README.md): architecture, AI, operations, security, and workers
- [AI documentation](docs/ai/README.md): Ask Modelryx, providers, and limitations
- [New CAD worker guide](docs/workers/new-cad-worker-guide.md): connect another CAD system
- [REST API reference](docs/development/api.md)
- [DEVELOPMENT.md](DEVELOPMENT.md) and [CONTRIBUTING.md](CONTRIBUTING.md): work on Modelryx itself

## Community

- [GitHub issues](https://github.com/Modelryx/Modelryx/issues) for bugs and feature requests
- [Code of Conduct](code-of-conduct.md)
- [Security policy](SECURITY_POLICY.md) for reporting security concerns

## License

Modelryx is licensed under the [Apache License 2.0](LICENSE). Third-party components such as
FreeCAD, Open CASCADE Technology, and pythonocc-core keep their own licenses; see the
[third-party notices](THIRD_PARTY_NOTICES.md) and the
[third-party release guidance](docs/operations/third-party-licensing.md) before distributing
images or executables.
