import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Button } from '../components/Button';
import { PageHeader } from '../components/PageHeader';
import { api, serverApiUrl } from '../workflow-api';

export type McpToken = {
  id: string;
  name: string;
  token_prefix: string;
  created_at: string;
  last_used_at: string | null;
  expires_at: string;
  revoked_at: string | null;
  active: boolean;
};

type McpTokenList = { enabled: boolean; endpoint_path: string; tokens: McpToken[] };
type CreatedToken = McpToken & { token: string };

const EXPIRY_OPTIONS = [
  { days: 30, label: '30 days' },
  { days: 90, label: '90 days' },
  { days: 365, label: '1 year' },
];

function dateLabel(value: string | null) {
  return value ? new Date(value).toLocaleDateString() : '—';
}

function tokenStatus(token: McpToken) {
  if (token.revoked_at) return 'Revoked';
  if (token.active) return 'Active';
  return new Date(token.expires_at) <= new Date() ? 'Expired' : 'Signed out';
}

/** Client set-up snippets with the new token filled in; shown once, right after creating it. */
export function mcpClientSnippets(url: string, token: string) {
  return {
    claudeCode: `claude mcp add --transport http modelryx ${url} --header "Authorization: Bearer ${token}"`,
    desktop: JSON.stringify(
      {
        mcpServers: {
          modelryx: {
            command: 'npx',
            args: ['-y', 'mcp-remote', url, '--header', 'Authorization:${MODELRYX_AUTH}'],
            env: { MODELRYX_AUTH: `Bearer ${token}` },
          },
        },
      },
      null,
      2
    ),
  };
}

/**
 * Personal MCP tokens: let Claude Desktop, Claude Code, IDEs and other MCP clients use the
 * read-only Modelryx tools with this person's own permissions.
 */
export function McpConnections() {
  const [list, setList] = useState<McpTokenList>();
  const [error, setError] = useState('');
  const [name, setName] = useState('');
  const [days, setDays] = useState(90);
  const [created, setCreated] = useState<CreatedToken>();
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      api<McpTokenList>('/me/mcp-tokens')
        .then(setList)
        .catch((reason: Error) => setError(reason.message)),
    []
  );
  useEffect(() => {
    void load();
  }, [load]);

  const url = new URL(serverApiUrl(list?.endpoint_path ?? '/mcp'), window.location.origin).href;

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const token = await api<CreatedToken>('/me/mcp-tokens', 'POST', {
        name: name.trim(),
        expires_in_days: days,
      });
      setCreated(token);
      setName('');
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to create the token');
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (token: McpToken) => {
    setError('');
    try {
      await api(`/me/mcp-tokens/${token.id}`, 'DELETE');
      if (created?.id === token.id) setCreated(undefined);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to revoke the token');
    }
  };

  const snippets = created ? mcpClientSnippets(url, created.token) : undefined;
  return (
    <section className="page mcp-page">
      <PageHeader title="Connect AI tools" />
      <p className="mcp-intro">
        Let Claude Desktop, Claude Code, IDEs and other MCP clients look up Modelryx items, BOMs,
        where-used, drawings and processing status. The tools are read-only and see only what you
        can see. Each token works until it expires, you revoke it, or your password or sign-in is
        reset.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!list && !error && <p role="status">Loading…</p>}
      {list && !list.enabled && (
        <p className="mcp-disabled">
          The Modelryx MCP server is turned off. Ask a Modelryx administrator to turn it on.
        </p>
      )}
      {list?.enabled && (
        <>
          <dl className="overview-facts mcp-endpoint">
            <div>
              <dt>Server URL</dt>
              <dd>
                <code>{url}</code>
              </dd>
            </div>
          </dl>
          <form className="mcp-create" onSubmit={(event) => void create(event)}>
            <label>
              Token name
              <input
                value={name}
                maxLength={100}
                placeholder="For example: Claude Desktop on my laptop"
                onChange={(event) => setName(event.target.value)}
              />
            </label>
            <label>
              Expires after
              <select value={days} onChange={(event) => setDays(Number(event.target.value))}>
                {EXPIRY_OPTIONS.map((option) => (
                  <option key={option.days} value={option.days}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <Button type="submit" disabled={busy || !name.trim()}>
              Create token
            </Button>
          </form>
        </>
      )}
      {created && snippets && (
        <div className="mcp-created" role="status">
          <h2>Copy your token now</h2>
          <p>It is shown only once. Anyone with it can read what you can read in Modelryx.</p>
          <pre aria-label="New MCP token">{created.token}</pre>
          <h3>Claude Code</h3>
          <pre>{snippets.claudeCode}</pre>
          <h3>Claude Desktop (claude_desktop_config.json, needs Node.js)</h3>
          <pre>{snippets.desktop}</pre>
          <Button variant="secondary" onClick={() => setCreated(undefined)}>
            Done
          </Button>
        </div>
      )}
      {list && list.tokens.length > 0 && (
        <table className="mcp-tokens">
          <thead>
            <tr>
              <th>Name</th>
              <th>Token</th>
              <th>Created</th>
              <th>Last used</th>
              <th>Expires</th>
              <th>Status</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {list.tokens.map((token) => (
              <tr key={token.id}>
                <td>{token.name}</td>
                <td>
                  <code>{token.token_prefix}…</code>
                </td>
                <td>{dateLabel(token.created_at)}</td>
                <td>{dateLabel(token.last_used_at)}</td>
                <td>{dateLabel(token.expires_at)}</td>
                <td>{tokenStatus(token)}</td>
                <td>
                  {!token.revoked_at && (
                    <Button variant="secondary" onClick={() => void revoke(token)}>
                      Revoke
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {list?.enabled && list.tokens.length === 0 && <p>You have no MCP tokens yet.</p>}
    </section>
  );
}
