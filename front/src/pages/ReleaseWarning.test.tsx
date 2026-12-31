import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Revision } from '../api';
import type { ReleaseWarningData } from './ReleaseWarning';
import { RevisionLifecyclePanel } from './RevisionLifecycle';

const pin = {
  item_id: 'i2',
  item_number: 'PIN-1',
  item_name: 'Pin',
  revision_id: 'r2',
  revision_code: 'A',
};

function openRelease(warning: ReleaseWarningData | null) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes('action-availability')
        ? { release_warning: warning }
        : url.includes('content-snapshots')
          ? [{ id: 's1', sequence: 1 }]
          : url.includes('where-used')
            ? { items: [], warnings: [] }
            : [];
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    })
  );
  render(
    <MemoryRouter>
      <RevisionLifecyclePanel
        itemId="i1"
        revision={
          {
            id: 'r1',
            revision_code: 'B',
            state: 'READY',
            lifecycle_state: 'WORKING',
          } as Revision
        }
        action="release"
        canEdit
        isAdmin={false}
        canRelease
        isCreator
        onChanged={vi.fn()}
      />
    </MemoryRouter>
  );
}

describe('Release warning', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('lists the components in work and still allows the release', async () => {
    openRelease({ components: [pin], hidden_count: 1 });
    const warning = await screen.findByRole('status', { name: 'Components in work' });
    expect(warning).toHaveTextContent('2 components are still in work');
    expect(warning).toHaveTextContent('1 more is in projects you cannot open');
    expect(within(warning).getByRole('link', { name: 'PIN-1 · Revision A' })).toHaveAttribute(
      'href',
      '/items/i2/revisions/r2'
    );
    expect(await screen.findByRole('button', { name: 'Release revision' })).toBeEnabled();
  });

  it('shows nothing when all components are released', async () => {
    openRelease(null);
    expect(await screen.findByText(/controlled lifecycle transition/)).toBeInTheDocument();
    await vi.waitFor(() =>
      expect(screen.getByRole('button', { name: 'Release revision' })).toBeEnabled()
    );
    expect(screen.queryByRole('status', { name: 'Components in work' })).not.toBeInTheDocument();
  });

  it('names restricted or obsolete standard parts with a replacement', async () => {
    openRelease({
      components: [],
      hidden_count: 0,
      standard_parts: [
        {
          ...pin,
          standard_status: 'OBSOLETE',
          alternative: {
            item_id: 'i3',
            item_number: 'PIN-2',
            item_name: 'Pin, preferred',
            revision_id: 'r3',
            standard_status: 'PREFERRED',
            described: 'PIN-2 is a preferred standard part with the same Diameter (6 mm).',
          },
        },
      ],
      standard_parts_hidden_count: 1,
    });
    const warning = await screen.findByRole('status', {
      name: 'Restricted or obsolete standard parts',
    });
    expect(warning).toHaveTextContent('2 components are restricted or obsolete standard parts');
    expect(warning).toHaveTextContent(
      'Pin: Obsolete. Use PIN-2 Pin, preferred (Preferred) instead'
    );
    expect(warning).toHaveTextContent('1 more is in projects you cannot open');
    expect(within(warning).getByRole('link', { name: 'PIN-2' })).toHaveAttribute(
      'href',
      '/items/i3/revisions/r3'
    );
    expect(screen.queryByRole('status', { name: 'Components in work' })).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Release revision' })).toBeEnabled();
  });
});
