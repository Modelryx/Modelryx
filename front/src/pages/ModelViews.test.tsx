import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api';
import { ModelViewsPanel } from './ModelViews';
import type { PmiView } from './pmiText';
import type { CadViews } from './useCadViews';
import { useModelViews, type SavedView } from './useModelViews';
import type { ModelryxViewer, ModelViewState } from '../viewer';

vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: vi.fn(),
}));

const state = { version: 1, explosion: 0.5 } as ModelViewState;
const view = (id: string, changes: Partial<SavedView> = {}) => ({
  id,
  revision_id: 'rev',
  snapshot_id: 'v2',
  version_number: 2,
  name: `View ${id}`,
  description: null,
  scope: 'SHARED' as const,
  owner_name: 'Ada',
  can_edit: true,
  can_delete: true,
  same_preview: true,
  updated_at: '2026-12-24T10:00:00Z',
  ...changes,
});

let stored: ReturnType<typeof view>[];
let canShare: boolean;
let redrawn: () => void;
const viewer = {
  getViewState: vi.fn(() => state),
  applyViewState: vi.fn(() => ({ missingParts: 0, measurementsLeftOut: 0 })),
  isShowing: vi.fn(() => true),
  on: (_: string, listener: () => void) => {
    redrawn = listener;
    return () => undefined;
  },
};
const adopt = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  viewer.applyViewState.mockReturnValue({ missingParts: 0, measurementsLeftOut: 0 });
  viewer.isShowing.mockReturnValue(true);
  canShare = true;
  stored = [
    view('a', { can_edit: false, can_delete: false }),
    view('b', { scope: 'PERSONAL', name: 'My cut' }),
    view('old', { snapshot_id: 'v1', version_number: 1 }),
  ];
  vi.mocked(api).mockImplementation(async (path, method = 'GET', body) => {
    if (path === '/revisions/rev/model-views' && method === 'GET')
      return { views: stored, can_share: canShare } as never;
    if (method === 'POST') {
      const { name, scope } = body as SavedView;
      if (name === 'Taken') throw new Error('A view with this name already exists');
      stored.push(view('new', { name, scope }));
      return { ...stored[stored.length - 1], state } as never;
    }
    const found = stored.find((entry) => path === `/model-views/${entry.id}`);
    if (!found) throw new Error('View not found');
    if (method === 'DELETE') stored = stored.filter((entry) => entry !== found);
    if (method === 'PATCH') Object.assign(found, body);
    return { ...found, state } as never;
  });
});

function Harness({ shown = 'v2', compact = false }: { shown?: string; compact?: boolean }) {
  const { search } = useLocation();
  const views = useModelViews({
    viewer: viewer as unknown as ModelryxViewer,
    revisionId: 'rev',
    versions: { shown, current: 'v2' },
    compact,
    adopt,
  });
  return (
    <>
      <button onClick={() => views.setListOpen(!views.listOpen)}>Views</button>
      <output data-testid="address">{search}</output>
      <ModelViewsPanel views={views} cadViews={cadViews} />
    </>
  );
}
/** This model has none, see CadViews.test.tsx. */
const cadViews = { list: [] as PmiView[] } as CadViews;
const start = (address = '/', shown?: string, compact?: boolean) => {
  render(
    <MemoryRouter initialEntries={[address]}>
      <Harness shown={shown} compact={compact} />
    </MemoryRouter>
  );
  return userEvent.setup();
};
const address = () =>
  Object.fromEntries(new URLSearchParams(screen.getByTestId('address').textContent!));
const openBar = () => screen.findByRole('group', { name: 'Open view' });
const calls = (method: string) =>
  vi.mocked(api).mock.calls.filter((call) => (call[1] ?? 'GET') === method);

describe('3D views', () => {
  it('lists shared views before private ones and opens one', async () => {
    const user = start();
    expect(api).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Views' }));
    const list = await screen.findByRole('region', { name: '3D views' });
    await within(list).findByText('View a');
    expect(
      within(list)
        .getAllByRole('heading')
        .map((entry) => entry.textContent)
    ).toEqual(['3D views', 'Shared', 'Only for you']);
    // Someone else's view can be opened and linked, but not changed.
    expect(within(list).queryByRole('button', { name: 'Edit View a' })).toBeNull();
    expect(within(list).queryByRole('button', { name: 'Delete View a' })).toBeNull();
    await user.click(within(list).getByRole('button', { name: /^View a/ }));
    expect(await openBar()).toHaveTextContent('View a');
    expect(address()).toEqual({ section: 'preview', view: 'a' });
    expect(viewer.applyViewState).toHaveBeenCalledWith(state, { measurements: true });
    expect(adopt).toHaveBeenCalledWith(state);
    await user.click(screen.getByRole('button', { name: 'Close view' }));
    expect(screen.queryByRole('group', { name: 'Open view' })).toBeNull();
    expect(address()).toEqual({ section: 'preview' });
  });

  it('lists the copies in approval requests, which can only be opened and linked', async () => {
    stored.push(view('sent', { scope: 'REVIEW', can_edit: false, can_delete: false }));
    const user = start();
    await user.click(screen.getByRole('button', { name: 'Views' }));
    const row = (await screen.findByText('View sent')).closest('li')!;
    expect(
      within(screen.getByRole('region', { name: '3D views' }))
        .getAllByRole('heading')
        .map((entry) => entry.textContent)
    ).toEqual(['3D views', 'Shared', 'Only for you', 'In approval requests']);
    expect(within(row).getAllByRole('button')).toHaveLength(2);
    await user.click(within(row).getByRole('button', { name: 'Copy link to View sent' }));
    expect(await screen.findByRole('dialog', { name: 'Link to this view' })).toBeInTheDocument();
  });

  it('closes the list after a choice when there is little room', async () => {
    const user = start('/', 'v2', true);
    await user.click(screen.getByRole('button', { name: 'Views' }));
    await user.click(await screen.findByRole('button', { name: /^View a/ }));
    expect(await openBar()).toHaveTextContent('View a');
    expect(screen.queryByRole('region', { name: '3D views' })).toBeNull();
  });

  it('opens a link, notices a change, and resets or updates', async () => {
    const user = start('/?section=preview&version=v2&view=b');
    const bar = await openBar();
    expect(within(bar).queryByRole('button', { name: 'Reset' })).toBeNull();
    viewer.isShowing.mockReturnValue(false);
    act(() => redrawn());
    expect(bar).toHaveTextContent('changed');
    await user.click(within(bar).getByRole('button', { name: 'Reset' }));
    expect(viewer.applyViewState).toHaveBeenCalledTimes(2);
    expect(bar).not.toHaveTextContent('changed');
    act(() => redrawn());
    await user.click(within(bar).getByRole('button', { name: 'Update view' }));
    expect(api).toHaveBeenLastCalledWith('/model-views/b', 'PATCH', { state, snapshot_id: 'v2' });
    await waitFor(() => expect(bar).not.toHaveTextContent('changed'));
  });

  it('does not offer to update the view of someone else', async () => {
    start('/?view=a');
    const bar = await openBar();
    act(() => {
      viewer.isShowing.mockReturnValue(false);
      redrawn();
    });
    expect(within(bar).getByRole('button', { name: 'Reset' })).toBeInTheDocument();
    expect(within(bar).queryByRole('button', { name: 'Update view' })).toBeNull();
  });

  it('tries an older view on the current version and says what is missing', async () => {
    const user = start('/?section=preview&version=v1&view=old', 'v1');
    const bar = await openBar();
    await user.click(within(bar).getByRole('button', { name: 'Try on the current version' }));
    // The current version needs no version in the address.
    expect(address()).toEqual({ section: 'preview', view: 'old' });
  });

  it('explains parts and measurements that another version does not show', async () => {
    viewer.applyViewState.mockReturnValue({ missingParts: 2, measurementsLeftOut: 1 });
    const user = start('/?section=preview&version=v2&view=old', 'v2');
    const bar = await openBar();
    expect(viewer.applyViewState).toHaveBeenCalledWith(state, { measurements: false });
    expect(bar).toHaveTextContent('2 parts are not in this version.');
    expect(bar).toHaveTextContent('1 measurement is not shown, because this is another version.');
    expect(within(bar).queryByRole('button', { name: 'Update view' })).toBeNull();
    await user.click(within(bar).getByRole('button', { name: 'Back to version 1' }));
    expect(address().version).toBe('v1');
  });

  it('leaves measurements out after the preview was generated again', async () => {
    viewer.applyViewState.mockReturnValue({ missingParts: 0, measurementsLeftOut: 2 });
    stored[0].same_preview = false;
    start('/?view=a');
    expect(await openBar()).toHaveTextContent('because the preview was generated again');
    expect(viewer.applyViewState).toHaveBeenCalledWith(state, { measurements: false });
  });

  it.each([
    ['gone', 'View not found'],
    ['a', 'belongs to another revision'],
  ])('explains a link that cannot be opened (%s)', async (id, reason) => {
    stored[0].revision_id = 'other';
    const user = start(`/?section=preview&view=${id}`);
    expect(await screen.findByRole('alert')).toHaveTextContent(reason);
    expect(viewer.applyViewState).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(address()).toEqual({ section: 'preview' });
  });

  it('saves a view, shows an error for a taken name, and opens the new one', async () => {
    const user = start();
    await user.click(screen.getByRole('button', { name: 'Views' }));
    await screen.findByText('View a');
    await user.click(screen.getByRole('button', { name: 'Save this view' }));
    const dialog = screen.getByRole('dialog', { name: 'Save view' });
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled();
    await user.type(within(dialog).getByLabelText('Name'), 'Taken');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('already exists');
    await user.clear(within(dialog).getByLabelText('Name'));
    await user.type(within(dialog).getByLabelText('Name'), ' Crack ');
    await user.click(within(dialog).getByRole('checkbox'));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await openBar()).toHaveTextContent('Crack');
    expect(calls('POST')[1][2]).toEqual({
      name: 'Crack',
      description: null,
      scope: 'SHARED',
      snapshot_id: 'v2',
      state,
    });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(address().view).toBe('new');
  });

  it('explains why a reader cannot share', async () => {
    canShare = false;
    const user = start();
    await user.click(screen.getByRole('button', { name: 'Views' }));
    await screen.findByText('My cut');
    await user.click(screen.getByRole('button', { name: 'Save this view' }));
    expect(screen.getByRole('checkbox')).toBeDisabled();
    expect(screen.getByText(/needs the designer or reviewer role/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'Copy link to My cut' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('Sharing needs the designer');
    expect(screen.queryByRole('button', { name: 'Share and copy link' })).toBeNull();
  });

  it('copies a link, and shares a private view first', async () => {
    const user = start();
    const copy = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
    await user.click(screen.getByRole('button', { name: 'Views' }));
    await user.click(await screen.findByRole('button', { name: 'Copy link to My cut' }));
    expect(copy).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Share and copy link' }));
    expect(await screen.findByText('The link was copied.')).toBeInTheDocument();
    expect(calls('PATCH')[0][2]).toMatchObject({ name: 'My cut', scope: 'SHARED' });
    const link = new URL(copy.mock.calls[0][0]);
    expect(Object.fromEntries(link.searchParams)).toEqual({
      section: 'preview',
      version: 'v2',
      view: 'b',
    });
    await user.click(screen.getByRole('button', { name: 'Close' }));
    // Without HTTPS there is no clipboard; the link is there to copy by hand.
    copy.mockRejectedValue(new Error('not allowed'));
    await user.click(screen.getByRole('button', { name: 'Copy link to View a' }));
    expect(await screen.findByText('Copy this link:')).toBeInTheDocument();
    expect(screen.getByLabelText('Link')).toHaveDisplayValue(/view=a/);
  });

  it('renames and deletes a view', async () => {
    const user = start('/?section=preview&version=v2&view=b');
    await openBar();
    await user.click(screen.getByRole('button', { name: 'Views' }));
    await user.click(await screen.findByRole('button', { name: 'Edit My cut' }));
    await user.clear(screen.getByLabelText('Name'));
    await user.type(screen.getByLabelText('Name'), 'Renamed');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(calls('PATCH')[0][2]).toEqual({ name: 'Renamed', description: null });
    expect(await openBar()).toHaveTextContent('Renamed');
    await user.click(await screen.findByRole('button', { name: 'Delete Renamed' }));
    await user.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByText('Renamed')).toBeNull());
    expect(address()).toEqual({ section: 'preview', version: 'v2' });
  });
});
