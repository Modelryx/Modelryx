export type AttributeType = 'TEXT' | 'NUMBER' | 'INTEGER' | 'BOOLEAN' | 'ENUM';
export type StandardStatus = 'PREFERRED' | 'APPROVED' | 'RESTRICTED' | 'OBSOLETE';

export type ClassAttribute = {
  id: string;
  class_id: string;
  key: string;
  label: string;
  data_type: AttributeType;
  unit: string | null;
  allowed_values: string[];
  required: boolean;
  sort_order: number;
};

export type ClassRef = { id: string; code: string; name: string };

export type PartClass = {
  id: string;
  code: string;
  name: string;
  description: string | null;
  parent_id: string | null;
  path: ClassRef[];
  is_active: boolean;
  effectively_active: boolean;
  sort_order: number;
  item_count: number;
  attributes: ClassAttribute[];
  inherited_attributes: ClassAttribute[];
};

export type ItemClassification = {
  item_id: string;
  class_id: string | null;
  class_path: ClassRef[];
  attributes: ClassAttribute[];
  attribute_values: Record<string, string | number | boolean>;
  missing_required: string[];
  standard_status: StandardStatus | null;
  updated_at: string | null;
  /** What CAD systems call this part. Missing from older servers. */
  cad_names?: { cad_system: string; name: string }[];
  can_edit: boolean;
  can_set_status: boolean;
};

export const STANDARD_STATUS_LABELS: Record<StandardStatus, string> = {
  PREFERRED: 'Preferred',
  APPROVED: 'Approved',
  RESTRICTED: 'Restricted',
  OBSOLETE: 'Obsolete',
};

export const STANDARD_STATUS_HELP: Record<StandardStatus, string> = {
  PREFERRED: 'First choice for new designs',
  APPROVED: 'Allowed for new designs',
  RESTRICTED: 'Only with a reviewer’s agreement',
  OBSOLETE: 'Do not use in new designs',
};

export const ATTRIBUTE_TYPE_LABELS: Record<AttributeType, string> = {
  TEXT: 'Text',
  NUMBER: 'Number',
  INTEGER: 'Whole number',
  BOOLEAN: 'Yes / no',
  ENUM: 'List of values',
};

export const classPathLabel = (path: ClassRef[]) => path.map((entry) => entry.name).join(' › ');

export function formatAttributeValue(
  attribute: ClassAttribute,
  value: string | number | boolean | undefined
) {
  if (value === undefined || value === null || value === '') return '—';
  if (attribute.data_type === 'BOOLEAN') return value ? 'Yes' : 'No';
  return attribute.unit ? `${value} ${attribute.unit}` : String(value);
}

export type ClassificationSuggestion = {
  item_id: string;
  item_number: string;
  name: string;
  description: string | null;
  class_id: string | null;
  class_path: ClassRef[];
  confidence: 'high' | 'medium' | 'low' | null;
  values: { key: string; label: string; value: string | number | boolean; source: string }[];
  candidates: { class_id: string; class_path: ClassRef[]; score: number; reasons: string[] }[];
  method: 'rules' | 'model';
  model_status: 'used' | 'not_configured' | 'disabled' | 'unavailable' | 'skipped';
  reason: string;
};

export const CONFIDENCE_LABELS = { high: 'High', medium: 'Medium', low: 'Low' } as const;

/** One line on where a suggestion came from, for the person deciding whether to accept it. */
export function suggestionOrigin(suggestion: ClassificationSuggestion) {
  if (suggestion.method === 'model') return 'Suggested by the AI model from the rule candidates';
  if (suggestion.model_status === 'unavailable')
    return 'Suggested by rules (the AI model was unavailable)';
  return 'Suggested by rules';
}
