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
