# Getting started

This guide covers everything needed to configure, run, and deploy Modelryx: the full
setup steps, configuration settings, optional AI providers, the external FreeCAD
server, production deployment, and custom CAD workers. The [README](../README.md)
has the short version.

## Initial release scope

Modelryx is in development ahead of its first public release. This repository
provides STEP processing and a separately deployed FreeCAD (`.FCStd`) worker.
Additional CAD systems require independently deployed workers and their own runtime licenses. See the component
guides for environment requirements and processing limitations.

`python -m modelryx.migrate` creates the schema for a new installation and upgrades an
existing one; see [database schema creation and upgrades](operations/database-migrations.md).
Backups capture the database and stored files together; see
[backup and restore](operations/backup-and-restore.md). A public release version and date
have not yet been assigned.

## Install and run

### Prerequisites

- **Docker Engine with Docker Compose v2**
- **Node.js** v22.12+ (for the frontend)
- **Python** v3.11+ only for host Python development; the Docker images supply their own Python runtime.
- Sufficient memory and disk for CAD workloads. If you enable the separate FreeCAD service, its default container memory limit is 8 GiB.

### 1. Clone the repository

```bash
# Clone the repository
git clone https://github.com/Modelryx/Modelryx.git
cd Modelryx
```

### 2. Configure the project

On Windows, run the configuration helper from the repository root in PowerShell:

```powershell
.\scripts\configure-project.ps1
```

The helper prompts for the environment, bootstrap administrator credentials, and an
optional local FreeCAD executable. It generates missing database, JWT, and worker
secrets and creates or updates these local configuration files:

| File | Purpose |
|------|---------|
| `.env` | Docker Compose settings and shared service credentials |
| `server/.env` | Host Python API settings, including a localhost database connection |
| `.modelryx.local.props` | Local FreeCAD executable path for MSBuild tooling |

Existing settings are generally preserved; explicit parameters override them. To
generate configuration without prompts, use:

```powershell
.\scripts\configure-project.ps1 -NonInteractive
```

If no administrator password is already configured, this mode generates one and
stores it in `.env`. Read `MODELRYX_BOOTSTRAP_ADMIN_PASSWORD` there before signing in.
Use `-PostgresPort 5433` if the default host database port is occupied. To generate keys for
Windows CAD workers, add `-CadWorkers inventor,autocad,solidedge,solidworks,nx,creo` (any subset);
see [worker security](security/worker-security.md). To install
the optional Windows Local CAD Agent for local file selection, add
`-InstallLocalCadAgent`; see the [agent guide](../local_cad_agent/README.md).

For manual configuration (including Linux and macOS), copy the root template and
generate a separate value for each required secret:

```bash
cp .env.example .env

# Generate secure environment variables
python3 << 'EOF'
import secrets
print(f"POSTGRES_PASSWORD={secrets.token_urlsafe(16)}")
print(f"MODELRYX_JWT_SECRET={secrets.token_urlsafe(32)}")
print(f"MODELRYX_STEP_WORKER_KEY={secrets.token_urlsafe(32)}")
print(f"MODELRYX_STEP_HEARTBEAT_KEY={secrets.token_urlsafe(32)}")
print(f"MODELRYX_BOOTSTRAP_ADMIN_PASSWORD={secrets.token_urlsafe(16)}")
EOF

# Edit .env and replace the corresponding placeholders with these values
```

For a second clone or a fresh test installation, first set a unique
`COMPOSE_PROJECT_NAME` in its `.env`. Clones otherwise share the default
`modelryx-platform` Docker project and existing data. See
[multiple clones and Docker data](../DEVELOPMENT.md#multiple-clones-and-existing-docker-data)
for port conflicts and credential reuse.

Before starting services, review these settings in `.env`:

| Setting | What to configure |
|---------|-------------------|
| `POSTGRES_PASSWORD` | Database password; use a generated URL-safe value |
| `MODELRYX_JWT_SECRET` | Secret used to sign authentication tokens |
| `MODELRYX_STEP_WORKER_KEY`, `MODELRYX_STEP_HEARTBEAT_KEY` | Keys for server-to-STEP calls and STEP heartbeats; add one key per external worker as described in [worker security](security/worker-security.md) |
| `MODELRYX_INTERNAL_WORKER_KEY` | Legacy shared worker key; still works on its own for existing installs, remove it once every worker has its own key |
| `MODELRYX_API_BIND_ADDRESS`, `MODELRYX_STEP_WORKER_BIND_ADDRESS` | Host addresses the API and STEP worker are published on (default `127.0.0.1`) |
| `MODELRYX_BOOTSTRAP_ADMIN_USERNAME`, `MODELRYX_BOOTSTRAP_ADMIN_PASSWORD` | Credentials for the initial administrator account |
| `MODELRYX_ENVIRONMENT` | `development` for local setup; `production` enables stricter secret validation |
| `MODELRYX_POSTGRES_PORT` | Host PostgreSQL port (default `5432`) |
| `MODELRYX_SERVER_URL` | Server address reachable by clients (default `http://localhost:8000`) |
| `MODELRYX_CORS_ORIGINS` | JSON array of permitted frontend origins (default `["http://localhost:5173"]`) |

Keep configuration files containing credentials private and out of version control.
Changing `POSTGRES_PASSWORD` in a file does not update an existing database's
password; update the database credentials separately. For a host Python API, also
configure `server/.env` as described in [DEVELOPMENT.md](../DEVELOPMENT.md#host-python-api).
Optional AI settings are covered in [AI Support](#ai-support), and external FreeCAD
setup is covered in the [FreeCAD worker guide](../workers/freecad/README.md).

After editing configuration on an existing deployment, run `docker compose up -d`
to recreate affected services; a plain restart does not apply changed Compose
environment variables.

### 3. Start the backend and frontend

Start the API, database, and workers from the repository root:

```bash
docker compose up --build
```

In a separate terminal, install and start the frontend:

```bash
cd front
npm ci
npm run dev
```

Open http://localhost:5173. The frontend is a React and TypeScript application
served by Vite, with hot reload during development. On the login screen, use
`http://localhost:8000` as the server URL. For a production frontend build, run
`npm run build` in `front`; deploy the generated `dist` files with a web
server configured for single-page application routing. Configure the API's
`MODELRYX_CORS_ORIGINS` for the deployed frontend origin.

### 4. Sign in

Use your configured bootstrap credentials:

- **Username:** `MODELRYX_BOOTSTRAP_ADMIN_USERNAME` (template: `admin`)
- **Password:** the value of `MODELRYX_BOOTSTRAP_ADMIN_PASSWORD` in `.env`

### 5. Upload a STEP file

STEP files (`.step`, `.stp`) need no local software. On **New Item**, choose
**Upload STEP File** and pick the file in the browser dialog. The STEP service in
the Compose stack processes it after check-in.

### 6. Enable Open CAD File for FreeCAD

To use **Open CAD File** with `.FCStd` files, install FreeCAD, the Local CAD Agent,
and a registered FreeCAD preprocessor on each user's local machine. Docker worker
startup alone does not set up local file selection and dependency packaging.
The client preprocessor must match an enabled server worker registration.

Follow [Enable Open CAD File for FreeCAD](../DEVELOPMENT.md#enable-open-cad-file-for-freecad)
for prerequisites, installation commands, registration, and a verification step.

## AI Support

Modelryx supports optional OpenAI, Anthropic Claude, Gemini, and OpenAI-compatible
chat providers. An independently configured OpenAI-compatible embedding gateway
enables semantic retrieval. These integrations support:

- **Natural-language engineering search** - Interpret requests as validated search filters, with optional embeddings for semantic retrieval.
- **Context-aware assistance** - Ask about item metadata, revision history, assemblies, validation findings, and the selected model using authorized project data.
- **Grounded answers and explanations** - Retrieve engineering knowledge and explain revision comparisons or validation findings using supporting evidence.

For an OpenAI-compatible chat and embedding gateway, configure `.env` before
starting the API. For native chat providers, follow the [provider setup guide](ai/providers.md).

```dotenv
MODELRYX_AI_GATEWAY_BASE_URL=https://your-gateway.example/v1
MODELRYX_AI_GATEWAY_API_KEY=replace-me
MODELRYX_AI_CHAT_MODEL=your-chat-model
MODELRYX_AI_EMBEDDING_MODEL=your-embedding-model
MODELRYX_AI_EMBEDDING_DIMENSIONS=1536
```

The gateway must support the OpenAI-compatible `/chat/completions` and `/embeddings`
operations for the corresponding features. Embeddings must have 1536 dimensions to
match the database schema. Keep gateway credentials on the server.

AI configuration is optional. Without a configured provider, structured search, lexical retrieval,
revision comparison, validation, and BOM analysis remain available; generated answers
and vector retrieval require chat and embedding configuration, respectively. AI requests
respect existing access controls, and generated explanations do not change engineering
records. Check `/api/v1/ai/status` for configuration and indexing status.

See the [AI documentation](ai/README.md) for capabilities, setup, and limitations.

## Development Setup

Use the split Docker backend/host frontend setup above, or install the worker SDK and server
editable packages for host Python development. The entry point is `modelryx.api.main:app`;
PostgreSQL must include pgvector. See [DEVELOPMENT.md](../DEVELOPMENT.md) for database initialization,
environment files, CORS, checks and the supported service names.

## External FreeCAD server

The main Compose stack contains the API, database, general orchestrator and STEP service.
FreeCAD runs only as a separate HTTP worker, without platform database or object-volume access.
Copy `workers/freecad/.env.example` to `workers/freecad/.env` and set its worker key.
Start it with `workers/freecad/scripts/start-freecad-server.ps1`; for Docker Desktop use
`-ListenAddress 0.0.0.0`, then register `http://host.docker.internal:8090` in
**Administration > Operations > Register server**. Give the server the same key for that URL in
`MODELRYX_CAD_WORKER_KEYS`.
On another host use a reachable private/TLS URL. See [FreeCAD](../workers/freecad/README.md).

Extraction, metadata, geometry and previews run on the external server. Without a registration
or configured external URL, FreeCAD processing is unavailable. Controlled CAD editing of
FreeCAD and Inventor parts and AutoCAD drawings is on by default ([Controlled CAD editing](workers/cad-editing.md)). Open CAD File requires the separately installed
local preprocessor; it only resolves references, rebases copies and packages source documents.


## Deployment

### Production Deployment

For production deployment:

1. **Read [deployment.md](operations/deployment.md)** - Complete deployment guide
2. **Review [security best practices](security/worker-security.md)** - Worker authentication and security
3. **Set up monitoring** - Health checks and logging

Plan recovery for both database metadata and stored files with
[backup and restore](operations/backup-and-restore.md), and apply schema upgrades with
[`python -m modelryx.migrate`](operations/database-migrations.md).

Set production values in `.env`, including `MODELRYX_ENVIRONMENT=production`,
`MODELRYX_SERVER_URL`, exact frontend CORS origins, and independent secrets. Configure
TLS and the production frontend as described in the deployment guide, then start
and verify the backend:

```bash
docker compose up -d --build
curl https://your-domain.com/health/ready
```

See [S3 object operations](development/s3-operations.md) for the optional Python
storage component. Application file workflows currently use local storage.

## Adding Custom CAD Workers

Modelryx is designed to be extended with custom CAD workers for your tools and formats.

Start with the [New CAD Worker Guide](workers/new-cad-worker-guide.md) which includes:
- Worker architecture and contract
- HTTP API specification
- Authentication with `X-Modelryx-Worker-Key`
- Deployment options (Docker, native, external)
- Testing and debugging

Example workers included:
- **FreeCAD** - Native FCStd conversion, metadata extraction and standalone external-worker reference
- **STEP** - Universal 3D model processing
- Use the [worker SDK](../worker-sdk/README.md) for the generic native-worker contract; STEP uses a separate geometry-service contract.
