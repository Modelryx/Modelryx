import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { OrganizationPanel, groupPath, groupTree, groupsLoadError } from './OrganizationPanel';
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

function setup() {
  const changes = vi.fn();
  vi.stubGlobal('fetch', async (url: string, options: RequestInit = {}) => {
    if (!options.method || options.method === 'GET') {
      if (url.endsWith('/admin/users'))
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
  render(<OrganizationPanel currentUsername="sam01" />);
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
  const roleSelect = screen.getByRole('combobox', { name: 'Role in group' });
  expect(
    within(roleSelect)
      .getAllByRole('option')
      .map((option) => option.textContent)
  ).toEqual(['Designer', 'Reviewer']);
  await user.selectOptions(screen.getByRole('combobox', { name: 'User to add' }), 'lee');
  await user.selectOptions(roleSelect, 'reviewer');
  await user.click(screen.getByRole('button', { name: 'Add member' }));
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
  const parent = editor.getByRole('combobox', { name: 'Parent group' });
  expect(within(parent).queryByRole('option', { name: /Mechanical/ })).toBeNull();
  await user.click(screen.getByRole('button', { name: /Mechanical/ }));
  editor = within(screen.getByRole('form', { name: 'Edit group' }));
  expect(editor.getByRole('checkbox', { name: 'Designer' })).toBeDisabled();
  await user.click(editor.getByRole('button', { name: 'Save group' }));
  expect(changes).toHaveBeenCalledWith(
    '/admin/groups/mechanical',
    'PATCH',
    expect.objectContaining({ roles: ['designer'], parent_id: 'engineering' })
  );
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
