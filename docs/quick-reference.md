# Modelryx quick reference

Commands run from the repository root. Configure `.env` with real secrets first;
see [development](../DEVELOPMENT.md).

## Start and inspect

```powershell
docker compose up -d --build
docker compose ps
docker compose logs -f api
docker compose logs -f general-worker
docker compose logs -f db
```

Run `npm ci` then `npm run dev` separately from `front/`.
Open [localhost:5173](http://localhost:5173) and enter the API address and configured credentials.
API checks: [liveness](http://localhost:8000/health/live),
[readiness](http://localhost:8000/health/ready), [OpenAPI](http://localhost:8000/docs).

## External FreeCAD only

```powershell
docker compose up -d --build api general-worker step-worker
.\workers\freecad\scripts\start-freecad-server.ps1 -ListenAddress 0.0.0.0
```

In Docker Desktop, register `http://host.docker.internal:8090` under **Administration > Operations**.
Starting a worker alone does not register it. Without a matching enabled registration, FreeCAD
requires its configured external URL. External failures are surfaced without a local fallback.
Controlled CAD editing of FreeCAD and Inventor parts and AutoCAD drawings is on by default; see
[Controlled CAD editing](workers/cad-editing.md).

## Verification

```powershell
python -m pytest -q worker-sdk/tests
cd front
npm run typecheck
npm test
npm run build
npm run lint
```

See [testing](development/testing.md) for isolated database tests and native qualification.
There is no frontend `npm test` command.

## Operations

- Apply API code: `docker compose up -d --build api`.
- Apply Compose environment changes: recreate affected services with `docker compose up -d`.
- Rebuild STEP: `docker compose up -d --build step-worker`.
- External FreeCAD: [worker README](../workers/freecad/README.md).
- Native selection/preprocessors: [agent README](../local_cad_agent/README.md).
- REST API: [reference](development/api.md).
- Database schema and upgrades: [migrations](operations/database-migrations.md).
- Backup, restore and restore drills: [backup and restore](operations/backup-and-restore.md).
- Optional S3 utilities: [scope](development/s3-operations.md).

`docker compose down -v` deletes persistent volumes; it is not a normal restart command.
