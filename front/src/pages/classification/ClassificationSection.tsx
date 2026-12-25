import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react';
import { api } from '../../api';
import {
  CONFIDENCE_LABELS,
  STANDARD_STATUS_HELP,
  STANDARD_STATUS_LABELS,
  classPathLabel,
  formatAttributeValue,
  suggestionOrigin,
  type ClassAttribute,
  type ClassificationSuggestion,
  type ItemClassification,
  type PartClass,
  type StandardStatus,
} from './types';
import './classification.css';

type Draft = {
  classId: string;
  values: Record<string, string>;
  status: StandardStatus | '';
  /** Set while the class and values are the ones a suggestion filled in. */
  suggestion?: ClassificationSuggestion;
};

const toDraftValue = (value: unknown) =>
  value === undefined || value === null ? '' : String(value);

export function toPayloadValue(attribute: ClassAttribute, value: string) {
  if (!value.trim()) return null;
  if (attribute.data_type === 'BOOLEAN') return value === 'true';
  if (attribute.data_type === 'NUMBER' || attribute.data_type === 'INTEGER') {
    const number = Number(value);
    return Number.isFinite(number) ? number : value;
  }
  return value;
}

/** Effective attributes of a class: inherited first, then its own. */
export const classAttributes = (row: PartClass | undefined) =>
  row ? [...row.inherited_attributes, ...row.attributes] : [];

/**
 * The item's class, attribute values and standard status (part classification, C1).
 * Designers classify; reviewers or administrators set the standard status, and only they
 * change a part once it has one.
 */
export function ClassificationSection({ itemId }: { itemId: string }) {
  const [current, setCurrent] = useState<ItemClassification>();
  const [classes, setClasses] = useState<PartClass[]>([]);
  const [draft, setDraft] = useState<Draft>();
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [suggesting, setSuggesting] = useState(false);

  const load = useCallback(async () => {
    setError('');
    try {
      const [classification, tree] = await Promise.all([
        api<ItemClassification>(`/items/${encodeURIComponent(itemId)}/classification`),
        api<PartClass[]>('/classification/classes'),
      ]);
      setCurrent(classification);
      setClasses(tree);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load the classification');
    }
  }, [itemId]);
  useEffect(() => {
    void load();
  }, [load]);

  const byId = useMemo(() => new Map(classes.map((row) => [row.id, row])), [classes]);
  const draftClass = draft ? byId.get(draft.classId) : undefined;
  const draftAttributes =
    draft && draft.classId === current?.class_id && !draftClass
      ? current.attributes
      : classAttributes(draftClass);
  const choosable = classes.filter((row) => row.effectively_active || row.id === current?.class_id);

  if (!current) {
    return (
      <section className="classification-section" aria-label="Classification">
        <h2>Classification</h2>
        {error ? (
          <p className="error" role="alert">
            {error}
          </p>
        ) : (
          <p role="status">Loading classification…</p>
        )}
      </section>
    );
  }

  const canChange = current.can_edit || current.can_set_status;
  const startEdit = () => {
    setMessage('');
    setDraft({
      classId: current.class_id ?? '',
      values: Object.fromEntries(
        Object.entries(current.attribute_values).map(([key, value]) => [key, toDraftValue(value)])
      ),
      status: current.standard_status ?? '',
    });
  };

  /** Fill the form from a suggestion: its class, and its values over the empty fields. */
  const suggest = async () => {
    const base = draft ?? {
      classId: current.class_id ?? '',
      values: Object.fromEntries(
        Object.entries(current.attribute_values).map(([key, value]) => [key, toDraftValue(value)])
      ),
      status: current.standard_status ?? '',
    };
    setSuggesting(true);
    setError('');
    setMessage('');
    try {
      const suggestion = await api<ClassificationSuggestion>(
        `/items/${encodeURIComponent(itemId)}/classification/suggest`,
        'POST',
        { use_model: true }
      );
      if (!suggestion.class_id) {
        setDraft(base);
        setMessage('No class matches this item. Choose one from the list.');
        return;
      }
      const keep = suggestion.class_id === base.classId ? base.values : {};
      const values = { ...keep };
      for (const row of suggestion.values)
        if (!values[row.key]?.trim()) values[row.key] = toDraftValue(row.value);
      setDraft({ ...base, classId: suggestion.class_id, values, suggestion });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to suggest a classification');
    } finally {
      setSuggesting(false);
    }
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!draft?.classId) return;
    setBusy(true);
    setError('');
    try {
      const attribute_values = Object.fromEntries(
        draftAttributes.map((attribute) => [
          attribute.key,
          toPayloadValue(attribute, draft.values[attribute.key] ?? ''),
        ])
      );
      const body: Record<string, unknown> = { class_id: draft.classId, attribute_values };
      if (current.can_set_status) body.standard_status = draft.status || null;
      if (draft.suggestion && draft.suggestion.class_id === draft.classId)
        body.accepted_suggestion = draft.suggestion.method;
      const saved = await api<ItemClassification>(
        `/items/${encodeURIComponent(itemId)}/classification`,
        'PUT',
        body
      );
      setCurrent(saved);
      setDraft(undefined);
      setMessage('Classification saved.');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to save the classification');
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    setBusy(true);
    setError('');
    try {
      await api(`/items/${encodeURIComponent(itemId)}/classification`, 'DELETE');
      setDraft(undefined);
      setMessage('Classification removed.');
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to remove the classification');
    } finally {
      setBusy(false);
    }
  };

  const labelFor = (key: string) =>
    current.attributes.find((attribute) => attribute.key === key)?.label ?? key;

  return (
    <section className="classification-section" aria-label="Classification">
      <div className="classification-heading">
        <div>
          <h2>Classification</h2>
          <p>Class, class attributes and standard library status of this item.</p>
        </div>
        {!draft && canChange && (
          <div className="classification-actions">
            {current.can_edit && !current.class_id && (
              <button
                className="button secondary"
                type="button"
                disabled={suggesting}
                onClick={() => void suggest()}
              >
                {suggesting ? 'Suggesting…' : 'Suggest class'}
              </button>
            )}
            <button className="button secondary" type="button" onClick={startEdit}>
              {current.class_id ? 'Edit classification' : 'Classify item'}
            </button>
          </div>
        )}
      </div>
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!draft && !current.class_id && <p className="empty-panel">This item has no class yet.</p>}
      {!draft && current.class_id && (
        <>
          <p className="classification-path">
            <strong>{classPathLabel(current.class_path)}</strong>
            {current.standard_status && (
              <span
                className={`standard-status standard-status-${current.standard_status.toLowerCase()}`}
                title={STANDARD_STATUS_HELP[current.standard_status]}
              >
                {STANDARD_STATUS_LABELS[current.standard_status]}
              </span>
            )}
          </p>
          {current.attributes.length > 0 ? (
            <dl className="classification-values">
              {current.attributes.map((attribute) => (
                <div key={attribute.key}>
                  <dt>
                    {attribute.label}
                    {attribute.required && <span aria-label="required"> *</span>}
                  </dt>
                  <dd>
                    {formatAttributeValue(attribute, current.attribute_values[attribute.key])}
                  </dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="empty-panel">This class has no attributes.</p>
          )}
          {!!current.cad_names?.length && (
            <p className="muted">
              Name in CAD systems:{' '}
              {current.cad_names
                .map((row) => (row.cad_system ? `${row.name} (${row.cad_system})` : row.name))
                .join(', ')}
            </p>
          )}
          {current.missing_required.length > 0 && (
            <p className="classification-missing">
              Missing required: {current.missing_required.map(labelFor).join(', ')}
            </p>
          )}
        </>
      )}
      {draft && (
        <form className="classification-form" onSubmit={save}>
          {draft.suggestion && draft.suggestion.class_id === draft.classId && (
            <SuggestionNote suggestion={draft.suggestion} />
          )}
          <label>
            Class
            <select
              value={draft.classId}
              disabled={!current.can_edit}
              onChange={(event) => setDraft({ ...draft, classId: event.target.value })}
            >
              <option value="">Choose a class</option>
              {choosable.map((row) => (
                <option key={row.id} value={row.id}>
                  {'\u00a0\u00a0'.repeat(row.path.length - 1) + row.name} ({row.code})
                </option>
              ))}
            </select>
          </label>
          {draftAttributes.map((attribute) => (
            <AttributeInput
              key={attribute.key}
              attribute={attribute}
              value={draft.values[attribute.key] ?? ''}
              disabled={!current.can_edit}
              onChange={(value) =>
                setDraft({ ...draft, values: { ...draft.values, [attribute.key]: value } })
              }
            />
          ))}
          {current.can_set_status && (
            <label>
              Standard status
              <select
                value={draft.status}
                onChange={(event) =>
                  setDraft({ ...draft, status: event.target.value as StandardStatus | '' })
                }
              >
                <option value="">Not a standard part</option>
                {(Object.keys(STANDARD_STATUS_LABELS) as StandardStatus[]).map((value) => (
                  <option key={value} value={value}>
                    {STANDARD_STATUS_LABELS[value]}: {STANDARD_STATUS_HELP[value]}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="classification-actions">
            <button className="button primary" type="submit" disabled={busy || !draft.classId}>
              Save
            </button>
            {current.can_edit && (
              <button
                className="button secondary"
                type="button"
                disabled={busy || suggesting}
                onClick={() => void suggest()}
              >
                {suggesting ? 'Suggesting…' : 'Suggest'}
              </button>
            )}
            <button
              className="button secondary"
              type="button"
              disabled={busy}
              onClick={() => setDraft(undefined)}
            >
              Cancel
            </button>
            {current.class_id && current.can_edit && (
              <button
                className="button secondary"
                type="button"
                disabled={busy}
                onClick={() => void remove()}
              >
                Remove classification
              </button>
            )}
          </div>
        </form>
      )}
    </section>
  );
}

export function SuggestionNote({ suggestion }: { suggestion: ClassificationSuggestion }) {
  return (
    <div className="classification-suggestion" role="note">
      <p>
        <strong>{suggestionOrigin(suggestion)}</strong>
        {suggestion.confidence && (
          <span className={`suggestion-confidence suggestion-confidence-${suggestion.confidence}`}>
            {CONFIDENCE_LABELS[suggestion.confidence]} confidence
          </span>
        )}
      </p>
      {suggestion.reason && <p className="muted">{suggestion.reason}</p>}
      {suggestion.values.length > 0 && (
        <ul>
          {suggestion.values.map((row) => (
            <li key={row.key}>
              {row.label}: {String(row.value)} <span className="muted">({row.source})</span>
            </li>
          ))}
        </ul>
      )}
      <p className="muted">Check the class and values, then save to accept.</p>
    </div>
  );
}

function AttributeInput({
  attribute,
  value,
  disabled,
  onChange,
}: {
  attribute: ClassAttribute;
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const label = (
    <>
      {attribute.label}
      {attribute.unit ? ` (${attribute.unit})` : ''}
      {attribute.required && <span aria-label="required"> *</span>}
    </>
  );
  if (attribute.data_type === 'ENUM' || attribute.data_type === 'BOOLEAN') {
    const options =
      attribute.data_type === 'BOOLEAN'
        ? [
            ['true', 'Yes'],
            ['false', 'No'],
          ]
        : attribute.allowed_values.map((option) => [option, option]);
    return (
      <label>
        {label}
        <select
          value={value}
          disabled={disabled}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">Not set</option>
          {options.map(([option, text]) => (
            <option key={option} value={option}>
              {text}
            </option>
          ))}
        </select>
      </label>
    );
  }
  const numeric = attribute.data_type === 'NUMBER' || attribute.data_type === 'INTEGER';
  return (
    <label>
      {label}
      <input
        type={numeric ? 'number' : 'text'}
        step={attribute.data_type === 'INTEGER' ? 1 : 'any'}
        maxLength={numeric ? undefined : 500}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}
