import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { api } from '../../api';
import { Button } from '../../components/Button';
import { ListSearch, matchesQuery } from '../../components/ListTools';
import { AdminHeading } from './AdminHeading';
import { ROLES, type Role, type User, type UserGroup } from './types';

const ROLE_LABELS: Record<Role, string> = {
  reader: 'Reader',
  designer: 'Designer',
  reviewer: 'Reviewer',
  administrator: 'Administrator',
};

const ROLE_HELP: Record<Role, string> = {
  reader: 'Every user can read; this role only records that the user belongs here.',
  designer: 'Creates and changes items and releases revisions they created.',
  reviewer: 'Approves revisions and change packages routed to the group.',
  administrator: 'Manages users, the organization, projects and settings.',
};

export function roleLabel(role: string): string {
  return ROLE_LABELS[role as Role] ?? role;
}

/** "Engineering / Mechanical" style path of a group in the tree. */
export function groupPath(groups: UserGroup[], group: UserGroup): string {
  const byId = new Map(groups.map((value) => [value.id, value]));
  const names = [group.name];
  const seen = new Set([group.id]);
  let parent = group.parent_id ? byId.get(group.parent_id) : undefined;
  while (parent && !seen.has(parent.id)) {
    names.unshift(parent.name);
    seen.add(parent.id);
    parent = parent.parent_id ? byId.get(parent.parent_id) : undefined;
  }
  return names.join(' / ');
}

type TreeRow = { group: UserGroup; depth: number };

/** Groups in tree order (parents before children, siblings by name) with their depth. */
export function groupTree(groups: UserGroup[]): TreeRow[] {
  const ids = new Set(groups.map((group) => group.id));
  const children = new Map<string | null, UserGroup[]>();
  for (const group of groups) {
    const parent = group.parent_id && ids.has(group.parent_id) ? group.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), group]);
  }
  const rows: TreeRow[] = [];
  const visit = (parent: string | null, depth: number) => {
    const siblings = [...(children.get(parent) ?? [])].sort((a, b) => a.name.localeCompare(b.name));
    for (const group of siblings) {
      rows.push({ group, depth });
      visit(group.id, depth + 1);
    }
  };
  visit(null, 0);
  return rows;
}

function descendantIds(groups: UserGroup[], rootId: string): Set<string> {
  const found = new Set([rootId]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const group of groups) {
      if (group.parent_id && found.has(group.parent_id) && !found.has(group.id)) {
        found.add(group.id);
        grew = true;
      }
    }
  }
  return found;
}

/**
 * Explain a failed group load. A server older than this UI has no /admin/groups route and
 * answers "Not Found", which on its own tells the administrator nothing.
 */
export function groupsLoadError(reason: unknown): string {
  const text = errorText(reason);
  return text === 'Not Found' || text === 'Request failed (404)'
    ? 'Group management is not available on this server yet. Restart the backend with the latest code, then retry.'
    : text;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * The organization: a tree of groups, the roles each group offers, and who holds which
 * role in which group. A user's roles are the union of their memberships in active groups.
 */
export function OrganizationPanel({
  currentUsername,
  onChanged,
}: {
  currentUsername: string;
  onChanged?: () => void;
}) {
  const [groups, setGroups] = useState<UserGroup[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [groupRows, userRows] = await Promise.all([
        api<UserGroup[]>('/admin/groups'),
        api<User[]>('/admin/users'),
      ]);
      setGroups(groupRows);
      setUsers(userRows.map((user) => ({ ...user, memberships: user.memberships ?? [] })));
      setSelectedId((current) =>
        current && groupRows.some((group) => group.id === current) ? current : null
      );
    } catch (reason) {
      setError(groupsLoadError(reason));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setMessage('');
    setError('');
    try {
      await action();
      setMessage(done);
      onChanged?.();
      await load();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  const tree = useMemo(() => groupTree(groups), [groups]);
  const selected = groups.find((group) => group.id === selectedId) ?? null;
  const visibleIds = useMemo(() => {
    if (!query.trim()) return null;
    const matches = groups.filter(
      (group) =>
        matchesQuery(query, group.name, group.description ?? '') ||
        group.members.some((member) => matchesQuery(query, member.display_name, member.username))
    );
    // Keep the ancestors of a match so the tree still reads as a tree.
    const byId = new Map(groups.map((group) => [group.id, group]));
    const ids = new Set<string>();
    for (const match of matches) {
      let current: UserGroup | undefined = match;
      while (current && !ids.has(current.id)) {
        ids.add(current.id);
        current = current.parent_id ? byId.get(current.parent_id) : undefined;
      }
    }
    return ids;
  }, [groups, query]);

  const createGroup = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run(async () => {
      const created = await api<UserGroup>('/admin/groups', 'POST', {
        name: String(data.get('name') ?? ''),
        description: String(data.get('description') ?? '') || null,
        parent_id: String(data.get('parentId') ?? '') || null,
        roles: data.getAll('roles').map(String),
      });
      form.reset();
      setSelectedId(created.id);
    }, 'Group created');
  };

  return (
    <div className="admin-tab-panel">
      <div className="admin-stack">
        <AdminHeading
          title="Organization"
          description="Groups form a tree. Each group offers roles, and a user holds a role in a group. A user's roles are the union of their memberships in active groups; administrator does not include the other roles."
          loading={loading || busy}
          refresh={load}
        />
        {message && <p role="status">{message}</p>}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <details className="admin-section admin-disclosure">
          <summary>Create group</summary>
          <form className="organization-group-form organization-create" onSubmit={createGroup}>
            <input
              aria-label="Group name"
              name="name"
              placeholder="Group name"
              required
              maxLength={100}
            />
            <select name="parentId" aria-label="Parent group" defaultValue={selected?.id ?? ''}>
              <option value="">No parent (top level)</option>
              {tree.map(({ group, depth }) => (
                <option key={group.id} value={group.id}>
                  {' '.repeat(depth * 2)}
                  {group.name}
                </option>
              ))}
            </select>
            <input
              aria-label="Description"
              name="description"
              placeholder="Description (optional)"
            />
            <fieldset className="organization-roles">
              <legend>Roles offered</legend>
              {ROLES.map((role) => (
                <label key={role} title={ROLE_HELP[role]}>
                  <input type="checkbox" name="roles" value={role} /> {ROLE_LABELS[role]}
                </label>
              ))}
            </fieldset>
            <div className="organization-actions">
              <Button type="submit" disabled={busy}>
                Add group
              </Button>
            </div>
          </form>
        </details>
        <div className="project-layout organization-layout">
          <section className="admin-section" aria-labelledby="organization-tree-title">
            <div className="list-tools">
              <h2 id="organization-tree-title">Groups ({groups.length})</h2>
              <ListSearch
                label="Search groups"
                value={query}
                onChange={setQuery}
                placeholder="Group or member name"
              />
            </div>
            <ul className="organization-tree" role="tree" aria-label="Organization groups">
              {loading && groups.length === 0 && <li className="muted">Loading…</li>}
              {!loading && groups.length === 0 && <li className="list-hint">No groups yet.</li>}
              {tree
                .filter(({ group }) => !visibleIds || visibleIds.has(group.id))
                .map(({ group, depth }) => (
                  <li
                    key={group.id}
                    role="treeitem"
                    aria-level={depth + 1}
                    aria-selected={group.id === selectedId}
                  >
                    <button
                      type="button"
                      className="organization-node"
                      style={{ paddingInlineStart: `${0.5 + depth * 1.25}rem` }}
                      aria-pressed={group.id === selectedId}
                      onClick={() => setSelectedId(group.id)}
                    >
                      <strong>{group.name}</strong>
                      {!group.is_active && <span className="badge-muted">inactive</span>}
                      <span className="muted">
                        {group.roles.length ? group.roles.map(roleLabel).join(', ') : 'No roles'} ·{' '}
                        {new Set(group.members.map((member) => member.user_id)).size} member(s)
                      </span>
                    </button>
                  </li>
                ))}
            </ul>
          </section>
          <section className="admin-section" aria-live="polite">
            {selected ? (
              <GroupDetails
                key={selected.id}
                group={selected}
                groups={groups}
                users={users}
                busy={busy}
                currentUsername={currentUsername}
                run={run}
                onDeleted={() => setSelectedId(null)}
              />
            ) : (
              <>
                <h2>Group details</h2>
                <p className="muted">
                  Select a group to edit it, choose the roles it offers, and manage its members.
                </p>
              </>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}

function GroupDetails({
  group,
  groups,
  users,
  busy,
  currentUsername,
  run,
  onDeleted,
}: {
  group: UserGroup;
  groups: UserGroup[];
  users: User[];
  busy: boolean;
  currentUsername: string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
  onDeleted: () => void;
}) {
  const invalidParents = descendantIds(groups, group.id);
  const hasChildren = groups.some((value) => value.parent_id === group.id);
  const heldRoles = new Set(group.members.map((member) => member.role));
  const base = `/admin/groups/${group.id}`;

  const save = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void run(
      () =>
        api(base, 'PATCH', {
          name: String(data.get('name') ?? ''),
          description: String(data.get('description') ?? '') || null,
          parent_id: String(data.get('parentId') ?? '') || null,
          is_active: data.get('isActive') === 'on',
          roles: data.getAll('roles').map(String),
        }),
      'Group saved'
    );
  };

  const addMember = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const userId = String(data.get('userId') ?? '');
    const role = String(data.get('role') ?? '');
    if (!userId || !role) return;
    void run(async () => {
      await api(`${base}/members`, 'POST', {
        user_id: userId,
        role,
        is_group_admin: data.get('isGroupAdmin') === 'on',
      });
      form.reset();
    }, 'Member added');
  };

  return (
    <>
      <h2>{groupPath(groups, group)}</h2>
      <form className="organization-group-form" aria-label="Edit group" onSubmit={save}>
        <label className="organization-field">
          Name
          <input
            name="name"
            defaultValue={group.name}
            required
            maxLength={100}
            readOnly={group.is_system}
            title={group.is_system ? 'The system group cannot be renamed' : undefined}
          />
        </label>
        <label className="organization-field">
          Parent group
          <select name="parentId" defaultValue={group.parent_id ?? ''}>
            <option value="">No parent (top level)</option>
            {groupTree(groups)
              .filter(({ group: candidate }) => !invalidParents.has(candidate.id))
              .map(({ group: candidate, depth }) => (
                <option key={candidate.id} value={candidate.id}>
                  {' '.repeat(depth * 2)}
                  {candidate.name}
                </option>
              ))}
          </select>
        </label>
        <label className="organization-field">
          Description
          <input name="description" defaultValue={group.description ?? ''} />
        </label>
        <fieldset className="organization-roles">
          <legend>Roles offered</legend>
          {ROLES.map((role) => {
            const held = heldRoles.has(role);
            return (
              <label key={role} title={held ? 'Members hold this role' : ROLE_HELP[role]}>
                {held && <input type="hidden" name="roles" value={role} />}
                <input
                  type="checkbox"
                  name="roles"
                  value={role}
                  defaultChecked={group.roles.includes(role)}
                  disabled={held}
                />{' '}
                {ROLE_LABELS[role]}
              </label>
            );
          })}
        </fieldset>
        <label className="organization-check">
          <input type="checkbox" name="isActive" defaultChecked={group.is_active} />
          Group active (members of an inactive group lose the roles they hold through it)
        </label>
        <footer className="organization-actions">
          <Button type="submit" disabled={busy}>
            Save group
          </Button>
          <button
            type="button"
            disabled={busy || group.is_system || hasChildren}
            title={
              group.is_system
                ? 'The system group cannot be deleted'
                : hasChildren
                  ? 'Move or delete the subgroups first'
                  : 'Delete group'
            }
            onClick={() =>
              window.confirm(`Delete group ${group.name}?`) &&
              void run(async () => {
                await api(base, 'DELETE');
                onDeleted();
              }, 'Group deleted')
            }
          >
            Delete group
          </button>
        </footer>
      </form>

      <h3>Members</h3>
      {group.roles.length === 0 ? (
        <p className="muted">Choose the roles this group offers before adding members.</p>
      ) : (
        <form className="organization-add-member" aria-label="Add member" onSubmit={addMember}>
          <select name="userId" required aria-label="User to add">
            <option value="">Choose a user</option>
            {users
              .filter((user) => user.is_active)
              .map((user) => (
                <option key={user.id} value={user.id}>
                  {user.display_name} ({user.username})
                </option>
              ))}
          </select>
          <select name="role" required aria-label="Role in group" defaultValue={group.roles[0]}>
            {group.roles.map((role) => (
              <option key={role} value={role}>
                {roleLabel(role)}
              </option>
            ))}
          </select>
          <label
            className="organization-check"
            title="Group administrators manage the members of this group and its subgroups"
          >
            <input type="checkbox" name="isGroupAdmin" /> Group admin
          </label>
          <Button type="submit" disabled={busy}>
            Add member
          </Button>
        </form>
      )}
      <div className="admin-records organization-members">
        {group.members.length === 0 && <p className="muted">No members yet.</p>}
        {group.members.map((member) => {
          const memberUrl = `${base}/members/${member.user_id}/${member.role}`;
          const ownAdministrator =
            member.role === 'administrator' && member.username === currentUsername;
          return (
            <div
              className="admin-record organization-member"
              key={`${member.user_id}|${member.role}`}
            >
              <div className="project-label">
                <strong>{member.display_name}</strong>
                <span className="muted">
                  {' '}
                  {member.username} · {roleLabel(member.role)}
                  {member.is_default && ' · default group'}
                  {member.is_group_admin && ' · group admin'}
                  {!member.user_is_active && ' · account disabled'}
                </span>
              </div>
              <div className="organization-member-actions">
                {!member.is_default && (
                  <button
                    type="button"
                    disabled={busy}
                    title="Mark this as the user's home group"
                    onClick={() =>
                      void run(
                        () => api(memberUrl, 'PATCH', { is_default: true }),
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
                      () => api(memberUrl, 'PATCH', { is_group_admin: !member.is_group_admin }),
                      member.is_group_admin ? 'Group admin removed' : 'Group admin granted'
                    )
                  }
                >
                  {member.is_group_admin ? 'Remove group admin' : 'Make group admin'}
                </button>
                <button
                  type="button"
                  disabled={busy || ownAdministrator}
                  title={
                    ownAdministrator ? 'You cannot remove your own administrator access' : undefined
                  }
                  onClick={() => void run(() => api(memberUrl, 'DELETE'), 'Member removed')}
                >
                  Remove
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}
