import type { ColorShape } from '../viewer';

/** What a 3D model can be colored by. The server checks the same names in saved views. */
export type ColorBy = 'material' | 'class' | 'standard' | 'release';

export interface PartData {
  item_id: string;
  item_number: string;
  item_name: string;
  item_type: string;
  revision_id: string;
  revision_code: string;
  material: string | null;
  class_path: { code: string; name: string }[];
  standard_status: string | null;
  release_state: string;
}
/** The answer of `GET /revisions/{id}/preview/part-data`. */
export interface PreviewPartData {
  parts: PartData[];
  links: { preview_id: string; by_name: boolean; revision_id: string }[];
  unlinked: number;
  whole: string | null;
}

export interface ColorGroup {
  key: string;
  label: string;
  color: string;
  /** Shapes in the viewer that get this color. */
  shapes: string[];
  /** Components, of which one can have several shapes. */
  count: number;
}

export const colorChoices: [ColorBy, string][] = [
  ['material', 'Material'],
  ['class', 'Class'],
  ['standard', 'Standard status'],
  ['release', 'Release state'],
];

/**
 * In this order neighbors differ the most, also for color-blind people. There is no larger set
 * that everyone can tell apart, so what comes after is "Other".
 */
export const PALETTE = [
  '#257de0',
  '#f47230',
  '#00b894',
  '#f2a600',
  '#ee7fac',
  '#008a17',
  '#6a4ce2',
  '#ec4647',
];
const OTHER = '#7d8796';
const EMPTY = '#cfd4db';
const UNLINKED = '#a9b1bd';

/** States have the same color in every model. */
const STATES: Partial<Record<ColorBy, [string, string, string][]>> = {
  standard: [
    ['PREFERRED', 'Preferred', '#00a37a'],
    ['APPROVED', 'Approved', '#1f5fc4'],
    ['RESTRICTED', 'Restricted', '#f2a600'],
    ['OBSOLETE', 'Obsolete', '#d8333a'],
  ],
  release: [
    ['WORKING', 'Working', '#f2a600'],
    ['IN_APPROVAL', 'In approval', '#b48cf5'],
    ['APPROVED', 'Approved', '#1f5fc4'],
    ['RELEASED', 'Released', '#00a37a'],
    ['SUPERSEDED', 'Superseded', '#5c4033'],
    ['OBSOLETE', 'Obsolete', '#d8333a'],
  ],
};
const EMPTY_LABELS: Record<ColorBy, string> = {
  material: 'No material',
  class: 'No class',
  standard: 'No standard status',
  release: 'No release state',
};

/** Not materials: CAD systems write these when none is assigned. */
const PLACEHOLDER = /^(by ?layer|by ?block|global|default)$/i;

type Entry = {
  shape: string;
  component: string;
  linked: boolean;
  values: { key: string; label: string }[];
};

/** Sorts the shapes of a model into groups with a color each. Groups without a value come last. */
export function groupShapes(
  shapes: ColorShape[],
  data: PreviewPartData | undefined,
  by: ColorBy
): ColorGroup[] {
  const parts = new Map(data?.parts.map((part) => [part.revision_id, part]));
  const links = new Map(data?.links.map((link) => [link.preview_id, link.revision_id]));
  const entries = shapes.map((shape): Entry => {
    // The closest linked component above the shape, or the part that is the whole model.
    const component = [...shape.path].reverse().find((id) => links.has(id));
    const revision = component === undefined ? data?.whole : links.get(component);
    const part = revision ? parts.get(revision) : undefined;
    return {
      shape: shape.id,
      component: component ?? shape.id,
      linked: !!part,
      values: valuesOf(by, shape, part),
    };
  });

  const groups = new Map<string, { label: string; entries: Entry[] }>();
  const empty: Entry[] = [];
  const unlinked: Entry[] = [];
  const depth = by === 'class' ? classDepth(entries) : 0;
  entries.forEach((entry) => {
    const value = entry.values[Math.min(depth, entry.values.length - 1)];
    if (!value) {
      (entry.linked ? empty : unlinked).push(entry);
      return;
    }
    const group = groups.get(value.key);
    if (group) group.entries.push(entry);
    else groups.set(value.key, { label: value.label, entries: [entry] });
  });

  const group = (key: string, label: string, color: string, members: Entry[]): ColorGroup => ({
    key,
    label,
    color,
    shapes: members.map(({ shape }) => shape),
    count: new Set(members.map(({ component }) => component)).size,
  });
  const states = STATES[by];
  const result: ColorGroup[] = [];
  if (states)
    states.forEach(([key, label, color]) => {
      const found = groups.get(key);
      if (found) result.push(group(key, label, color, found.entries));
    });
  else {
    const sorted = [...groups]
      .map(([key, value]) => group(key, value.label, '', value.entries))
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
    // One more value than colors would make an "Other" with a single member.
    const colored = sorted.length > PALETTE.length ? PALETTE.length - 1 : sorted.length;
    sorted.slice(0, colored).forEach((entry, i) => result.push({ ...entry, color: PALETTE[i] }));
    const rest = new Set(sorted.slice(colored).map(({ key }) => key));
    if (rest.size)
      result.push(
        group(
          'other',
          `Other (${rest.size} ${by === 'class' ? 'classes' : 'materials'})`,
          OTHER,
          [...rest].flatMap((key) => groups.get(key)!.entries)
        )
      );
  }
  if (empty.length) result.push(group('empty', EMPTY_LABELS[by], EMPTY, empty));
  if (unlinked.length) result.push(group('unlinked', 'Not linked to an item', UNLINKED, unlinked));
  return result;
}

/** Groups that say something, unlike "No material". */
export const hasValues = (groups: ColorGroup[]) =>
  groups.some(({ key }) => key !== 'empty' && key !== 'unlinked');

function valuesOf(by: ColorBy, shape: ColorShape, part: PartData | undefined): Entry['values'] {
  switch (by) {
    case 'material': {
      // The CAD file knows the single body; the item only the part as a whole.
      const own = shape.material?.trim();
      const material =
        own && !PLACEHOLDER.test(own)
          ? own
          : part?.item_type === 'ASSEMBLY'
            ? undefined
            : part?.material?.trim();
      return material ? [{ key: material.toLowerCase(), label: material }] : [];
    }
    case 'class':
      return (part?.class_path ?? []).map(({ code, name }) => ({ key: code, label: name }));
    case 'standard':
      return part?.standard_status
        ? [{ key: part.standard_status, label: part.standard_status }]
        : [];
    case 'release':
      return part ? [{ key: part.release_state, label: part.release_state }] : [];
  }
}

/** The lowest level of the class tree at which there are no more classes than colors. */
function classDepth(entries: Entry[]): number {
  const deepest = Math.max(0, ...entries.map(({ values }) => values.length - 1));
  for (let depth = deepest; depth > 0; depth -= 1) {
    const keys = new Set(
      entries.map(({ values }) => values[Math.min(depth, values.length - 1)]?.key)
    );
    keys.delete(undefined as never);
    if (keys.size <= PALETTE.length) return depth;
  }
  return 0;
}
