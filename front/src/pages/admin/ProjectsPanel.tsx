import { AdminHeading } from './AdminHeading';
import { Button } from '../../components/Button';
import { useResource, ResourceState } from '../../components/ResourceState';
import { ListSearch, matchesQuery } from '../../components/ListTools';
import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api, type Item } from '../../api';
import type { User, UserGroup } from './types';
import { groupPath, groupTree, projectAccess } from './groupModel';

export type Project = {
  id: string;
  key: string;
  name: string;
  description: string | null;
  member_count: number;
  group_count: number;
  item_count: number | null;
  is_member: boolean;
};

type ProjectMember = {
  user_id: string;
  username: string;
  display_name: string;
  added_at: string;
};

type ProjectGroup = {
  group_id: string;
  name: string;
  is_active: boolean;
  added_at: string;
};

type DuplicateLinkItem = {
  id: string;
  item_number: string;
  name: string;
  created_by_name: string | null;
  projects: { id: string; key: string; name: string }[];
};

type DuplicateLink = {
  item: DuplicateLinkItem;
  duplicate_of: DuplicateLinkItem;
  sha256: string;
  created_at: string;
};

function describeItem(item: DuplicateLinkItem): string {
  const projects = item.projects.length
    ? item.projects.map((project) => project.key).join(', ')
    : 'General';
  return `${item.item_number} · ${item.name} (${projects}${
    item.created_by_name ? `, by ${item.created_by_name}` : ''
  })`;
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Projects restrict who can read an item. An item with no projects is General and
 * readable by everyone; an item restricted to projects is readable by members of any
 * of them and by administrators.
 */
export function ProjectsPanel() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [selected, setSelected] = useState<Project | null>(null);
  const [query, setQuery] = useState('');
  const memberState = useResource<ProjectMember[]>(
    selected ? '/projects/' + selected.id + '/members' : null
  );
  const members = memberState.data ?? [];
  const groupState = useResource<ProjectGroup[]>(
    selected ? '/projects/' + selected.id + '/groups' : null
  );
  const projectGroups = groupState.data ?? [];
  const [groups, setGroups] = useState<UserGroup[]>([]);
  const [duplicateLinks, setDuplicateLinks] = useState<DuplicateLink[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [projectRows, userRows, linkRows, groupRows] = await Promise.all([
        api<Project[]>('/projects'),
        api<User[]>('/admin/users'),
        api<DuplicateLink[]>('/admin/duplicate-links'),
        api<UserGroup[]>('/admin/groups'),
      ]);
      setProjects(projectRows);
      setUsers(userRows);
      setGroups(groupRows);
      setDuplicateLinks(linkRows);
      setSelected((current) =>
        current ? (projectRows.find((row) => row.id === current.id) ?? null) : null
      );
    } catch (error) {
      setMessage(errorText(error));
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
    try {
      await action();
      setMessage(done);
      await load();
    } catch (error) {
      setMessage(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  const createProject = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void run(async () => {
      await api('/projects', 'POST', {
        key: String(data.get('key') ?? ''),
        name: String(data.get('name') ?? ''),
        description: String(data.get('description') ?? '') || null,
      });
      form.reset();
    }, 'Project created');
  };

  const addMember = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selected) return;
    const form = event.currentTarget;
    const userId = String(new FormData(form).get('userId') ?? '');
    if (!userId) return;
    void run(async () => {
      await api(`/projects/${selected.id}/members`, 'POST', { user_id: userId });
      memberState.retry();
      form.reset();
    }, 'Member added');
  };

  const addGroup = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selected) return;
    const form = event.currentTarget;
    const groupId = String(new FormData(form).get('groupId') ?? '');
    if (!groupId) return;
    void run(async () => {
      await api(`/projects/${selected.id}/groups`, 'POST', { group_id: groupId });
      groupState.retry();
      form.reset();
    }, 'Group added');
  };

  const setItemProjects = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const itemNumber = String(data.get('itemNumber') ?? '').trim();
    const projectIds = data.getAll('projectIds').map(String).filter(Boolean);
    if (!itemNumber) return;
    void run(
      async () => {
        const escaped = itemNumber.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        const found = await api<{ items: Item[] }>(
          `/items?include_incomplete=true&limit=1&item_number_regex=${encodeURIComponent(
            `^${escaped}$`
          )}`
        );
        const item = found.items[0];
        if (!item) throw new Error(`Item ${itemNumber} not found`);
        await api(`/items/${item.id}/projects`, 'PUT', { project_ids: projectIds });
        form.reset();
      },
      projectIds.length ? `Restricted ${itemNumber}` : `${itemNumber} is now General`
    );
  };

  const memberIds = new Set(members.map((member) => member.user_id));
  const projectGroupIds = new Set(projectGroups.map((group) => group.group_id));

  return (
    <div className="admin-tab-panel">
      <div className="admin-stack">
        <AdminHeading
          title="Projects"
          description="Project members, members of project groups (and their subgroups) and administrators can read restricted items. General items are visible to all signed-in users. Drafts stay private to their creators and administrators."
          loading={loading || busy}
          refresh={async () => {
            await load();
            memberState.retry();
            groupState.retry();
          }}
        />
        {message && <p role="status">{message}</p>}
        <details className="admin-section admin-disclosure">
          <summary>Create project</summary>
          <form className="admin-create-user" onSubmit={createProject}>
            <input
              aria-label="Project key"
              name="key"
              placeholder="Key (e.g. PRJ-100)"
              required
              maxLength={32}
            />
            <input
              aria-label="Project name"
              name="name"
              placeholder="Project name"
              required
              maxLength={255}
            />
            <input
              aria-label="Description"
              name="description"
              placeholder="Description (optional)"
            />
            <Button type="submit" disabled={busy}>
              Add project
            </Button>
          </form>
        </details>
        <div className="project-layout">
          <section className="admin-section">
            <div className="list-tools">
              <h2>Projects ({projects.length})</h2>
              <ListSearch
                label="Search projects"
                value={query}
                onChange={setQuery}
                placeholder="Project key or name"
              />
            </div>
            <div className="admin-records">
              {loading && <p className="muted">Loading…</p>}
              {!loading &&
                !projects.some((project) => matchesQuery(query, project.key, project.name)) && (
                  <p className="list-hint">
                    {query ? 'No matching projects.' : 'No projects yet.'}
                  </p>
                )}
              {projects
                .filter((project) => matchesQuery(query, project.key, project.name))
                .map((project) => (
                  <div
                    className="admin-record"
                    key={project.id}
                    aria-current={selected?.id === project.id}
                  >
                    <div className="project-label">
                      <strong>
                        {project.key} · {project.name}
                      </strong>
                      <span className="muted">
                        {' '}
                        {project.member_count} member(s) · {project.group_count} group(s) ·{' '}
                        {project.item_count ?? 0} restricted item(s)
                      </span>
                    </div>
                    <button
                      type="button"
                      aria-pressed={selected?.id === project.id}
                      disabled={busy}
                      onClick={() => setSelected(project)}
                    >
                      Members
                    </button>
                    <button
                      type="button"
                      disabled={busy || (project.item_count ?? 0) > 0}
                      title={
                        (project.item_count ?? 0) > 0
                          ? 'Remove this project from its items first'
                          : 'Delete project'
                      }
                      onClick={() =>
                        window.confirm('Delete project ' + project.key + '?') &&
                        void run(() => api(`/projects/${project.id}`, 'DELETE'), 'Project deleted')
                      }
                    >
                      Delete
                    </button>
                  </div>
                ))}
            </div>
          </section>
          <section className="admin-section">
            {selected ? (
              <>
                <h2>Members of {selected.key}</h2>
                {memberState.data && groupState.data && !memberState.error && !groupState.error && (
                  <EffectiveMembers
                    key={selected.id}
                    users={users}
                    groups={groups}
                    linked={projectGroupIds}
                    members={members}
                  />
                )}
                <h3>Direct members</h3>
                <ResourceState state={memberState} />
                <form key={selected.id} className="admin-create-user" onSubmit={addMember}>
                  <select name="userId" required aria-label="User to add">
                    <option value="">Choose a user</option>
                    {users
                      .filter((user) => user.is_active && !memberIds.has(user.id))
                      .map((user) => (
                        <option key={user.id} value={user.id}>
                          {user.display_name} ({user.username})
                        </option>
                      ))}
                  </select>
                  <Button
                    type="submit"
                    disabled={busy || memberState.loading || !!memberState.error}
                  >
                    Add member
                  </Button>
                </form>
                <div className="admin-records">
                  {memberState.data && members.length === 0 && (
                    <p className="muted">No members yet.</p>
                  )}
                  {members.map((member) => (
                    <div className="admin-record" key={member.user_id}>
                      <strong>{member.display_name}</strong>
                      <span className="muted"> {member.username}</span>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            await api(
                              `/projects/${selected.id}/members/${member.user_id}`,
                              'DELETE'
                            );
                            memberState.retry();
                          }, 'Member removed')
                        }
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                </div>
                <h3>Groups in {selected.key}</h3>
                <p className="muted">
                  Every member of these groups and of their subgroups belongs to the project.
                </p>
                <ResourceState state={groupState} />
                <form
                  key={`groups-${selected.id}`}
                  className="admin-create-user"
                  onSubmit={addGroup}
                >
                  <select name="groupId" required aria-label="Group to add">
                    <option value="">Choose a group</option>
                    {groupTree(groups)
                      .filter(({ group }) => !projectGroupIds.has(group.id))
                      .map(({ group }) => (
                        <option key={group.id} value={group.id}>
                          {groupPath(groups, group)}
                          {!group.is_active && ' (inactive)'}
                        </option>
                      ))}
                  </select>
                  <Button type="submit" disabled={busy || groupState.loading || !!groupState.error}>
                    Add group
                  </Button>
                </form>
                <div className="admin-records">
                  {groupState.data && projectGroups.length === 0 && (
                    <p className="muted">No groups yet.</p>
                  )}
                  {projectGroups.map((group) => (
                    <div className="admin-record" key={group.group_id}>
                      <strong>{group.name}</strong>
                      {!group.is_active && <span className="muted"> inactive</span>}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            await api(
                              `/projects/${selected.id}/groups/${group.group_id}`,
                              'DELETE'
                            );
                            groupState.retry();
                          }, 'Group removed')
                        }
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <>
                <h2>Project members</h2>
                <p className="muted">
                  Select Members on a project to manage the users and groups that can read it.
                </p>
              </>
            )}
          </section>
        </div>
        <section className="admin-section">
          <h2>Item access</h2>
          <p className="muted">
            Tick the projects that may read the item. Leave all unticked to make it General.
          </p>
          <form className="admin-create-user" onSubmit={setItemProjects}>
            <input aria-label="Item number" name="itemNumber" placeholder="Item number" required />
            {projects.map((project) => (
              <label key={project.id}>
                <input name="projectIds" type="checkbox" value={project.id} /> {project.key}
              </label>
            ))}
            <Button type="submit" disabled={busy}>
              Save item projects
            </Button>
          </form>
        </section>
        <section className="admin-section">
          <h2>Duplicate files across projects ({duplicateLinks.length})</h2>
          <p className="muted">
            These items were checked in from a file identical to an item their creator could not
            read, so each became its own item. The file is stored once. Merge them if they are the
            same part, then dismiss the entry. Only administrators see this list.
          </p>
          <div className="admin-records">
            {duplicateLinks.length === 0 && <p className="muted">None found.</p>}
            {duplicateLinks.map((link) => (
              <div className="admin-record" key={`${link.item.id}-${link.duplicate_of.id}`}>
                <strong>{describeItem(link.item)}</strong>
                <span className="muted"> is identical to {describeItem(link.duplicate_of)}</span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void run(
                      () =>
                        api(
                          `/admin/duplicate-links/${link.item.id}/${link.duplicate_of.id}`,
                          'DELETE'
                        ),
                      'Entry dismissed'
                    )
                  }
                >
                  Dismiss
                </button>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}

function EffectiveMembers({
  users,
  groups,
  linked,
  members,
}: {
  users: User[];
  groups: UserGroup[];
  linked: Set<string>;
  members: ProjectMember[];
}) {
  const [query, setQuery] = useState('');
  const access = projectAccess(
    groups,
    linked,
    members.map((member) => member.user_id)
  );
  const active = users.filter(
    (user) => user.is_active && (access.has(user.id) || user.roles.includes('administrator'))
  );
  const filtered = active.filter((user) => matchesQuery(query, user.username, user.display_name));
  return (
    <details className="effective-members">
      <summary>Effective read access ({active.length})</summary>
      <ListSearch
        label="Find project users"
        placeholder="Name or username"
        value={query}
        onChange={setQuery}
      />
      <div className="member-grid-scroll">
        <table className="member-grid">
          <thead>
            <tr>
              <th>User</th>
              <th>Access through</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((user) => (
              <tr key={user.id}>
                <td>
                  {user.display_name}
                  <small>@{user.username}</small>
                </td>
                <td>
                  {[
                    ...(access.get(user.id) ?? []),
                    ...(user.roles.includes('administrator') ? ['System administrator'] : []),
                  ].join(', ')}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!filtered.length && <p className="muted">No matching users.</p>}
      </div>
    </details>
  );
}
