import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { Item, Revision } from '../api';
import { mockFetch } from '../test/fetch';
import { RevisionOverview } from './RevisionOverview';

const base = '/items/i1/revisions/r1';
const item = {
  id: 'i1',
  item_number: 'P-100',
  name: 'Bracket',
  item_type: 'PART',
  status: 'ACTIVE',
  description: 'Mounting bracket',
} as Item;
const revision = {
  id: 'r1',
  revision_code: 'B',
  cad_system: 'Inventor',
  native_format: 'ipt',
  state: 'READY',
  lifecycle_state: 'WORKING',
  checkout_status: 'AVAILABLE',
  created_at: '2026-12-01T10:00:00Z',
  metadata_json: { Material: 'Steel', Mass: 1.2, Nested: { a: 1 }, Empty: '' },
} as Revision;

function renderOverview(versionId?: string) {
  render(
    <MemoryRouter>
      <RevisionOverview
        item={item}
        revision={revision}
        basePath={base}
        versionId={versionId}
        thumbnail={<div>model image</div>}
      />
    </MemoryRouter>
  );
}

describe('Revision overview', () => {
  it('leads with the model and shows details, key properties and recent activity', async () => {
    const fetchMock = mockFetch(200, [
      {
        id: 'h1',
        action: 'revision.created',
        changed_by: 'ann',
        occurred_at: '2026-12-01T10:00:00Z',
      },
      {
        id: 'h2',
        action: 'approval.requested',
        changed_by: 'bob',
        occurred_at: '2026-12-03T10:00:00Z',
      },
    ]);
    renderOverview('v2');
    expect(screen.getByText('model image')).toBeInTheDocument();
    expect(screen.getByText('P-100')).toBeInTheDocument();
    expect(screen.getByText('Inventor')).toBeInTheDocument();
    expect(screen.getByText('Mounting bracket')).toBeInTheDocument();
    // Lifecycle, processing and checkout are shown by the header chips instead.
    expect(screen.queryByText('Lifecycle')).not.toBeInTheDocument();
    expect(screen.queryByText('Checkout')).not.toBeInTheDocument();
    // Only simple, non-empty declared values are listed.
    expect(screen.getByText('Steel')).toBeInTheDocument();
    expect(screen.getByText('1.2')).toBeInTheDocument();
    expect(screen.queryByText('Nested')).not.toBeInTheDocument();
    expect(screen.queryByText('Empty')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'All properties' })).toHaveAttribute(
      'href',
      `${base}?section=properties&version=v2`
    );
    for (const [label, section] of [
      ['Where used', 'relationships'],
      ['Files', 'revision-files'],
      ['Versions', 'versions'],
    ]) {
      expect(screen.getByRole('link', { name: label })).toHaveAttribute(
        'href',
        base + '?section=' + section + '&version=v2'
      );
    }
    const entries = await screen.findAllByRole('listitem');
    expect(entries.map((entry) => entry.querySelector('span')?.textContent)).toEqual([
      'approval requested',
      'revision created',
    ]);
    expect(fetchMock.mock.calls[0][0]).toContain(`${base}/history`);
    expect(screen.getByRole('link', { name: 'Full history' })).toHaveAttribute(
      'href',
      `${base}?section=history&version=v2`
    );
  });

  it('says when there are no declared properties or activity', async () => {
    mockFetch(200, []);
    render(
      <MemoryRouter>
        <RevisionOverview
          item={item}
          revision={{ ...revision, metadata_json: null }}
          basePath={base}
          thumbnail={null}
        />
      </MemoryRouter>
    );
    expect(screen.getByText('No declared properties on this revision.')).toBeInTheDocument();
    expect(await screen.findByText('No activity yet.')).toBeInTheDocument();
  });

  it('lists what Modelryx noticed about the revision', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const body = String(input).includes('/ai/items/i1/revisions/r1/insights')
          ? {
              item_id: 'i1',
              revision_id: 'r1',
              checks: { duplicates: 'checked' },
              insights: [
                {
                  code: 'LIKELY_DUPLICATE',
                  severity: 'warning',
                  title: 'Likely duplicate',
                  message: 'P-100 B looks like a likely duplicate of P-7 A, 93% similar.',
                  related: [
                    { item_id: 'i7', revision_id: 'r7', item_number: 'P-7', revision_code: 'A' },
                    { item_id: 'i8', revision_id: null, item_number: 'S-8', revision_code: null },
                  ],
                },
              ],
            }
          : [];
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      })
    );
    renderOverview();
    expect(await screen.findByRole('heading', { name: 'Insights' })).toBeInTheDocument();
    expect(screen.getByText('Likely duplicate')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'P-7 rev A' })).toHaveAttribute(
      'href',
      '/items/i7/revisions/r7'
    );
    // A standard part without a CAD file has no revision to open.
    expect(screen.getByRole('link', { name: 'S-8' })).toHaveAttribute('href', '/items/i8');
  });

  it('shows no insights card when nothing stands out', async () => {
    mockFetch(200, []);
    renderOverview();
    expect(await screen.findByText('No activity yet.')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Insights' })).not.toBeInTheDocument();
  });
});
