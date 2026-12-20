import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { it, expect, vi } from 'vitest';
import type { Item } from '../api';
import { mockFetch } from '../test/fetch';
import { Workspace } from './PersonalWork';
import { RelationshipsSection, StructureSection } from './RevisionViews';
import { Notifications } from './Notifications';
import { ReviewInbox } from './ReviewInbox';
import { Home } from './Home';

it('opens the requested task queue and keeps CAD downloads out of check-in', async () => {
  const user = userEvent.setup();
  const bundle = {
    operation: 'DOWNLOAD_CAD_FILES',
    can_resume: true,
    progress_percent: 100,
    is_finished: true,
  };
  mockFetch(200, {
    checked_out: [],
    uploads: [
      { ...bundle, id: 'a', primary_filename: 'Bracket.zip', status: 'FAILED' },
      {
        ...bundle,
        id: 'b',
        primary_filename: 'Frame.zip',
        status: 'COMPLETED',
        download_url: '/files/b',
      },
      { ...bundle, id: 'c', primary_filename: 'Cover.zip', status: 'FAILED', is_archived: true },
    ],
  });
  render(
    <MemoryRouter initialEntries={['/workspace?view=failed']}>
      <Workspace />
    </MemoryRouter>
  );
  expect(await screen.findByText('Bracket.zip')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled();
  expect(screen.queryByText('Cover.zip')).toBeNull();
  expect(screen.queryByText('Frame.zip')).toBeNull();
  await user.click(screen.getByRole('button', { name: /^Tasks/ }));
  expect(screen.getByRole('button', { name: 'Download' })).toBeEnabled();
  expect(screen.queryByText('Continue')).toBeNull();
});

it('groups first-level quantities by revision and preserves historical BOM scope', async () => {
  const user = userEvent.setup();
  const item = { id: 'i1', item_type: 'ASSEMBLY' } as Item;
  const child = { id: 'i2', name: 'Motor', item_number: 'M-01', item_type: 'ASSEMBLY' };
  const occurrences = ['A', 'A', 'A', 'B'].map((code, i) => ({
    id: String(i),
    occurrence_key: 'motor-' + i,
    quantity: i + 1,
    is_suppressed: i === 2,
    child_item: child,
    child_revision: { id: code, revision_code: code },
    children: [],
  }));
  const requests = mockFetch(200, { occurrences });
  render(
    <MemoryRouter>
      <StructureSection item={item} revisionId="r1" snapshotId="v1" />
    </MemoryRouter>
  );
  const totals = await screen.findByRole('button', { name: /Direct components/ });
  expect(screen.queryByRole('button', { name: /Expand motor/ })).toBeNull();
  expect(screen.getByRole('link', { name: 'Open model' })).toHaveAttribute(
    'href',
    '/items/i1/revisions/r1?section=preview&version=v1'
  );
  await user.click(totals);
  const rows = screen.getAllByRole('row').slice(1);
  expect(
    rows.map((row) =>
      within(row)
        .getAllByRole('cell')
        .map((cell) => cell.textContent)
        .slice(2, 6)
    )
  ).toEqual([
    ['A', '3', '3', '3'],
    ['B', '1', '4', '0'],
  ]);
  expect(requests).toHaveBeenCalledTimes(1);
  expect(requests.mock.calls[0][0]).toContain('/bom?depth=1&snapshot_id=v1');
});

it('shows the released quantity when expanding a working child assembly', async () => {
  const user = userEvent.setup();
  const item = { id: 'root', item_type: 'ASSEMBLY' } as Item;
  const child = {
    id: '1',
    occurrence_key: 'motor',
    quantity: 1,
    child_item: { id: 'i2', name: 'Motor', item_number: 'M-01', item_type: 'ASSEMBLY' },
    child_revision: { id: 'r2', revision_code: 'B', lifecycle_state: 'WORKING' },
    children: [],
  };
  vi.stubGlobal('fetch', async (url: string) => {
    const { pathname, searchParams } = new URL(url, 'http://localhost');
    if (pathname.endsWith('/r1/bom'))
      return Response.json({ release_root_id: 'r1', occurrences: [child] });
    const part = {
      id: '2',
      occurrence_key: 'shaft',
      quantity: searchParams.get('release_root_id') === 'r1' ? 1 : 3,
      child_item: { id: 'i3', name: 'Shaft', item_number: 'S-01', item_type: 'PART' },
      child_revision: { id: 'r3', revision_code: 'A' },
      children: [],
    };
    return Response.json({ occurrences: [part] });
  });
  render(
    <MemoryRouter>
      <StructureSection item={item} revisionId="r1" />
    </MemoryRouter>
  );
  await user.click(await screen.findByRole('button', { name: 'Expand motor' }));
  const row = await screen.findByRole('row', { name: /S-01/ });
  expect(within(row).getByRole('cell', { name: '1' })).toBeVisible();
});

it('keeps the release baseline when expanding a shared assembly under different parents', async () => {
  const user = userEvent.setup();
  const item = { id: 'root', item_type: 'ASSEMBLY' } as Item;
  const node = (id: string, type = 'ASSEMBLY') => ({
    id,
    occurrence_key: id,
    quantity: 1,
    child_item: { id, name: id, item_number: id, item_type: type },
    child_revision: { id, revision_code: 'A' },
    children: [],
  });
  const requests = vi.fn(async (url: string) => {
    const { pathname, searchParams } = new URL(url, 'http://localhost');
    const id = pathname.split('/').at(-2);
    if (id === 'root') return Response.json({ occurrences: [node('left'), node('right')] });
    if (id === 'shared') {
      const release = searchParams.get('release_root_id');
      return Response.json({ occurrences: [node(`part-${release}`, 'PART')] });
    }
    return Response.json({ release_root_id: id, occurrences: [node('shared')] });
  });
  vi.stubGlobal('fetch', requests);
  render(
    <MemoryRouter>
      <StructureSection item={item} revisionId="root" />
    </MemoryRouter>
  );
  for (const parent of ['left', 'right']) {
    await user.click(await screen.findByRole('button', { name: `Expand ${parent}` }));
    await user.click(await screen.findByRole('button', { name: `Expand ${parent} / shared` }));
    expect(await screen.findByRole('link', { name: `part-${parent}` })).toBeVisible();
  }
  expect(requests).toHaveBeenCalledTimes(5);
});

it('combines read status with notification search', async () => {
  const user = userEvent.setup();
  const details = { item_id: 'i', revision_id: 'r' };
  const row = { kind: 'APPROVAL_REQUESTED', created_at: '2026-01-01', details };
  const data = [
    { ...row, id: 'a', title: 'Review bracket', read_at: null },
    { ...row, id: 'b', title: 'Review motor', read_at: '2026-02-01' },
  ];
  vi.stubGlobal('fetch', async (url: string) => {
    const params = new URL(url, 'http://localhost').searchParams;
    const matches = data.filter((row) => row.title.toLowerCase().includes(params.get('q') ?? ''));
    const unread = matches.filter((row) => !row.read_at);
    return Response.json({
      rows: params.get('state') === 'unread' ? unread : matches,
      total: matches.length,
      unread: unread.length,
      offset: 0,
    });
  });
  render(
    <MemoryRouter>
      <Notifications />
    </MemoryRouter>
  );
  await screen.findByText('Review bracket');
  await user.click(screen.getByRole('button', { name: /^Unread/ }));
  await screen.findByText('Review bracket');
  expect(screen.queryByText('Review motor')).toBeNull();
  expect(screen.getByRole('link', { name: 'Open revision' })).toHaveAttribute(
    'href',
    '/items/i/revisions/r'
  );
  await user.type(screen.getByRole('searchbox'), 'motor');
  expect(await screen.findByText('No matching notifications')).toBeVisible();
});

it('reaches older notifications and resets the page on a filter change', async () => {
  const user = userEvent.setup();
  vi.stubGlobal('fetch', async (url: string) => {
    const params = new URL(url, 'http://localhost').searchParams;
    const offset = Number(params.get('offset'));
    return Response.json({
      rows: [
        {
          id: String(offset),
          title: params.get('state') + ' page ' + offset,
          created_at: '2026-01-01',
          details: {},
        },
      ],
      total: 101,
      unread: 1,
      offset,
    });
  });
  render(
    <MemoryRouter>
      <Notifications />
    </MemoryRouter>
  );
  await screen.findByText('all page 0');
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await screen.findByText('all page 50');
  await user.click(screen.getByRole('button', { name: 'Next' }));
  await screen.findByText('all page 100');
  expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  await user.click(screen.getByRole('button', { name: /^Unread/ }));
  expect(await screen.findByText('unread page 0')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Next' })).toBeNull();
});

it('opens the exact model submitted for review and blocks stale decisions', async () => {
  const request = {
    item_id: 'i',
    item_number: 'M-01',
    item_name: 'Motor',
    revision_code: 'B',
    snapshot_sequence: 2,
    revision_state: 'READY',
    approval: {
      id: 'a',
      revision_id: 'r',
      snapshot_id: 's2',
      status: 'STALE',
      can_decide: true,
      due_at: '2025-01-01',
      approval_count: 0,
      required_approvals: 1,
    },
  };
  mockFetch(200, [request]);
  render(
    <MemoryRouter>
      <ReviewInbox canReview embedded />
    </MemoryRouter>
  );
  expect(await screen.findByRole('link', { name: 'Open model' })).toHaveAttribute(
    'href',
    '/items/i/revisions/r?section=preview&version=s2'
  );
  expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Reject' })).toBeDisabled();
  expect(screen.getByText('Original due date')).toBeVisible();
  expect(screen.queryByText('Overdue')).toBeNull();
});

it('counts only actionable requests in the home review queue', async () => {
  const requests = ['STALE', 'EXPIRED', 'PENDING', 'PENDING'].map((status, index) => ({
    item_id: 'item',
    item_name: 'Review item ' + index,
    item_number: 'M-' + index,
    revision_code: 'A',
    snapshot_sequence: 1,
    approval: {
      id: String(index),
      revision_id: 'rev',
      snapshot_id: 'v1',
      status,
      can_decide: index !== 2,
      due_at: '2025-01-01',
    },
  }));
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/me/home')) return Response.json({ recent: [], favorites: [], activity: [] });
    if (url.endsWith('/me/workspace')) return Response.json({ checked_out: [], uploads: [] });
    if (url.endsWith('/approval-requests/inbox')) return Response.json(requests);
    return Response.json([]);
  });
  render(
    <MemoryRouter>
      <Home
        session={{ subject: 'u', display_name: 'Reviewer', role: 'reviewer', roles: ['reviewer'] }}
      />
    </MemoryRouter>
  );
  expect(await screen.findByText(/Review item 3/)).toBeVisible();
  const queue = screen.getByText('Pending reviews').closest('a');
  expect(queue).toHaveTextContent(/^1\s*Pending reviews$/);
  expect(screen.queryByText(/Review item [012]/)).toBeNull();
});

it('loads parent assemblies by scope and separates incoming from outgoing references', async () => {
  const user = userEvent.setup();
  const fetchMock = mockFetch(200, [
    {
      id: '1',
      direction: 'reference',
      item_id: 'i1',
      item_number: 'P-10',
      item_name: 'Bracket',
      target_revision_id: 't',
    },
    {
      id: '2',
      direction: 'referenced_by',
      item_id: 'i2',
      item_number: 'A-23',
      item_name: 'Motor',
      source_revision_id: 's',
    },
  ]);
  const parents = () =>
    Promise.resolve(
      new Response(JSON.stringify({ items: [], warnings: [] }), {
        headers: { 'Content-Type': 'application/json' },
      })
    );
  fetchMock.mockImplementationOnce(parents).mockImplementationOnce(parents);
  render(
    <MemoryRouter>
      <RelationshipsSection itemId="i" revisionId="r" />
    </MemoryRouter>
  );
  await screen.findByText('No parent assemblies reference this revision.');
  await user.selectOptions(screen.getByLabelText('Assembly revisions'), 'released');
  await screen.findByText('No parent assemblies reference this revision.');
  expect(fetchMock.mock.calls[1][0]).toContain('/where-used?scope=released');
  await user.click(screen.getByRole('button', { name: 'References' }));
  expect(await screen.findByRole('link', { name: 'P-10' })).toHaveAttribute(
    'href',
    '/items/i1/revisions/t'
  );
  expect(screen.queryByText('A-23')).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Referenced by' }));
  expect(screen.getByRole('link', { name: 'A-23' })).toHaveAttribute(
    'href',
    '/items/i2/revisions/s'
  );
  expect(screen.queryByText('P-10')).toBeNull();
});
