import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PreviewBadge } from './PreviewBadge';

function serveStatus(status: number, body: unknown) {
  const fetchMock = vi.fn(
    async (_input: RequestInfo | URL) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      })
  );
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe('PreviewBadge', () => {
  it('shows Preview while the deployment is in the pilot stage', async () => {
    const fetchMock = serveStatus(200, { release_stage: 'preview' });
    render(<PreviewBadge />);
    expect(screen.getByText('Preview')).toBeInTheDocument();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(String(fetchMock.mock.calls[0][0])).toMatch(/\/ai\/status$/);
    expect(screen.getByText('Preview')).toHaveAttribute('title', expect.stringMatching(/pilot/));
  });

  it('hides the label once the release stage is general', async () => {
    serveStatus(200, { release_stage: 'general' });
    render(<PreviewBadge />);
    await waitFor(() => expect(screen.queryByText('Preview')).not.toBeInTheDocument());
  });

  it('keeps the label when the status cannot be read', async () => {
    const fetchMock = serveStatus(500, { detail: 'down' });
    render(<PreviewBadge />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.getByText('Preview')).toBeInTheDocument();
  });
});
