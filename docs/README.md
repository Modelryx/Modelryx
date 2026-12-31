# Modelryx Documentation

Welcome to the Modelryx documentation. Modelryx is an open-source engineering data management platform combining PDM, CAD processing, browser visualization, collaboration, and optional AI assistance.

## Choose a starting point

| Goal | Guide |
| --- | --- |
| Run the platform | [Quick start](../README.md#quick-start) and [getting started](getting-started.md) |
| Develop locally | [Development setup](../DEVELOPMENT.md) |
| Enable native file selection | [Local CAD Agent](../local_cad_agent/README.md) |
| Deploy FreeCAD processing | [FreeCAD service](../workers/freecad/README.md) |
| Configure AI | [Providers](ai/providers.md) and [read-only tools](ai/tools.md) |
| Operate a deployment | [Deployment guide](operations/deployment.md) |
| Integrate a CAD system | [Worker guide](workers/new-cad-worker-guide.md) |

## Contents

### [Architecture](./architecture/)
Core platform architecture and data model documentation.

- **[platform-architecture.md](./architecture/platform-architecture.md)** - Top-level system design, component boundaries, and request flows
- **[partmetadata-v1.md](./architecture/partmetadata-v1.md)** - CAD-neutral metadata specification for parts and assemblies
- **[cad-processing-framework.md](./architecture/cad-processing-framework.md)** - CAD processing pipelines, worker coordination, and artifact handling
- **[model-views.md](./architecture/model-views.md)** - Saved 3D views: contents, versions, sharing, API
- **[model-colors.md](./architecture/model-colors.md)** - Coloring a 3D model by material, class or state, and the links between BOM lines and 3D parts
- **[clash-check.md](./architecture/clash-check.md)** - Finding parts of a 3D model that take up the same space
- **[model-pmi.md](./architecture/model-pmi.md)** - Dimensions, tolerances and notes from the CAD file on the 3D model
- **[model-cad-views.md](./architecture/model-cad-views.md)** - The views that a CAD system saved with its dimensions and tolerances
- **[model-notes.md](./architecture/model-notes.md)** - Notes on parts of a 3D model, and 3D views in approval requests
- **[bom-export.md](./architecture/bom-export.md)** - BOMs and lists as Excel and CSV files
- **[item-import.md](./architecture/item-import.md)** - Existing items and their properties from Excel or CSV
- **[part-classification.md](./architecture/part-classification.md)** - Class tree, class attributes, item classes and standard part status

### [AI Subsystem](./ai/)
AI-assisted capabilities, from deterministic search to optional model-enhanced features.

- **[overview.md](./ai/overview.md)** - AI subsystem architecture and capability map
- **[assistant.md](./ai/assistant.md)** - Context-aware assistant, intents, and tool boundaries
- **[engineering-search.md](./ai/engineering-search.md)** - Deterministic engineering search, natural-language interpretation, and evaluation harness
- **[model-evaluation.md](./ai/model-evaluation.md)** - Measure AI search and assistant quality, latency, and cost per chat model

### [Workers](./workers/)
CAD worker APIs and integration guidance for the open-source platform.

- **[freecad-worker.md](./workers/freecad-worker.md)** - FreeCAD integration and usage
- **[cad-editing.md](./workers/cad-editing.md)** - Controlled CAD editing of FreeCAD parts
- **[step-worker.md](./workers/step-worker.md)** - Shared STEP and geometry processing service
- **[new-cad-worker-guide.md](./workers/new-cad-worker-guide.md)** - Guide for implementing custom CAD workers

### [Operations](./operations/)
Production deployment and database management.

- **[deployment.md](./operations/deployment.md)** - Production deployment and operations
- **[database.md](./operations/database.md)** - Database schema and data model

### [Development](./development/)
Development setup, testing, and API reference.

- **[testing.md](./development/testing.md)** - Testing strategy and frameworks
- **[api.md](./development/api.md)** - REST API reference and endpoints

### [Security](./security/)
Security guidelines and best practices.

- **[worker-security.md](./security/worker-security.md)** - CAD worker shared-key authentication, transport and ownership boundaries

## License information

- [Third-party notices](../THIRD_PARTY_NOTICES.md) - Component acknowledgments and license references
- [Third-party licensing](operations/third-party-licensing.md) - Source and binary release guidance

## Quick Reference

- **[quick-reference.md](./quick-reference.md)** - Developer and operator quick reference guide

## Getting Started

### First Time?

1. **Set up development environment:** [DEVELOPMENT.md](../DEVELOPMENT.md)
2. **Understand the architecture:** [platform-architecture.md](./architecture/platform-architecture.md)
3. **Learn the data model:** [partmetadata-v1.md](./architecture/partmetadata-v1.md)
4. **Explore AI capabilities:** [ai/overview.md](./ai/overview.md)
5. **Create a CAD worker:** [workers/new-cad-worker-guide.md](./workers/new-cad-worker-guide.md)

### Deploying to Production?

1. **Review deployment guide:** [operations/deployment.md](./operations/deployment.md)
2. **Plan backups:** [operations/backup-and-restore.md](./operations/backup-and-restore.md#back-up-every-day); daily, with an encrypted copy on another computer.
3. **Understand system requirements:** Hardware, ports, PostgreSQL setup
4. **Secure CAD workers:** [security/worker-security.md](./security/worker-security.md)
5. **Configure environment variables:** Secrets, CORS, TLS
6. **Set up monitoring:** Health checks and logging
7. **Test deployment:** Health check endpoints, sample API calls

### Contributing Code?

1. **Read contribution guide:** [CONTRIBUTING.md](../CONTRIBUTING.md)
2. **Set up development environment:** [DEVELOPMENT.md](../DEVELOPMENT.md)
3. **Write tests:** [development/testing.md](./development/testing.md)
4. **Review API spec:** [development/api.md](./development/api.md)
5. **Follow code style:** Python, TypeScript, and SQL conventions
6. **Submit PR:** Clear title, description, and test coverage

## All Documentation Categories

- **[operations/](./operations/)** - Deployment and database management
- **[development/](./development/)** - Testing, API reference, and development guides
- **[security/](./security/)** - Security guidelines and worker authentication
- **[architecture/](./architecture/)** - System design and data models
- **[ai/](./ai/)** - AI subsystem documentation
- **[workers/](./workers/)** - CAD worker implementation guides

## Project Structure

```
modelryx/
├── server/              # Python FastAPI backend API
├── front/               # React TypeScript frontend UI
├── workers/
│   ├── freecad/         # External FreeCAD worker and local preprocessor
│   └── step/            # STEP processor (built-in)
├── docs/                # Complete documentation
│   ├── operations/      # Deployment and operations
│   ├── development/     # Development and testing
│   ├── security/        # Security guidelines
│   ├── architecture/    # System architecture
│   ├── ai/              # AI subsystem
│   └── workers/         # Worker guides
├── scripts/             # Configuration and verification utilities
└── compose.yaml         # Docker Compose configuration
```

## Contributing

See [CONTRIBUTING.md](../CONTRIBUTING.md) for:
- Code style guide (Python, TypeScript, SQL)
- How to submit pull requests
- Testing requirements
- Development workflow

Refer to component-specific `README.md` files for detailed setup and development instructions.
