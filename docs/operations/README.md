# Operations Documentation

Guides for deploying, managing, and maintaining Modelryx in production environments.

## Contents

- **[deployment.md](deployment.md)** - Production deployment guide
  - Docker Compose deployment
  - Environment configuration
  - CAD worker resource requirements
  - Health check endpoints
  - Service selection and operational verification

- **[https.md](https.md)** - One HTTPS address for the web app and the API, certificates, and the change from plain HTTP

- **[notifications.md](notifications.md)** - Emails and webhooks for reviews, releases and failed processing

- **[object-storage.md](object-storage.md)** - Local volume or S3-compatible bucket for files, credentials, host-local scratch, and moving an installation to S3

- **[backup-and-restore.md](backup-and-restore.md)** - Consistent backups of PostgreSQL and the object volume, restore into an empty stack, and restore drills

- **[storage-cleanup.md](storage-cleanup.md)** - Finding missing files and deleting files that nothing uses

- **[database.md](database.md)** - Database schema and configuration
  - Database schema overview
  - Schema creation and upgrade overview
  - Model ownership and connection configuration
  - Troubleshooting

- **[database-migrations.md](database-migrations.md)** - Creating the schema, upgrading existing installations, and adopting pre-migration databases

- **[third-party-licensing.md](third-party-licensing.md)** - Dependency licenses and release packaging

## Quick Links

- **[Back to Documentation Index](../README.md)**
- **[Development Documentation](../development/README.md)**
- **[Security Documentation](../security/README.md)**
- **[Architecture Documentation](../architecture/README.md)**
- **[AI Features Documentation](../ai/README.md)**
- **[CAD Workers Documentation](../workers/README.md)**
