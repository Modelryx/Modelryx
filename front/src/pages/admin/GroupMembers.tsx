import { useState, type FormEvent } from 'react';
import { api } from '../../api';
import { Button } from '../../components/Button';
import { ListSearch, matchesQuery } from '../../components/ListTools';
import { descendantIds, groupPath, roleLabel } from './groupModel';
import type { User, UserGroup } from './types';

export type DirectoryUser = Pick<User, 'id' | 'username' | 'display_name'>;

type Props = {
  group: UserGroup;
  groups: UserGroup[];
  users: DirectoryUser[] | null;
  singleOnly: boolean;
  busy: boolean;
  delegated: boolean;
  currentUsername: string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
};

export function GroupMembers({
  group,
  groups,
  users,
  singleOnly,
  busy,
  delegated,
  currentUsername,
  run,
}: Props) {
  const [adding, setAdding] = useState(false);
  const [query, setQuery] = useState('');
  const [search, setSearch] = useState('');
  const [role, setRole] = useState('');
  const [picked, setPicked] = useState(new Set<string>());
  const [sort, setSort] = useState<'name' | 'role' | 'source'>('name');
  const [desc, setDesc] = useState(false);
  const roles = group.roles.filter((value) => !delegated || value !== 'administrator');
  const selectedRole = roles.find((value) => value === role) ?? roles[0];
  const base = '/admin/groups/' + group.id + '/members';
  const ids = descendantIds(groups, group.id);
  const held = new Set(group.members.filter((m) => m.role === selectedRole).map((m) => m.user_id));
  const limit = singleOnly ? 1 : 100;
  const available = (users ?? []).filter(
    (user) => !held.has(user.id) && matchesQuery(query, user.display_name, user.username)
  );
  const rows = groups
    .filter((g) => ids.has(g.id))
    .flatMap((g) => {
      const source = g.id === group.id ? 'Direct' : groupPath(groups, g);
      return g.members.map((member) => ({
        member,
        name: member.display_name,
        role: roleLabel(member.role),
        source,
        active: g.is_active,
      }));
    })
    .filter((row) => matchesQuery(search, row.name, row.role, row.member.username, row.source))
    .sort((a, b) => a[sort].localeCompare(b[sort]) * (desc ? -1 : 1));

  function reset() {
    setQuery('');
    setPicked(new Set());
    setAdding(false);
    setRole('');
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!users || !picked.size || picked.size > limit || busy || !selectedRole) return;
    const data = new FormData(event.currentTarget);
    const payload = { role: selectedRole, is_group_admin: data.has('isGroupAdmin') };
    const ids = [...picked];
    void run(
      async () => {
        if (ids.length === 1) await api(base, 'POST', { ...payload, user_id: ids[0] });
        else await api(base + '/batch', 'POST', { ...payload, user_ids: ids });
        reset();
      },
      ids.length === 1 ? 'Member added' : ids.length + ' members added'
    );
  }

  return (
    <section className="group-members">
      <div className="admin-panel-heading">
        <h3>Members</h3>
        {users && !adding && !!roles.length && group.is_active && (
          <Button disabled={busy} onClick={() => setAdding(true)}>
            Add member
          </Button>
        )}
      </div>
      {!group.is_active && (
        <p className="muted">This group is inactive. New members can join after activation.</p>
      )}
      {!roles.length && (
        <p className="muted">
          {delegated
            ? 'No assignable roles in this group.'
            : 'Choose a role above before adding members.'}
        </p>
      )}
      {users && adding && group.is_active && (
        <form className="member-picker" aria-label="Add members" onSubmit={add}>
          <label className="organization-field">
            Role in group
            <select
              value={selectedRole}
              onChange={(event) => {
                setRole(event.target.value);
                setPicked(new Set());
              }}
            >
              {roles.map((value) => (
                <option key={value} value={value}>
                  {roleLabel(value)}
                </option>
              ))}
            </select>
          </label>
          <ListSearch
            label="Find users"
            value={query}
            onChange={setQuery}
            placeholder="Search by name or username"
          />
          {singleOnly && <small>This server supports adding one member at a time.</small>}
          <div className="member-options" role="group" aria-label="Available users">
            {!available.length && (
              <p className="muted">
                {query
                  ? 'No matching users.'
                  : 'No other active users are available for this role.'}
              </p>
            )}
            {available.map((user) => (
              <label key={user.id}>
                <input
                  type="checkbox"
                  checked={picked.has(user.id)}
                  disabled={busy || (!picked.has(user.id) && picked.size >= limit)}
                  onChange={(event) => {
                    const next = new Set(picked);
                    if (event.target.checked) next.add(user.id);
                    else next.delete(user.id);
                    setPicked(next);
                  }}
                />
                {user.display_name} <small>@{user.username}</small>
              </label>
            ))}
          </div>
          <label className="organization-check">
            <input type="checkbox" name="isGroupAdmin" /> Group admin for this group and its
            subgroups
          </label>
          <div className="organization-actions">
            <Button type="submit" disabled={busy || !picked.size}>
              Add selected ({picked.size})
            </Button>
            <Button variant="secondary" disabled={busy} onClick={reset}>
              Cancel
            </Button>
          </div>
        </form>
      )}
      <ListSearch
        label="Filter memberships"
        value={search}
        onChange={setSearch}
        placeholder="Name, role or subgroup"
      />
      <div className="member-grid-scroll">
        <table className="member-grid" aria-label="Group memberships">
          <thead>
            <tr>
              {(['name', 'role', 'source'] as const).map((key) => (
                <th
                  key={key}
                  aria-sort={sort === key ? (desc ? 'descending' : 'ascending') : 'none'}
                >
                  <button
                    type="button"
                    onClick={() => {
                      setDesc(key === sort && !desc);
                      setSort(key);
                    }}
                  >
                    {{ name: 'Member', role: 'Role', source: 'Source' }[key]}
                    {sort === key ? (desc ? ' ↓' : ' ↑') : ''}
                  </button>
                </th>
              ))}
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ member: m, source, name, role, active }) => {
              const url = base + '/' + m.user_id + '/' + m.role;
              const direct = m.group_id === group.id;
              const protectedRole =
                m.role === 'administrator' && (delegated || m.username === currentUsername);
              return (
                <tr key={m.group_id + '|' + m.user_id + '|' + m.role}>
                  <td>
                    <strong>{name}</strong>
                    <small>
                      @{m.username}
                      {!m.user_is_active && ' · Disabled'}
                    </small>
                  </td>
                  <td>
                    {role}
                    {m.is_group_admin && <small>Group admin</small>}
                    {m.is_default && <small>Default</small>}
                  </td>
                  <td>
                    {source}
                    {!active && <small>Inactive</small>}
                  </td>
                  <td>
                    {!direct ? (
                      <small>Manage in subgroup</small>
                    ) : delegated && protectedRole ? (
                      <small>System admin</small>
                    ) : (
                      <details>
                        <summary>Manage</summary>
                        {!m.is_default && group.is_active && (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              void run(
                                () => api(url, 'PATCH', { is_default: true }),
                                'Default group changed'
                              )
                            }
                          >
                            Make default
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void run(
                              () => api(url, 'PATCH', { is_group_admin: !m.is_group_admin }),
                              'Group admin updated'
                            )
                          }
                        >
                          {m.is_group_admin ? 'Remove group admin' : 'Make group admin'}
                        </button>
                        <button
                          type="button"
                          disabled={busy || protectedRole}
                          onClick={() => void run(() => api(url, 'DELETE'), 'Member removed')}
                        >
                          Remove
                        </button>
                      </details>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!rows.length && (
          <p className="muted">{search ? 'No matching memberships.' : 'No members yet.'}</p>
        )}
      </div>
    </section>
  );
}
