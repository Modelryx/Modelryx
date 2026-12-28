/** Readable values for CAD edit plans and results. */
const FACT_LABELS: Record<string, string> = {
  volume_mm3: 'Volume (mm³)',
  surface_area_mm2: 'Surface area (mm²)',
  face_count: 'Faces',
  edge_count: 'Edges',
  solid_count: 'Solids',
  bounding_box_mm: 'Bounding box (mm)',
  material: 'Material',
};

export function factLabel(name: string): string {
  return FACT_LABELS[name] ?? name.replaceAll('_', ' ');
}

/** What an edit did to the drawing page that Modelryx made in the file. */
export type DrawingOutcome = {
  status: 'created' | 'redrawn' | 'kept' | 'removed';
  message?: string;
  not_dimensioned?: string[];
};

const DRAWING_TEXT: Record<DrawingOutcome['status'], string> = {
  created: 'This is a draft. Check it, and add what is missing in the CAD system.',
  redrawn: 'The drawing of this part was made again, so that it shows the change.',
  kept: 'The drawing was not made again. Check its hole numbers and depths.',
  removed: 'The drawing was removed, because it could not be made again.',
};

/** Whether the designer has to do something, and what to tell them. */
export function drawingNote(
  outcome: DrawingOutcome | undefined
): { text: string; warning: boolean } | null {
  if (!outcome || !(outcome.status in DRAWING_TEXT)) return null;
  const missing = outcome.not_dimensioned ?? [];
  return {
    text:
      (outcome.message ?? DRAWING_TEXT[outcome.status]) +
      (missing.length ? ` Without a dimension: ${missing.join('; ')}.` : ''),
    warning: outcome.status === 'kept' || outcome.status === 'removed',
  };
}

export function cadValue(value: unknown, unit?: string | null): string {
  if (value === null || value === undefined || value === '') return 'none';
  if (typeof value === 'number') {
    const text = value.toLocaleString(undefined, { maximumFractionDigits: 3 });
    return unit ? `${text} ${unit}` : text;
  }
  if (Array.isArray(value)) return value.map((entry) => cadValue(entry)).join(' × ');
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}
