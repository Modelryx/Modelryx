import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api, type Item } from '../../api';
import type { User } from './types';

export type Project = {
  id: string;
  key: string;
  name: string;
  description: string | null;
  is_open: boolean;
  is_default: boolean;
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

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Projects decide who can read an item. Open projects (like the built-in General
 * project) are readable by everyone; closed projects only by their members and
 * administrators.
 */
export function ProjectsPanel() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [selected, setSelected] = useState<Project | null>(null);
  const [members, setMembers] = useState<ProjectMember[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [projectRows, userRows] = await Promise.all([
        api<Project[]>('/projects'),
        api<User[]>('/admin/users'),
      ]);
      setProjects(projectRows);
      setUsers(userRows);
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
        is_open: data.get('isOpen') === 'on',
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

  const moveItem = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const itemNumber = String(data.get('itemNumber') ?? '').trim();
    const projectId = String(data.get('projectId') ?? '');
    if (!itemNumber || !projectId) return;
    void run(async () => {
      const escaped = itemNumber.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const found = await api<{ items: Item[] }>(
        `/items?include_incomplete=true&limit=1&item_number_regex=${encodeURIComponent(
          `^${escaped}$`
        )}`
      );
      const item = found.items[0];
      if (!item) throw new Error(`Item ${itemNumber} not found`);
      await api(`/items/${item.id}/project`, 'PUT', { project_id: projectId });
      form.reset();
    }, `Moved ${itemNumber}`);
  };

  const memberIds = new Set(members.map((member) => member.user_id));

  return (
    <div className="admin-tab-panel">
      <div className="admin-section" style={{ padding: '0 1.25rem 1.25rem' }}>
        <h2>Projects</h2>
        <p className="muted">
          Every item belongs to one project. Open projects are readable by every signed-in user.
          Closed projects are readable only by their members and administrators. Drafts stay visible
          only to their creator and administrators in every project.
        </p>
        {message && <p role="status">{message}</p>}
        <form className="admin-create-user" onSubmit={createProject}>
          <input name="key" placeholder="Key (e.g. PRJ-100)" required maxLength={32} />
          <input name="name" placeholder="Project name" required maxLength={255} />
          <input name="description" placeholder="Description (optional)" />
          <label>
            <input name="isOpen" type="checkbox" /> Open to everyone
          </label>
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
                {project.is_open ? 'Open to everyone' : 'Members only'} · {project.member_count}{' '}
                member(s) · {project.item_count ?? 0} item(s)
                {project.is_default ? ' · Default' : ''}
              </span>
              <button type="button" onClick={() => setSelected(project)}>
                Members
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void run(
                    () => api(`/projects/${project.id}`, 'PATCH', { is_open: !project.is_open }),
                    project.is_open ? 'Project closed to members only' : 'Project opened'
                  )
                }
              >
                {project.is_open ? 'Make members only' : 'Open to everyone'}
              </button>
              {!project.is_default && (
                <button
                  type="button"
                  disabled={busy || (project.item_count ?? 0) > 0}
                  title={
                    (project.item_count ?? 0) > 0 ? 'Move its items out first' : 'Delete project'
                  }
                  onClick={() =>
                    void run(() => api(`/projects/${project.id}`, 'DELETE'), 'Project deleted')
                  }
                >
                  Delete
                </button>
              )}
            </div>
          ))}
        </div>

        {selected && (
          <>
            <h2>Members of {selected.key}</h2>
            {selected.is_open && (
              <p className="muted">
                This project is open, so everyone can read it. Members matter once it is closed.
              </p>
            )}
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

        <h2>Move an item to a project</h2>
        <form className="admin-create-user" onSubmit={moveItem}>
          <input name="itemNumber" placeholder="Item number" required />
          <select name="projectId" required aria-label="Target project">
            <option value="">Choose a project</option>
            {projects.map((project) => (
              <option key={project.id} value={project.id}>
                {project.key} · {project.name}
              </option>
            ))}
          </select>
          <button disabled={busy}>Move item</button>
        </form>
      </div>
    </div>
  );
}
