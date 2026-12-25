import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PartChange } from '../viewer';
import { authorizedFetch } from '../workflow-api';
import { ComparisonViewer } from './ComparisonViewer';

const viewer = vi.hoisted(() => ({
  setSelectionColor: vi.fn(),
  on: vi.fn(),
  loadComparison: vi.fn(),
  getPartChanges: vi.fn(),
  setComparisonMode: vi.fn(),
  setShownStatuses: vi.fn(),
  showPartChange: vi.fn(),
  selectOccurrences: vi.fn(),
  dispose: vi.fn(),
}));
vi.mock('../viewer', () => ({
  ModelryxViewer: vi.fn(function () {
    return viewer;
  }),
}));
vi.mock('../workflow-api', async (original) => ({
  ...(await original<typeof import('../workflow-api')>()),
  authorizedFetch: vi.fn(),
}));

const part = (status: PartChange['status'], name: string, within?: number): PartChange => ({
  status,
  name,
  occurrenceIds: [name],
  within,
});
let packaged: boolean;
const requested = () => vi.mocked(authorizedFetch).mock.calls.map(([url]) => String(url));

beforeEach(() => {
  vi.clearAllMocks();
  packaged = true;
  viewer.loadComparison.mockResolvedValue(undefined);
  viewer.getPartChanges.mockReturnValue([
    part('unchanged', 'Base'),
    part('changed', 'Lever'),
    part('added', 'Washer'),
    part('similar', 'Boom', 0.0005),
  ]);
  vi.mocked(authorizedFetch).mockImplementation(async (url) => {
    const { pathname } = new URL(String(url), 'http://localhost');
    if (pathname.endsWith('/preview')) return new Response('pfg', { status: packaged ? 200 : 404 });
    if (pathname.endsWith('/preview/model')) return new Response('glb');
    if (pathname.endsWith('/preview/metadata')) return new Response('{"items":[]}');
    return Response.json({ cad_system: 'STEP' });
  });
});

const open = async (snapshots = {}) => {
  render(<ComparisonViewer fromId="one" toId="two" bomChanges={[]} {...snapshots} />);
  await vi.waitFor(() =>
    expect(screen.getByRole('button', { name: 'Overlay' })).not.toBeDisabled()
  );
};

describe('ComparisonViewer', () => {
  it('lists the differences by kind and finds a part in the model', async () => {
    await open();
    const rows = screen.getAllByRole('listitem').map((row) => row.textContent);
    expect(rows).toEqual(['WasherAdded', 'LeverChanged', 'BoomNearly the same (within 0.5 mm)']);
    await userEvent.click(screen.getByRole('button', { name: /Lever/ }));
    expect(viewer.showPartChange).toHaveBeenCalledWith(1);
    const [, selected] = viewer.on.mock.calls.find(([event]) => event === 'selectionChanged')!;
    act(() => selected({ occurrenceIds: ['Lever'] }));
    expect(screen.getByRole('button', { name: /Lever/, pressed: true })).toBeTruthy();
  });

  it('hides kinds of differences', async () => {
    await open();
    const group = screen.getByRole('group', { name: 'Show' });
    expect(within(group).getAllByRole('checkbox')).toHaveLength(4);
    await userEvent.click(within(group).getByRole('checkbox', { name: 'Unchanged (1)' }));
    expect(viewer.setShownStatuses.mock.lastCall![0]).not.toContain('unchanged');
    await userEvent.click(within(group).getByRole('checkbox', { name: 'Unchanged (1)' }));
    expect(viewer.setShownStatuses.mock.lastCall![0]).toContain('unchanged');
  });

  it('shows the kinds only with the changes', async () => {
    await open();
    await userEvent.click(screen.getByRole('button', { name: 'Overlay' }));
    expect(viewer.setComparisonMode).toHaveBeenCalledWith('overlay');
    expect(screen.queryByRole('group', { name: 'Show' })).toBeNull();
    expect(screen.getByText(/Before revision/)).toBeTruthy();
  });

  it('says when there is nothing to see', async () => {
    viewer.getPartChanges.mockReturnValue([part('unchanged', 'Base')]);
    await open();
    expect(screen.getByText('The two 3D models are the same.')).toBeTruthy();
    expect(screen.queryByRole('listitem')).toBeNull();
  });

  it('gets the part names of content versions from their structure files', async () => {
    await open({ fromSnapshotId: 's1', toSnapshotId: 's2' });
    expect(requested()).toEqual(
      expect.arrayContaining([
        expect.stringContaining('/revisions/one/preview/model?snapshot_id=s1'),
        expect.stringContaining('/revisions/two/preview/metadata?snapshot_id=s2'),
      ])
    );
    expect(requested().some((url) => url.endsWith('/preview'))).toBe(false);
    expect(viewer.loadComparison.mock.lastCall![2].structures).toEqual([
      '{"items":[]}',
      '{"items":[]}',
    ]);
  });

  it('uses the plain model when there is no packaged preview, and explains a failure', async () => {
    packaged = false;
    viewer.loadComparison.mockRejectedValue(new Error('Broken model'));
    render(<ComparisonViewer fromId="one" toId="two" bomChanges={[]} />);
    expect(await screen.findByText('Broken model')).toBeTruthy();
    expect(requested().filter((url) => url.endsWith('/preview/model'))).toHaveLength(2);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Overlay' }).disabled).toBe(true);
  });
});
