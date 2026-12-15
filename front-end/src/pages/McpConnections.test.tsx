import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { McpConnections, mcpClientSnippets, type McpToken } from './McpConnections';

const token: McpToken = {
  id: 't1',
  name: 'Laptop',
  token_prefix: 'mdxmcp_abcd',
  created_at: '2026-12-01T10:00:00Z',
  last_used_at: null,
  expires_at: '2099-01-01T00:00:00Z',
  revoked_at: null,
  active: true,
};

function respond(routes: (url: string, init?: RequestInit) => unknown) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const body = routes(String(input), init);
    return body === undefined
      ? new Response(null, { status: 204 })
      : new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe('Connect AI tools', () => {
  it('says when the MCP server is turned off', async () => {
    respond(() => ({ enabled: false, endpoint_path: '/api/v1/mcp', tokens: [] }));
    render(<McpConnections />);
    expect(await screen.findByText(/MCP server is turned off/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Create token' })).not.toBeInTheDocument();
  });

  it('creates a token, shows it once with client set-up, and revokes tokens', async () => {
    let tokens: McpToken[] = [token];
    const fetchMock = respond((url, init) => {
      if (init?.method === 'POST') {
        const created = { ...token, id: 't2', name: 'Desktop', token: 'mdxmcp_secret' };
        tokens = [created, ...tokens];
        return created;
      }
      if (init?.method === 'DELETE') {
        tokens = tokens.map((row) =>
          url.endsWith(row.id) ? { ...row, revoked_at: '2026-12-02T00:00:00Z', active: false } : row
        );
        return undefined;
      }
      return { enabled: true, endpoint_path: '/api/v1/mcp', tokens };
    });
    render(<McpConnections />);
    expect(await screen.findByText('Laptop')).toBeInTheDocument();
    expect(screen.getByText(/\/api\/v1\/mcp$/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Token name'), { target: { value: 'Desktop' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create token' }));
    expect(await screen.findByLabelText('New MCP token')).toHaveTextContent('mdxmcp_secret');
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ name: 'Desktop', expires_in_days: 90 });
    expect(screen.getByText(/claude mcp add --transport http modelryx/)).toBeInTheDocument();
    const row = (await screen.findByText('Laptop')).closest('tr') as HTMLElement;
    fireEvent.click(within(row).getByRole('button', { name: 'Revoke' }));
    expect(await within(row).findByText('Revoked')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(screen.queryByLabelText('New MCP token')).not.toBeInTheDocument();
  });

  it('builds client snippets that keep the token out of the command arguments for Desktop', () => {
    const snippets = mcpClientSnippets('https://pdm.example/api/v1/mcp', 'mdxmcp_x');
    expect(snippets.claudeCode).toBe(
      'claude mcp add --transport http modelryx https://pdm.example/api/v1/mcp --header "Authorization: Bearer mdxmcp_x"'
    );
    const desktop = JSON.parse(snippets.desktop).mcpServers.modelryx;
    expect(desktop.args).toContain('Authorization:${MODELRYX_AUTH}');
    expect(desktop.env.MODELRYX_AUTH).toBe('Bearer mdxmcp_x');
  });
});
