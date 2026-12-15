import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { ActionDialog } from '../../components/ActionDialog';
import { GroupMembers, type DirectoryUser } from './GroupMembers';
import { ResourceState, useResource } from '../../components/ResourceState';
import { api, ApiError } from '../../workflow-api';
import { Button } from '../../components/Button';
import { ListSearch, matchesQuery } from '../../components/ListTools';
import { AdminHeading } from './AdminHeading';
import { ROLES, type User, type UserGroup } from './types';

import { groupTree, groupPath, descendantIds, roleLabel, ROLE_HELP } from './groupModel';
export { groupTree, groupPath, roleLabel } from './groupModel';

/**
 * Explain a failed group load. A server older than this UI has no /admin/groups route and
 * answers "Not Found", which on its own tells the administrator nothing.
 */
export function groupsLoadError(reason: unknown): string {
  const text = errorText(reason);
  return /^(Not Found|Method Not Allowed|Request failed \(40[45]\))$/.test(text)
    ? 'Group management is not available on this server yet. Restart the backend with the latest code, then retry.'
    : text;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

async function memberDirectory(delegated: boolean) {
  try {
    const users = await api<DirectoryUser[]>('/admin/groups/member-options');
    return { users, legacy: false };
  } catch (reason) {
    // Older APIs match this path against the PATCH/DELETE group route and return 405.
    // Never request the full account list as a delegate or after an authorization error.
    if (delegated || !(reason instanceof ApiError) || ![404, 405].includes(reason.status)) {
      throw reason;
    }
    const accounts = await api<User[]>('/admin/users');
    const users = accounts
      .filter((user) => user.is_active)
      .map(({ id, username, display_name }) => ({ id, username, display_name }));
    return { users, legacy: true };
  }
}

type Directory = Awaited<ReturnType<typeof memberDirectory>>;

/**
 * The organization: a tree of groups, the roles each group offers, and who holds which
 * role in which group. A user's roles are the union of their memberships in active groups.
 */
export function OrganizationPanel({
  currentUsername,
  onChanged,
  delegated = false,
}: {
  delegated?: boolean;
  currentUsername: string;
  onChanged?: () => void;
}) {
  const [groups, setGroups] = useState<UserGroup[]>([]);
  const [directory, setDirectory] = useState<Directory | null>(null);
  const [collapsed, setCollapsed] = useState(new Set<string>());
  const [createParent, setCreateParent] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    const [groupResult, directoryResult] = await Promise.allSettled([
      api<UserGroup[]>('/admin/groups'),
      memberDirectory(delegated),
    ]);
    setLoading(false);
    setDirectory(directoryResult.status === 'fulfilled' ? directoryResult.value : null);
    if (groupResult.status === 'rejected') {
      setGroups([]);
      setError(groupsLoadError(groupResult.reason));
      return;
    }
    setGroups(groupResult.value);
    setSelectedId((current) =>
      current && groupResult.value.some((group) => group.id === current) ? current : null
    );
    if (directoryResult.status === 'rejected') {
      setError('The member directory is unavailable. Refresh to retry adding members.');
    }
  }, [delegated]);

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

  const parents = new Set(groups.map((g) => g.parent_id));
  const hidden = new Set<string>();
  for (const { group } of tree) {
    if (group.parent_id && (collapsed.has(group.parent_id) || hidden.has(group.parent_id)))
      hidden.add(group.id);
  }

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
      setCreateParent(created.id);
      setQuery('');
      setCollapsed(new Set());
      form.closest('details')?.removeAttribute('open');
    }, 'Group created');
  };

  return (
    <div className="admin-tab-panel">
      <div className="admin-stack">
        <AdminHeading
          title="Organization"
          description={
            delegated
              ? 'Manage memberships in your groups and their subgroups.'
              : 'Manage groups, assigned roles and membership. Roles from active groups apply across the organization.'
          }
          loading={loading || busy}
          refresh={load}
        />
        {message && <p role="status">{message}</p>}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {!delegated && (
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
              <select
                name="parentId"
                aria-label="Parent group"
                value={createParent}
                onChange={(e) => setCreateParent(e.target.value)}
              >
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
                    <input
                      type="checkbox"
                      name="roles"
                      value={role}
                      defaultChecked={role === 'reader'}
                    />{' '}
                    {roleLabel(role)}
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
        )}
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
            {groups.length > 0 && (
              <div className="organization-actions tree-actions">
                <Button
                  variant="ghost"
                  disabled={!!visibleIds}
                  onClick={() => setCollapsed(new Set())}
                >
                  Expand all
                </Button>
                <Button
                  variant="ghost"
                  disabled={!!visibleIds}
                  onClick={() => setCollapsed(new Set(groups.map((g) => g.id)))}
                >
                  Collapse all
                </Button>
              </div>
            )}
            <ul className="organization-tree" role="tree" aria-label="Organization groups">
              {loading && groups.length === 0 && <li className="muted">Loading…</li>}
              {!loading && groups.length === 0 && <li className="list-hint">No groups yet.</li>}
              {visibleIds?.size === 0 && <li className="list-hint">No matching groups</li>}
              {tree
                .filter(({ group }) =>
                  visibleIds ? visibleIds.has(group.id) : !hidden.has(group.id)
                )
                .map(({ group, depth }) => (
                  <li
                    key={group.id}
                    role="treeitem"
                    aria-level={depth + 1}
                    style={{ paddingInlineStart: `${depth * 1.15}rem` }}
                    aria-expanded={
                      parents.has(group.id) ? !!visibleIds || !collapsed.has(group.id) : undefined
                    }
                    aria-selected={group.id === selectedId}
                  >
                    {parents.has(group.id) ? (
                      <button
                        type="button"
                        className="tree-toggle"
                        disabled={!!visibleIds}
                        aria-label={`${collapsed.has(group.id) && !visibleIds ? 'Expand' : 'Collapse'} branch`}
                        onClick={() => {
                          const next = new Set(collapsed);
                          if (next.has(group.id)) next.delete(group.id);
                          else next.add(group.id);
                          setCollapsed(next);
                        }}
                      >
                        {collapsed.has(group.id) && !visibleIds ? (
                          <ChevronRight size={16} />
                        ) : (
                          <ChevronDown size={16} />
                        )}
                      </button>
                    ) : (
                      <span />
                    )}
                    <button
                      type="button"
                      className="organization-node"
                      aria-pressed={group.id === selectedId}
                      onClick={() => {
                        setSelectedId(group.id);
                        setCreateParent(group.id);
                      }}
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
                delegated={delegated}
                groups={groups}
                directory={directory}
                busy={busy}
                currentUsername={currentUsername}
                run={run}
                onDeleted={() => {
                  setSelectedId(null);
                  setCreateParent('');
                }}
              />
            ) : (
              <>
                <h2>Group details</h2>
                <p className="muted">Select a group to view roles and manage membership.</p>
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
  delegated,
  groups,
  directory,
  busy,
  currentUsername,
  run,
  onDeleted,
}: {
  group: UserGroup;
  delegated: boolean;
  groups: UserGroup[];
  directory: Directory | null;
  busy: boolean;
  currentUsername: string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
  onDeleted: () => void;
}) {
  const invalidParents = descendantIds(groups, group.id);
  const children = groups.filter((value) => value.parent_id === group.id);
  const [dialog, setDialog] = useState<'Rename' | 'Move' | 'Delete' | 'Deactivate' | null>(null);
  const [history, setHistory] = useState(false);
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const legacy =
    directory?.legacy || group.linked_projects === undefined || group.approval_count === undefined;
  const projects = group.linked_projects ?? [];
  const blockers = [
    group.members.length
      ? `${group.members.length} direct membership${group.members.length === 1 ? '' : 's'}`
      : '',
    children.length ? `${children.length} subgroup${children.length === 1 ? '' : 's'}` : '',
    projects.length ? 'Linked projects: ' + projects.join(', ') : '',
    group.approval_count
      ? `${group.approval_count} approval record${group.approval_count === 1 ? '' : 's'}`
      : '',
  ].filter(Boolean);
  const summary =
    blockers.join(' · ') ||
    (legacy
      ? 'Update the API to check dependencies before deleting this group.'
      : 'No direct dependencies');
  const disabledDelete = legacy || group.is_system || blockers.length > 0;
  const heldRoles = new Set(group.members.map((member) => member.role));
  const base = `/admin/groups/${group.id}`;

  function apply(payload: Record<string, unknown>) {
    setDialog(null);
    void run(() => api(base, 'PATCH', payload), 'Group saved');
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const update = {
      description: String(data.get('description') ?? '') || null,
      is_active: data.has('isActive'),
      roles: data.getAll('roles').map(String),
    };
    if (group.is_active && !update.is_active) {
      // Only reflect deactivation after the confirmation succeeds.
      const active = event.currentTarget.elements.namedItem('isActive');
      if (active instanceof HTMLInputElement) active.checked = true;
      setDraft(update);
      setDialog('Deactivate');
    } else apply(update);
  }

  return (
    <>
      <h2>{groupPath(groups, group)}</h2>
      {!delegated && (
        <>
          <div className="organization-actions">
            <Button
              variant="secondary"
              disabled={busy || group.is_system}
              onClick={() => setDialog('Rename')}
            >
              Rename
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => setDialog('Move')}>
              Move
            </Button>
            {!legacy && (
              <Button variant="ghost" onClick={() => setHistory(!history)} aria-expanded={history}>
                Activity
              </Button>
            )}
          </div>
          {!legacy && history && !busy && (
            <GroupActivity base={base} users={directory?.users ?? []} />
          )}
          <p className="group-dependencies">{summary}</p>
          {dialog && (
            <ActionDialog title={dialog + ' group'} onClose={() => setDialog(null)}>
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  const data = new FormData(event.currentTarget);
                  if (dialog === 'Delete') {
                    setDialog(null);
                    void run(async () => {
                      await api(base, 'DELETE');
                      onDeleted();
                    }, 'Group deleted');
                  } else if (dialog === 'Rename') apply({ name: String(data.get('name')).trim() });
                  else if (dialog === 'Move') apply({ parent_id: data.get('parentId') || null });
                  else apply(draft);
                }}
              >
                {dialog === 'Rename' ? (
                  <label className="dialog-field">
                    New group name
                    <input
                      name="name"
                      defaultValue={group.name}
                      required
                      maxLength={100}
                      pattern=".*\S.*"
                    />
                  </label>
                ) : dialog === 'Move' ? (
                  <label className="organization-field">
                    Parent group
                    <select name="parentId" defaultValue={group.parent_id ?? ''}>
                      <option value="">No parent (top level)</option>
                      {groupTree(groups)
                        .filter(({ group: candidate }) => !invalidParents.has(candidate.id))
                        .map(({ group: candidate }) => (
                          <option key={candidate.id} value={candidate.id}>
                            {groupPath(groups, candidate)}
                          </option>
                        ))}
                    </select>
                    Moving a group can change inherited project access and approval routing.
                  </label>
                ) : (
                  <>
                    <p>
                      {dialog} <strong>{group.name}</strong>?
                    </p>
                    <p>{summary}</p>
                    {dialog === 'Deactivate' && (
                      <p>
                        Members lose roles from this group. Their default moves to another active
                        membership when available.
                      </p>
                    )}
                  </>
                )}
                <div className="dialog-actions">
                  <Button variant="secondary" onClick={() => setDialog(null)}>
                    Cancel
                  </Button>
                  <Button
                    type="submit"
                    variant={dialog === 'Delete' || dialog === 'Deactivate' ? 'danger' : 'primary'}
                    disabled={busy}
                  >
                    {dialog} group
                  </Button>
                </div>
              </form>
            </ActionDialog>
          )}
          <form
            key={JSON.stringify([group.description, group.roles, group.is_active])}
            className="organization-group-form"
            aria-label="Edit group"
            onSubmit={save}
          >
            <label className="organization-field">
              Name
              <input readOnly value={group.name} />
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
                    {roleLabel(role)}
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
                disabled={busy || disabledDelete}
                title={
                  group.is_system
                    ? 'The system group cannot be deleted'
                    : disabledDelete
                      ? summary
                      : 'Delete group'
                }
                onClick={() => setDialog('Delete')}
              >
                Delete group
              </button>
            </footer>
          </form>
        </>
      )}
      {group.can_manage_members ? (
        <GroupMembers
          key={JSON.stringify([group.roles, group.is_active, legacy, !!directory])}
          group={group}
          groups={groups}
          users={directory?.users ?? null}
          singleOnly={legacy}
          delegated={delegated}
          currentUsername={currentUsername}
          busy={busy}
          run={run}
        />
      ) : (
        <p className="muted">Choose a subgroup you administer to manage its members.</p>
      )}
    </>
  );
}

function GroupActivity({ base, users }: { base: string; users: DirectoryUser[] }) {
  const state = useResource<
    {
      action: string;
      actor: string | null;
      occurred_at: string;
      details: { role?: string; user_id?: string; fields?: string[] };
    }[]
  >(base + '/activity');
  return (
    <section className="group-history">
      <h3>Recent activity</h3>
      <ResourceState state={state} />
      {state.data?.length === 0 && <p className="muted">No recorded activity.</p>}
      {state.data?.map((entry, index) => (
        <div className="admin-record" key={index}>
          <strong>{entry.action.replace(/^group\./, '').replaceAll('_', ' ')}</strong>
          <span>
            {[
              users.find((u) => u.id === entry.details.user_id)?.display_name ??
                entry.details.user_id,
              entry.details.role,
              entry.details.fields?.join(', '),
            ]
              .filter(Boolean)
              .join(' · ')}
          </span>
          <span className="muted">
            {entry.actor ?? 'System'} · {new Date(entry.occurred_at).toLocaleString()}
          </span>
        </div>
      ))}
    </section>
  );
}
