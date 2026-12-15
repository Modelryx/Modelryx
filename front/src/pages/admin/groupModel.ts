import type { Role, UserGroup } from './types';

const ROLE_LABELS: Record<Role, string> = {
  reader: 'Reader',
  designer: 'Designer',
  reviewer: 'Reviewer',
  administrator: 'Administrator',
};

export const ROLE_HELP: Record<Role, string> = {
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

export function descendantIds(groups: UserGroup[], rootId: string): Set<string> {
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

export function projectAccess(groups: UserGroup[], linked: Set<string>, direct: string[]) {
  const sources = new Map<string, Set<string>>();
  const add = (id: string, label: string) => {
    const paths = sources.get(id) ?? new Set<string>();
    paths.add(label);
    sources.set(id, paths);
  };
  for (const id of direct) add(id, 'Direct');
  const covered = new Set<string>();
  for (const id of linked) for (const child of descendantIds(groups, id)) covered.add(child);
  for (const group of groups) {
    if (!group.is_active || !covered.has(group.id)) continue;
    const path = groupPath(groups, group);
    for (const member of group.members) add(member.user_id, path);
  }
  return sources;
}
