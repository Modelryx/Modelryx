# Security Documentation

Security guidelines and best practices for Modelryx.

For vulnerability reporting, follow the [security policy](../../SECURITY_POLICY.md).
For deployment configuration, use the [deployment guide](../operations/deployment.md).

## Contents

- **[browser-sessions.md](browser-sessions.md)** - Web app sign-in sessions and security headers
  - Access token in memory, HttpOnly refresh cookie, rotation and sign-out
  - Session settings and the same-site requirement
  - Content Security Policy and headers for the API and the web app host
- **[sign-in-protection.md](sign-in-protection.md)** - Sign-in throttling and account lockout
  - Per-address and per-account limits
  - Lockout that does not block the account owner's known clients
  - Client addresses behind a reverse proxy
- **[worker-security.md](worker-security.md)** - CAD worker security model
  - Worker authentication
  - Shared-key headers and TLS boundaries
  - Authorization policies
  - Secure communication
  - Security best practices

- **[read-access.md](read-access.md)** - Who can read which items
  - Projects, membership, General items and reuse across projects
  - Draft visibility
  - Where the rule is enforced
- **[MCP server tokens](../ai/mcp-server.md)** - Personal tokens for MCP clients
  - Accepted only on the read-only MCP endpoint; stored as SHA-256 hashes, shown once
  - Expire, can be revoked, and end with a password change or sign out everywhere

## Quick Links

- **[Back to Documentation Index](../README.md)**
- **[Operations Documentation](../operations/README.md)**
- **[Development Documentation](../development/README.md)**
- **[Architecture Documentation](../architecture/README.md)**
- **[AI Features Documentation](../ai/README.md)**
- **[CAD Workers Documentation](../workers/README.md)**

## Related Resources

- Environment configuration and secrets management - see [DEVELOPMENT.md](../../DEVELOPMENT.md#environment-setup)
- Worker deployment with security - see [workers/](../workers/README.md)
