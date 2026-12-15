import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GlossaryPanel, type GlossaryTerm } from './GlossaryPanel';

const proposal: GlossaryTerm = {
  id: 'g1',
  term: 'ss',
  meaning: 'stainless steel',
  status: 'PROPOSED',
  origin: 'feedback',
  support_count: 3,
  notes: null,
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:00Z',
  reviewed_at: null,
};

afterEach(() => vi.unstubAllGlobals());

describe('Search glossary', () => {
  it('lists learned proposals with their support and activates one', async () => {
    let rows = [proposal];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      let body: unknown = rows;
      if (init?.method === 'POST' && url.endsWith('/g1/status')) {
        rows = [];
        body = { ...proposal, status: 'ACTIVE' };
      } else if (init?.method === 'POST' && url.endsWith('/ai/glossary/learn')) {
        body = { examined: 4, proposed: 1, updated: 2, skipped: 1 };
      }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<GlossaryPanel />);
    const row = (await screen.findByText('stainless steel')).closest('tr') as HTMLElement;
    expect(within(row).getByText('3')).toBeInTheDocument();
    expect(within(row).getByText('Learned')).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0][0])).toContain('/ai/glossary?status=PROPOSED');
    fireEvent.click(within(row).getByRole('button', { name: 'Activate' }));
    expect(
      await screen.findByText('Search now reads "ss" as "stainless steel".')
    ).toBeInTheDocument();
    const status = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/g1/status'));
    expect(JSON.parse(String(status?.[1]?.body))).toEqual({ status: 'ACTIVE' });
    fireEvent.click(screen.getByRole('button', { name: 'Check approved feedback' }));
    expect(
      await screen.findByText('Checked approved feedback: 1 new proposal(s), 2 updated.')
    ).toBeInTheDocument();
  });

  it('adds a term by hand and shows server errors', async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) =>
      init?.method === 'POST'
        ? new Response(
            JSON.stringify({ detail: '"bkt" already means "bracket"; retire it first' }),
            {
              status: 409,
              headers: { 'Content-Type': 'application/json' },
            }
          )
        : new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } })
    );
    vi.stubGlobal('fetch', fetchMock);
    render(<GlossaryPanel />);
    expect(await screen.findByText('No terms in this list.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Term'), { target: { value: 'bkt' } });
    fireEvent.change(screen.getByLabelText('Read as'), { target: { value: 'bracket' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add term' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('already means');
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ term: 'bkt', meaning: 'bracket' });
  });
});
