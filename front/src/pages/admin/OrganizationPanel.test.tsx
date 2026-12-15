import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { OrganizationPanel, groupPath, groupTree, groupsLoadError } from './OrganizationPanel';
import { projectAccess } from './groupModel';
import type { Membership, UserGroup } from './types';

afterEach(() => {
  vi.unstubAllGlobals();
});

function member(userId: string, groupId: string, role: Membership['role']): Membership {
  return {
    group_id: groupId,
    group_name: groupId,
    user_id: userId,
    username: `${userId}01`,
    display_name: userId.toUpperCase(),
    user_is_active: true,
    role,
    is_group_admin: false,
    is_default: false,
    added_at: '2026-12-01T00:00:00Z',
  };
}

function group(id: string, values: Partial<UserGroup> = {}): UserGroup {
  return {
    id,
    name: id[0].toUpperCase() + id.slice(1),
    description: null,
    parent_id: null,
    is_active: true,
    is_system: false,
    roles: [],
    members: [],
    can_manage_members: true,
    linked_projects: [],
    approval_count: 0,
    created_by: 'sam',
    created_at: '2026-12-01T00:00:00Z',
    ...values,
  };
}

const groups = [
  group('system', { name: 'System Administration', is_system: true, roles: ['administrator'] }),
  group('engineering', { roles: ['designer', 'reviewer'] }),
  group('mechanical', {
    parent_id: 'engineering',
    roles: ['designer'],
    members: [member('ann', 'mechanical', 'designer')],
  }),
];

function setup(delegated = false) {
  const changes = vi.fn();
  vi.stubGlobal('fetch', async (url: string, options: RequestInit = {}) => {
    if (!options.method || options.method === 'GET') {
      if (url.endsWith('/admin/groups/member-options'))
        return Response.json(
          ['ann', 'lee'].map((id) => ({
            id,
            username: `${id}01`,
            display_name: id.toUpperCase(),
            is_active: true,
            roles: ['reader'],
            memberships: [],
          }))
        );
      return Response.json(groups);
    }
    const body = options.body ? JSON.parse(String(options.body)) : null;
    changes(url.replace(/^.*\/api\/v1/, ''), options.method, body);
    if (options.method === 'DELETE') return new Response(null, { status: 204 });
    return Response.json(
      body?.name ? group('new', body) : member('lee', 'engineering', 'designer')
    );
  });
  render(<OrganizationPanel currentUsername="sam01" delegated={delegated} />);
  return { user: userEvent.setup(), changes };
}

it('orders groups as a tree and names them by path', () => {
  const rows = groupTree(groups);
  expect(rows.map(({ group, depth }) => [group.id, depth])).toEqual([
    ['engineering', 0],
    ['mechanical', 1],
    ['system', 0],
  ]);
  expect(groupPath(groups, groups[2])).toBe('Engineering / Mechanical');
});

it('adds a member with one of the roles the group offers', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: /Engineering/ }));
  await user.click(screen.getByRole('button', { name: 'Add member' }));
  const roleSelect = screen.getByRole('combobox', { name: 'Role in group' });
  expect(
    within(roleSelect)
      .getAllByRole('option')
      .map((option) => option.textContent)
  ).toEqual(['Designer', 'Reviewer']);

  await user.selectOptions(roleSelect, 'reviewer');
  await user.click(screen.getByRole('checkbox', { name: /LEE/ }));
  await user.click(screen.getByRole('button', { name: 'Add selected (1)' }));
  expect(changes).toHaveBeenCalledWith('/admin/groups/engineering/members', 'POST', {
    user_id: 'lee',
    role: 'reviewer',
    is_group_admin: false,
  });
});

it('keeps roles that members hold and never offers a subgroup as parent', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: /Engineering/ }));
  let editor = within(screen.getByRole('form', { name: 'Edit group' }));
  expect(editor.getByRole('checkbox', { name: 'Designer' })).toBeEnabled();
  await user.click(screen.getByRole('button', { name: 'Move' }));
  const dialog = within(screen.getByRole('dialog'));
  const parent = dialog.getByRole('combobox', { name: /Parent group/ });
  expect(within(parent).queryByRole('option', { name: /Mechanical/ })).toBeNull();
  await user.click(dialog.getByRole('button', { name: 'Cancel' }));
  await user.click(screen.getByRole('button', { name: /Mechanical/ }));
  editor = within(screen.getByRole('form', { name: 'Edit group' }));
  expect(editor.getByRole('checkbox', { name: 'Designer' })).toBeDisabled();
  await user.click(editor.getByRole('button', { name: 'Save group' }));
  expect(changes).toHaveBeenCalledWith('/admin/groups/mechanical', 'PATCH', {
    roles: ['designer'],
    description: null,
    is_active: true,
  });
});

it('protects the system group from deletion', async () => {
  const { user } = setup();
  await user.click(await screen.findByRole('button', { name: /System Administration/ }));
  const editor = within(screen.getByRole('form', { name: 'Edit group' }));
  expect(editor.getByRole('button', { name: 'Delete group' })).toBeDisabled();
  expect(editor.getByRole('textbox', { name: 'Name' })).toHaveAttribute('readonly');
});

it('explains a missing groups route instead of showing "Not Found"', () => {
  expect(groupsLoadError(new Error('Not Found'))).toMatch(/Restart the backend/);
  expect(groupsLoadError(new Error('Administrator access required'))).toBe(
    'Administrator access required'
  );
});

it('keeps delegated management scoped to members and supports a filtered bulk selection', async () => {
  const { user, changes } = setup(true);
  await user.click(await screen.findByRole('button', { name: /Engineering/ }));
  expect(screen.queryByText('Create group')).toBeNull();
  expect(screen.queryByRole('form', { name: 'Edit group' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Rename' })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Add member' }));
  await user.click(screen.getByRole('checkbox', { name: /ANN/ }));
  await user.type(screen.getByRole('searchbox', { name: 'Find users' }), 'lee');
  await user.click(screen.getByRole('checkbox', { name: /LEE/ }));
  await user.click(screen.getByRole('button', { name: 'Add selected (2)' }));
  expect(changes).toHaveBeenCalledWith('/admin/groups/engineering/members/batch', 'POST', {
    role: 'designer',
    user_ids: ['ann', 'lee'],
    is_group_admin: false,
  });
});

it('shows descendants without granting direct actions, collapses branches and renames separately', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: /Engineering/ }));
  expect(screen.getByText('Manage in subgroup')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Collapse branch' }));
  expect(screen.queryByRole('button', { name: /Mechanical/ })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Expand branch' }));
  await user.click(screen.getByRole('button', { name: /Mechanical/ }));
  expect(screen.getByRole('button', { name: 'Delete group' })).toBeDisabled();
  expect(screen.getByRole('textbox', { name: 'Name' })).toHaveAttribute('readonly');
  await user.click(screen.getByRole('button', { name: 'Rename' }));
  await user.type(screen.getByLabelText('New group name'), ' Team');
  await user.click(screen.getByRole('button', { name: 'Rename group' }));
  expect(changes).toHaveBeenCalledWith('/admin/groups/mechanical', 'PATCH', {
    name: 'Mechanical Team',
  });
});

it('attributes direct and subgroup project access once per user and skips inactive memberships', () => {
  const sources = projectAccess(groups, new Set(['engineering']), ['ann', 'lee']);
  expect([...sources.get('ann')!]).toEqual(['Direct', 'Engineering / Mechanical']);
  expect([...sources.get('lee')!]).toEqual(['Direct']);
  const inactive = groups.map((g) => ({ ...g, is_active: false }));
  expect(projectAccess(inactive, new Set(['engineering']), []).size).toBe(0);
});

it.each([404, 405])(
  'loads active members on older servers when the directory returns %i',
  async (status) => {
    const user = userEvent.setup();
    const request = vi.fn(async (url: string, options: RequestInit = {}) => {
      if (url.endsWith('/admin/groups/member-options'))
        return Response.json({ detail: 'Method Not Allowed' }, { status });
      if (url.endsWith('/admin/users'))
        return Response.json([
          { id: 'lee', username: 'lee01', display_name: 'Lee', is_active: true },
          { id: 'kim', username: 'kim01', display_name: 'Kim', is_active: true },
          { id: 'ann', username: 'ann01', display_name: 'Ann', is_active: false },
        ]);
      if (options.method === 'POST') return Response.json({});
      return Response.json(
        groups.map((g) => ({ ...g, linked_projects: undefined, approval_count: undefined }))
      );
    });
    vi.stubGlobal('fetch', request);
    render(<OrganizationPanel currentUsername="sam01" />);
    await user.click(await screen.findByRole('button', { name: /Engineering/ }));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Activity' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Add member' }));
    expect(screen.queryByRole('checkbox', { name: /Ann/ })).toBeNull();
    await user.click(screen.getByRole('checkbox', { name: /Lee/ }));
    expect(screen.getByRole('checkbox', { name: /Kim/ })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Add selected (1)' }));
    expect(request).toHaveBeenCalledWith(
      expect.stringContaining('/admin/groups/engineering/members'),
      expect.objectContaining({ method: 'POST' })
    );
  }
);

it.each([
  [true, 405],
  [false, 403],
  [false, 500],
] as const)(
  'keeps groups visible without requesting full accounts for delegated=%s, status=%i',
  async (delegated, status) => {
    const user = userEvent.setup();
    const request = vi.fn(async (url: string) =>
      url.endsWith('/admin/groups')
        ? Response.json(groups)
        : Response.json({ detail: 'Directory failed' }, { status })
    );
    vi.stubGlobal('fetch', request);
    render(<OrganizationPanel currentUsername="sam01" delegated={delegated} />);
    await user.click(await screen.findByRole('button', { name: /Engineering/ }));
    expect(screen.getByRole('alert')).toHaveTextContent(/member directory is unavailable/);
    expect(screen.queryByRole('button', { name: 'Add member' })).toBeNull();
    expect(request.mock.calls.some(([url]) => url.endsWith('/admin/users'))).toBe(false);
  }
);
