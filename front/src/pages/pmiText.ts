import type { AnnotationView } from '../viewer';

/** One dimension, tolerance, datum or note, as in the list `pmi` of PartMetadata. */
export interface PmiAnnotation {
  stable_id: string;
  type: 'DIMENSION' | 'GDT' | 'DATUM' | 'NOTE' | 'OTHER';
  subtype?: string;
  name?: string;
  text?: string;
  value?: number;
  unit?: string;
  decimals?: number;
  /** Deviations with their signs: +0.05 and +0.02, or 0 and -0.2. */
  lower?: number;
  upper?: number;
  minimum?: number;
  maximum?: number;
  fit?: string;
  basic?: boolean;
  reference?: boolean;
  zone?: 'diameter' | 'spherical';
  modifiers?: string[];
  datums?: { label: string; modifiers?: string[] }[];
  projected?: number;
  unequal?: number;
  per?: number;
  count?: number;
  picture?: string;
  hidden?: boolean;
}

/** A view that the CAD system saved for its annotations, as in the list `pmi_views` of PartMetadata. */
export interface PmiView extends AnnotationView {
  stable_id: string;
  /** Unique in its version of the file. */
  name: string;
  /** The `stable_id` of what it shows. */
  annotations: string[];
}

export const PMI_GROUPS: [PmiAnnotation['type'], string][] = [
  ['DIMENSION', 'Dimensions'],
  ['GDT', 'Geometric tolerances'],
  ['DATUM', 'Datums'],
  ['NOTE', 'Notes'],
  ['OTHER', 'Other symbols'],
];

const PREFIXES: Record<string, string> = {
  diameter: 'Ø ',
  radius: 'R ',
  spherical_diameter: 'SØ ',
  spherical_radius: 'SR ',
};
const NAMES: Record<string, string> = {
  line_profile: 'Profile of a line',
  surface_profile: 'Profile of a surface',
  geometric: 'Tolerance',
};
const LETTERS: Record<string, string> = {
  maximum_material_requirement: 'Ⓜ',
  maximum_material_condition: 'Ⓜ',
  least_material_requirement: 'Ⓛ',
  least_material_condition: 'Ⓛ',
  reciprocity_requirement: 'Ⓡ',
  free_state: 'Ⓕ',
  tangent_plane: 'Ⓣ',
};
const words = (value: string) => value.replace(/_/g, ' ');
const capital = (value: string) => value.charAt(0).toUpperCase() + value.slice(1);
/** A minus sign that is as wide as a plus. */
const minus = (value: string) => value.replace('-', '−');

/** `toFixed` makes 0.237 of 0.2375, because a computer stores slightly less than that. */
const rounded = (value: number, places: number) =>
  (Math.round((Math.abs(value) + 1e-12) * 10 ** places) / 10 ** places).toFixed(places);

/**
 * A number with the decimals of the file. A CAD system can write 0.00197 with two decimals, so a
 * number gets more of them until it is right within 2%.
 */
export function pmiNumber(value: number, decimals?: number): string {
  if (decimals === undefined) return minus(String(Number(value.toPrecision(6))));
  let places = decimals;
  const size = Math.abs(value);
  while (places < 8 && Math.abs(Number(rounded(size, places)) - size) > size * 0.02) places += 1;
  return (value < 0 ? '−' : '') + rounded(size, places);
}

const signed = (value: number, decimals?: number) =>
  value ? (value > 0 ? '+' : '') + pmiNumber(value, decimals) : '0';

function modifierText({
  modifiers = [],
  projected,
  unequal,
  per,
  decimals,
}: PmiAnnotation): string {
  return [
    ...(per === undefined ? [] : [`/ ${pmiNumber(per, decimals)}`]),
    ...modifiers.filter((name) => name !== 'projected').map((name) => LETTERS[name] ?? words(name)),
    ...(projected === undefined ? [] : [`Ⓟ ${pmiNumber(projected, decimals)}`]),
    ...(unequal === undefined ? [] : [`Ⓤ ${pmiNumber(unequal, decimals)}`]),
  ].join(' ');
}

function dimensionText(entry: PmiAnnotation): string {
  const { subtype = '', value, unit, decimals, lower, upper, minimum, maximum, fit } = entry;
  const degrees = unit === 'deg' ? '°' : '';
  const size = (number: number) => pmiNumber(number, decimals) + degrees;
  const range =
    minimum !== undefined && maximum !== undefined
      ? `${size(minimum)} – ${size(maximum)}`
      : maximum !== undefined
        ? `max. ${size(maximum)}`
        : minimum !== undefined
          ? `min. ${size(minimum)}`
          : '';
  const limits =
    lower === undefined || upper === undefined
      ? ''
      : upper && lower === -upper
        ? `±${size(upper)}`
        : `${signed(upper, decimals)}${degrees} / ${signed(lower, decimals)}${degrees}`;
  const parts = [
    value === undefined ? range : size(value),
    fit,
    limits,
    value !== undefined && range && `(${range})`,
    degrees ? '' : unit,
  ];
  const text = (PREFIXES[subtype] ?? '') + parts.filter(Boolean).join(' ');
  const all = [entry.reference ? `(${text})` : text, modifierText(entry)].filter(Boolean).join(' ');
  return entry.count ? `${entry.count} × ${all}` : all;
}

export interface PmiText {
  /** What kind of tolerance or symbol it is. */
  kind?: string;
  text: string;
  /** The letters of the datums that a tolerance refers to. */
  datums: string[];
}

export function pmiText(entry: PmiAnnotation): PmiText {
  const { type, subtype = '', text = '', name = '' } = entry;
  const kind = NAMES[subtype] ?? capital(words(subtype));
  if (type === 'DIMENSION') return { text: dimensionText(entry), datums: [] };
  if (type === 'GDT') {
    const zone = entry.zone === 'diameter' ? 'Ø ' : entry.zone === 'spherical' ? 'SØ ' : '';
    const size = entry.value === undefined ? '' : pmiNumber(entry.value, entry.decimals);
    return {
      kind: entry.count ? `${entry.count} × ${kind}` : kind,
      text: [zone + size, entry.unit, modifierText(entry)].filter(Boolean).join(' '),
      datums: (entry.datums ?? []).map(({ label, modifiers = [] }) =>
        [label, ...modifiers.map((modifier) => LETTERS[modifier] ?? words(modifier))].join(' ')
      ),
    };
  }
  if (type === 'DATUM')
    return { text: `${subtype === 'target' ? 'Datum target' : 'Datum'} ${text}`, datums: [] };
  if (type === 'NOTE') return { text, datums: [] };
  return { text: name || 'Symbol', datums: [] };
}

/** Everything in one line, to search in and to write on the model. */
export function pmiLine(entry: PmiAnnotation): string {
  const { kind, text, datums } = pmiText(entry);
  return [kind, text, ...datums].filter(Boolean).join(' ');
}

/** For a saved picture on a version whose file has no such view. */
export const missingCadViewText = (name: string) =>
  `The CAD file of this version has no view “${name}”, so its choice of dimensions and tolerances is not used.`;
