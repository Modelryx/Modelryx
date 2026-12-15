# Modelryx MCP server

The Modelryx MCP server (plan item L3) lets Claude Desktop, Claude Code, IDEs and other agents
that speak the [Model Context Protocol](https://modelcontextprotocol.io) query Modelryx with the
same read-only tools Ask Modelryx uses (see the [tool catalog](tools.md#tool-catalog)). Each
person connects with a personal MCP token, and every call runs with that person's own
permissions. No AI provider is involved on the Modelryx side, and nothing is changed except an
audit record of each call.

## Turning it on

The server is off by default. An administrator sets:

| Setting | Default | Meaning |
| --- | --- | --- |
| `MODELRYX_MCP_ENABLED` | `false` | Serve `POST /api/v1/mcp` and allow people to create MCP tokens |
| `MODELRYX_MCP_TOKEN_DEFAULT_DAYS` | `90` | Lifetime of a token when none is chosen |
| `MODELRYX_MCP_TOKEN_MAX_DAYS` | `365` | Longest lifetime a person can choose |
| `MODELRYX_MCP_MAX_TOKENS_PER_USER` | `10` | Active (unrevoked, unexpired) tokens per person |

Turning it off makes the endpoint answer 404 at once; existing tokens work again if it is turned
back on, unless they expired or were revoked. The endpoint must be reachable by the MCP client
over HTTPS in production (the same host and reverse proxy as the API).

## Connecting a client

In the web app, open the account menu (your initials) and choose **Connect AI tools**. Name the
token (for example "Claude Desktop on my laptop"), pick how long it lasts and choose **Create
token**. The token is shown once, with set-up text for the common clients:

- **Claude Code**:
  `claude mcp add --transport http modelryx https://<host>/api/v1/mcp --header "Authorization: Bearer <token>"`
- **Claude Desktop** (`claude_desktop_config.json`, needs Node.js for the `mcp-remote` bridge):

  ```json
  {
    "mcpServers": {
      "modelryx": {
        "command": "npx",
        "args": ["-y", "mcp-remote", "https://<host>/api/v1/mcp", "--header", "Authorization:${MODELRYX_AUTH}"],
        "env": { "MODELRYX_AUTH": "Bearer <token>" }
      }
    }
  }
  ```

- **Other clients** (VS Code, Cursor, agent frameworks): add a Streamable HTTP server with the
  URL above and an `Authorization: Bearer <token>` header.

The same page lists your tokens with when each was created, last used and expires, and revokes
them. Tokens are also invalidated by a password change, by an administrator's **Sign out all
sessions**, and when the account is deactivated.

## What clients can do

`tools/list` returns every tool in the [tool catalog](tools.md#tool-catalog), in catalog order,
each marked read-only (`readOnlyHint`). `tools/call` validates the arguments against the tool's
schema, runs the tool with the token owner's permissions within `MODELRYX_AI_TOOL_TIMEOUT_SECONDS`,
rechecks read access and content versions for everything in the result, and returns it as JSON
text plus `structuredContent` (`summary`, `data`). Results over 48,000 characters are refused.

Errors never reveal more than the person may see:

- An item or revision that does not exist and one the person cannot read give the same result:
  `isError: true` with `unavailable: Requested data is unavailable or inaccessible.`
- Search results, counts and where-used lists contain only readable items.
- Arguments that do not match the schema give `invalid_arguments`; an unknown tool name is a
  JSON-RPC `-32602` error.

Each call is recorded in the audit log as `ai.mcp.tool_call` with the tool, status, error code,
duration and the client's name; creating and revoking tokens are recorded as
`ai.mcp.token_created` and `ai.mcp.token_revoked`.

## Protocol support

The endpoint speaks Streamable HTTP and answers every request with a single JSON response. It is
dual-era:

| Clients | Behaviour |
| --- | --- |
| Protocol `2026-07-28` | Stateless requests with `_meta` version, client info and capabilities; `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers are checked against the body (`-32020` on a mismatch, base64 header values decoded); `server/discover`; results carry `resultType`, and list results `ttlMs` and `cacheScope: private` |
| Protocols `2025-03-26` to `2025-11-25` | `initialize` handshake (the requested version is echoed if supported, otherwise `2025-11-25`), `notifications/initialized` (202), `ping`, `tools/list`, `tools/call`; no `Mcp-Session-Id` is issued |

An unsupported version is a 400 with `-32022` and the supported list. GET and DELETE answer 405
(there is no standalone event stream and no session). Requests with an `Origin` header that is
not in `MODELRYX_CORS_ORIGINS` are refused with 403 (DNS-rebinding protection). Batches,
resources, prompts, sampling and elicitation are not supported. OAuth sign-in for MCP clients is
not offered yet: clients use the bearer token.

## Testing

`server/tests/test_mcp_server.py` covers token creation, listing and revocation, the 401 cases
(missing, wrong, revoked, expired, auth version changed, account deactivated, ordinary sign-in
tokens), both protocol eras and header validation, and the visibility matrix (administrator,
project owner, project member and an outsider calling each tool on a project-restricted item):
the outsider's results are identical to those for an item that does not exist, and searches
never list or count it.
