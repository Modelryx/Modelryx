import { structureChains } from '../viewer/explode';
import type { ModelryxBomItem } from '../viewer';
import type { ClashPlace, ClashReport } from './clashFinder';

/**
 * The part that a shape belongs to. Bodies, meshes and features are pieces of their part, and joints
 * only repeat parts, so their shapes have none.
 */
export function clashComponents(items: ModelryxBomItem[]): (shape: string) => string | undefined {
  const chainOf = structureChains(items);
  return (shape) => {
    const chain = chainOf(shape);
    if (!chain.length) return shape;
    if (chain.some(({ nodeType }) => nodeType === 'joint')) return undefined;
    const part = [...chain]
      .reverse()
      .find(({ nodeType }) => nodeType === undefined || nodeType === 'part');
    // Without a part, the lowest item: a body can lie in an assembly directly.
    return (part ?? chain[chain.length - 1]).occurrenceId;
  };
}

/** What a part is called, and what it has in common with others of its kind. */
export interface PartName {
  kind: string;
  kindName: string;
  name: string;
  /** The item that the part belongs to, if the parts list says so. */
  item?: string;
}
export interface ClashRow {
  key: string;
  /** Missing if one of the two is not linked to an item. */
  items?: [string, string];
  names: [string, string];
  /** The thickest first. */
  places: ClashPlace[];
}

/** One row for each two kinds of parts, so that a hundred equal screws are not a hundred rows. */
export function clashRows(
  places: ClashPlace[],
  nameOf: (component: string) => PartName,
  thinnest: number
): ClashRow[] {
  const rows = new Map<string, ClashRow & { parts: [Set<string>, Set<string>] }>();
  [...places]
    .filter(({ thickness }) => thickness > thinnest)
    .sort((a, b) => b.thickness - a.thickness)
    .forEach((place) => {
      const both = place.components
        .map((component) => ({ component, ...nameOf(component) }))
        .sort(
          (a, b) =>
            a.kindName.localeCompare(b.kindName) ||
            a.kind.localeCompare(b.kind) ||
            a.name.localeCompare(b.name)
        );
      const key = both.map(({ kind }) => kind).join('\n');
      let row = rows.get(key);
      if (!row) {
        row = {
          key,
          ...(both[0].item && both[1].item && { items: [both[0].item, both[1].item] }),
          names: [both[0].kindName, both[1].kindName],
          places: [],
          parts: [new Set(), new Set()],
        };
        rows.set(key, row);
      }
      row.places.push(place);
      both.forEach(({ component }, i) => row.parts[i].add(component));
    });
  return [...rows.values()].map(({ parts, ...row }) => ({
    ...row,
    // A single part can be called by its own name.
    names: row.names.map((name, i) =>
      parts[i].size === 1 ? nameOf([...parts[i]][0]).name : name
    ) as [string, string],
  }));
}

/** The result of a check in a few sentences, without the rows that are left out as intended. */
export function clashSummary(
  rows: ClashRow[],
  intended: number,
  { open, failed }: Pick<ClashReport, 'open' | 'failed'>,
  thinnest: number
): string {
  const found = rows.reduce((sum, row) => sum + row.places.length, 0);
  const sentences = [`No ${intended ? 'other ' : ''}overlaps thicker than ${thinnest} mm found.`];
  if (found) {
    const [{ names, places }] = rows;
    const thickest = `${names.join(' and ')}, ${millimeters(places[0].thickness)}`;
    sentences[0] =
      found === 1
        ? `1 overlap found: ${thickest}.`
        : `${found.toLocaleString()} overlaps found. The thickest: ${thickest}.`;
  }
  if (intended)
    sentences.push(`${intended} intended ${intended === 1 ? 'pair was' : 'pairs were'} left out.`);
  // Without this, "none found" would promise too much.
  if (open.length || failed) sentences.push('Some parts could not be checked, see the list.');
  return sentences.join(' ');
}

/** The text to start a note about an overlap with. */
export const clashText = (names: string[], { thickness }: ClashPlace) =>
  `${names.join(' and ')} overlap by ${millimeters(thickness)}.`;

/** Bolt-1 and Bolt-2 are two of a kind. */
export const kindOfName = (name: string) => name.replace(/[\s_.:-]*\d+$/, '') || name;

export function millimeters(value: number): string {
  const digits = value < 1 ? 2 : value < 10 ? 1 : 0;
  const options = { minimumFractionDigits: digits, maximumFractionDigits: digits };
  return `${value.toLocaleString(undefined, options)} mm`;
}
