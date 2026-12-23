import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api, type Revision } from '../api';
import { ApprovalViewLinks } from './ApprovalViews';
import { RevisionLifecyclePanel } from './RevisionLifecycle';
import type { SavedView } from './useModelViews';

vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: vi.fn(),
}));
vi.mock('./RevisionImpactPanel', () => ({ RevisionImpactPanel: () => null }));

const view = (id: string, changes: Partial<SavedView> = {}) => ({
  id,
  name: `View ${id}`,
  description: null,
  snapshot_id: 's2',
  scope: 'SHARED',
  owner_name: 'Ada',
  ...changes,
});
let views: ReturnType<typeof view>[];
let refusal: string;

beforeEach(() => {
  vi.clearAllMocks();
  refusal = '';
  views = [
    view('a'),
    view('mine', { scope: 'PERSONAL', name: 'My cut' }),
    view('old', { snapshot_id: 's1' }),
    view('copy', { scope: 'REVIEW', name: 'Sent before' }),
  ];
  vi.mocked(api).mockImplementation(async (path, method = 'GET') => {
    if (method === 'POST' && refusal) throw new Error(refusal);
    if (path.endsWith('/model-views')) return { views } as never;
    if (path.endsWith('/content-snapshots'))
      return [
        { id: 's1', sequence: 1 },
        { id: 's2', sequence: 2 },
      ] as never;
    return [] as never;
  });
});

const start = async (action: 'approval' | 'emergency' | 'release' = 'approval') => {
  render(
    <MemoryRouter>
      <RevisionLifecyclePanel
        itemId="i"
        revision={
          { id: 'r', revision_code: 'A', state: 'READY', lifecycle_state: 'WORKING' } as Revision
        }
        canEdit
        isAdmin
        canRelease
        isCreator
        action={action}
        onChanged={() => undefined}
        onClose={() => undefined}
      />
    </MemoryRouter>
  );
  await screen.findByText('Version 2');
  return userEvent.setup();
};
const sent = () =>
  vi
    .mocked(api)
    .mock.calls.filter(([, method]) => method === 'POST')
    .map(([, , body]) => body as Record<string, unknown>);

describe('3D views in an approval request', () => {
  it('offers the views of the submitted version and sends the chosen ones', async () => {
    const user = await start();
    const group = await screen.findByRole('group', { name: /3D views for the reviewers/ });
    await within(group).findByText('View a');
    expect(within(group).getAllByRole('checkbox')).toHaveLength(2);
    expect(group).toHaveTextContent('1 view was made on an older version.');
    await user.click(within(group).getByRole('checkbox', { name: /View a/ }));
    expect(group).not.toHaveTextContent('Your personal view');
    await user.click(within(group).getByRole('checkbox', { name: /My cut/ }));
    expect(group).toHaveTextContent('Your personal view will be visible');
    await user.click(within(group).getByRole('checkbox', { name: /View a/ }));
    await user.click(screen.getByRole('button', { name: 'Request approval' }));
    await screen.findByText('Review request submitted.');
    expect(sent()).toEqual([
      { comment: null, reviewer_group_id: null, expected_snapshot_id: 's2', view_ids: ['mine'] },
    ]);
  });

  it('stops at ten views', async () => {
    views = Array.from({ length: 11 }, (_, index) => view(String(index)));
    const user = await start();
    await screen.findByText('View 10');
    for (let i = 0; i < 10; i += 1) await user.click(screen.getAllByRole('checkbox')[i]);
    expect(screen.getByText('A request can have 10 views.')).toBeInTheDocument();
    expect(screen.getAllByRole('checkbox')[10]).toBeDisabled();
    expect(screen.getAllByRole('checkbox')[9]).toBeEnabled();
  });

  it('says how to get a view when there is none', async () => {
    views = [];
    const user = await start();
    expect(await screen.findByRole('link', { name: 'Open the 3D preview' })).toHaveAttribute(
      'href',
      '/items/i/revisions/r?section=preview'
    );
    await user.click(screen.getByRole('button', { name: 'Request approval' }));
    expect(sent()[0].view_ids).toEqual([]);
  });

  it('keeps the form and forgets a chosen view that is gone', async () => {
    refusal = 'A chosen 3D view is no longer available for this version.';
    const user = await start('emergency');
    await user.click(await screen.findByRole('checkbox', { name: /View a/ }));
    await user.click(screen.getByRole('checkbox', { name: /My cut/ }));
    views = views.filter(({ id }) => id !== 'a');
    await user.type(screen.getByLabelText('Incident or change reference'), 'INC-1');
    await user.type(screen.getByLabelText('Reason for emergency review'), 'Line down');
    await user.click(screen.getByRole('button', { name: 'Request emergency review' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('no longer available');
    expect(sent()[0]).toMatchObject({ emergency: true, view_ids: ['a', 'mine'] });
    expect(await screen.findByRole('checkbox', { name: /My cut/ })).toBeChecked();
    expect(screen.queryByText('View a')).toBeNull();
    refusal = '';
    await user.click(screen.getByRole('button', { name: 'Request emergency review' }));
    await screen.findByText('Review request submitted.');
    expect(sent()[1]).toMatchObject({ comment: 'Line down', view_ids: ['mine'] });
  });

  it('is not part of a release', async () => {
    await start('release');
    expect(screen.queryByRole('group', { name: /3D views/ })).toBeNull();
  });

  it('links reviewers to the version that was submitted', () => {
    const { container } = render(
      <MemoryRouter>
        <ApprovalViewLinks
          revisionPath="/items/i/revisions/r"
          snapshotId="s2"
          views={[{ id: 'copy', name: 'Weld', description: 'Too thin' }]}
        />
        <ApprovalViewLinks revisionPath="/x" snapshotId="s2" />
      </MemoryRouter>
    );
    expect(screen.getByRole('link', { name: 'Weld' })).toHaveAttribute(
      'href',
      '/items/i/revisions/r?section=preview&version=s2&view=copy'
    );
    expect(container.querySelectorAll('ul')).toHaveLength(1);
  });
});
