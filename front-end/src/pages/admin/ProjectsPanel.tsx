import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api, type Item } from '../../api';
import type { User } from './types';

export type Project = {
  id: string;
  key: string;
  name: string;
  description: string | null;
  member_count: number;
  item_count: number | null;
  is_member: boolean;
};

type ProjectMember = {
  user_id: string;
  username: string;
  display_name: string;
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
  const [members, setMembers] = useState<ProjectMember[]>([]);
  const [duplicateLinks, setDuplicateLinks] = useState<DuplicateLink[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [projectRows, userRows, linkRows] = await Promise.all([
        api<Project[]>('/projects'),
        api<User[]>('/admin/users'),
        api<DuplicateLink[]>('/admin/duplicate-links'),
      ]);
      setProjects(projectRows);
      setUsers(userRows);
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

  const loadMembers = useCallback(async (project: Project | null) => {
    if (!project) {
      setMembers([]);
      return;
    }
    try {
      setMembers(await api<ProjectMember[]>(`/projects/${project.id}/members`));
    } catch (error) {
      setMessage(errorText(error));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void loadMembers(selected);
  }, [selected, loadMembers]);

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
      await loadMembers(selected);
      form.reset();
    }, 'Member added');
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

  return (
    <div className="admin-tab-panel">
      <div className="admin-section" style={{ padding: '0 1.25rem 1.25rem' }}>
        <h2>Projects</h2>
        <p className="muted">
          Items with no project are General and readable by every signed-in user. An item restricted
          to one or more projects is readable only by members of those projects and administrators.
          Drafts stay visible only to their creator and administrators.
        </p>
        {message && <p role="status">{message}</p>}
        <form className="admin-create-user" onSubmit={createProject}>
          <input name="key" placeholder="Key (e.g. PRJ-100)" required maxLength={32} />
          <input name="name" placeholder="Project name" required maxLength={255} />
          <input name="description" placeholder="Description (optional)" />
          <button disabled={busy}>Add project</button>
        </form>
        <div className="notification-list">
          {loading && <p className="muted">Loading…</p>}
          {projects.map((project) => (
            <div
              className="notification-card"
              key={project.id}
              aria-current={selected?.id === project.id}
            >
              <strong>
                {project.key} · {project.name}
              </strong>
              <span className="muted">
                {' '}
                {project.member_count} member(s) · {project.item_count ?? 0} restricted item(s)
              </span>
              <button type="button" onClick={() => setSelected(project)}>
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
                  void run(() => api(`/projects/${project.id}`, 'DELETE'), 'Project deleted')
                }
              >
                Delete
              </button>
            </div>
          ))}
        </div>

        {selected && (
          <>
            <h2>Members of {selected.key}</h2>
            <form className="admin-create-user" onSubmit={addMember}>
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
              <button disabled={busy}>Add member</button>
            </form>
            <div className="notification-list">
              {members.length === 0 && <p className="muted">No members yet.</p>}
              {members.map((member) => (
                <div className="notification-card" key={member.user_id}>
                  <strong>{member.display_name}</strong>
                  <span className="muted"> {member.username}</span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        await api(`/projects/${selected.id}/members/${member.user_id}`, 'DELETE');
                        await loadMembers(selected);
                      }, 'Member removed')
                    }
                  >
                    Remove
                  </button>
                </div>
              ))}
            </div>
          </>
        )}

        <h2>Set the projects of an item</h2>
        <p className="muted">
          Tick the projects that may read the item. Leave all unticked to make it General.
        </p>
        <form className="admin-create-user" onSubmit={setItemProjects}>
          <input name="itemNumber" placeholder="Item number" required />
          {projects.map((project) => (
            <label key={project.id}>
              <input name="projectIds" type="checkbox" value={project.id} /> {project.key}
            </label>
          ))}
          <button disabled={busy}>Save item projects</button>
        </form>

        <h2>Same file in different projects</h2>
        <p className="muted">
          These items were checked in from a file identical to an item their creator could not read,
          so each became its own item. The file is stored once. Merge them if they are the same
          part, then dismiss the entry. Only administrators see this list.
        </p>
        <div className="notification-list">
          {duplicateLinks.length === 0 && <p className="muted">None found.</p>}
          {duplicateLinks.map((link) => (
            <div className="notification-card" key={`${link.item.id}-${link.duplicate_of.id}`}>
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
      </div>
    </div>
  );
}
