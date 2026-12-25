import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../../api';
import { PageHeader } from '../../components/PageHeader';
import {
  STANDARD_STATUS_HELP,
  STANDARD_STATUS_LABELS,
  classPathLabel,
  formatAttributeValue,
  type ClassAttribute,
  type ClassRef,
  type PartClass,
  type StandardStatus,
} from './types';
import './classification.css';

export type LibraryItem = {
  item_id: string;
  item_number: string;
  name: string;
  description: string | null;
  revision_id: string | null;
  revision_code: string | null;
  class_id: string;
  class_path: ClassRef[];
  standard_status: StandardStatus | null;
  attribute_values: Record<string, string | number | boolean>;
};

export type LibraryResponse = {
  items: LibraryItem[];
  total: number;
  attributes: ClassAttribute[];
  facets: Record<string, { counts?: Record<string, number>; min?: number; max?: number }>;
  applied: string[];
};

/** One attribute's filter as typed: a value, or a number range. */
type FilterDraft = { value?: string; min?: string; max?: string };

const PAGE_SIZE = 50;
const STATUSES = Object.keys(STANDARD_STATUS_LABELS) as StandardStatus[];

export function libraryFilters(attributes: ClassAttribute[], drafts: Record<string, FilterDraft>) {
  const filters: Record<string, unknown>[] = [];
  for (const attribute of attributes) {
    const draft = drafts[attribute.key];
    if (!draft) continue;
    if (attribute.data_type === 'NUMBER' || attribute.data_type === 'INTEGER') {
      const min = draft.min?.trim() ? Number(draft.min) : undefined;
      const max = draft.max?.trim() ? Number(draft.max) : undefined;
      if (min === undefined && max === undefined) continue;
      filters.push({
        key: attribute.key,
        ...(min !== undefined && { min }),
        ...(max !== undefined && { max }),
      });
    } else if (draft.value?.trim()) {
      if (attribute.data_type === 'BOOLEAN')
        filters.push({ key: attribute.key, equals: draft.value === 'true' });
      else if (attribute.data_type === 'TEXT')
        filters.push({ key: attribute.key, contains: draft.value.trim() });
      else filters.push({ key: attribute.key, equals: draft.value });
    }
  }
  return filters;
}

/**
 * Standard Components library (C2): browse the class tree and find classified parts by
 * attribute values. Preferred parts come first and obsolete ones last.
 */
export function StandardComponents({
  canClassify = false,
  canSetStatus = false,
}: {
  canClassify?: boolean;
  canSetStatus?: boolean;
}) {
  const [classes, setClasses] = useState<PartClass[]>([]);
  const [classId, setClassId] = useState('');
  const [drafts, setDrafts] = useState<Record<string, FilterDraft>>({});
  const [statuses, setStatuses] = useState<StandardStatus[]>([]);
  const [includeAll, setIncludeAll] = useState(false);
  const [text, setText] = useState('');
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<LibraryResponse>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [chosen, setChosen] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');

  useEffect(() => {
    api<PartClass[]>('/classification/classes')
      .then(setClasses)
      .catch((reason) =>
        setError(reason instanceof Error ? reason.message : 'Unable to load classes')
      );
  }, []);

  const selected = classes.find((row) => row.id === classId);
  const attributes = useMemo(
    () => (selected ? [...selected.inherited_attributes, ...selected.attributes] : []),
    [selected]
  );

  const search = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      setResult(
        await api<LibraryResponse>('/classification/library/search', 'POST', {
          class_id: classId || null,
          filters: classId ? libraryFilters(attributes, drafts) : [],
          standard_statuses: statuses.length ? statuses : null,
          standard_only: !includeAll,
          text: text.trim() || null,
          limit: PAGE_SIZE,
          offset,
        })
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to search the library');
    } finally {
      setLoading(false);
    }
  }, [classId, attributes, drafts, statuses, includeAll, text, offset]);

  // Search as filters change; typing is debounced so each keystroke is not a request.
  useEffect(() => {
    const timer = window.setTimeout(() => void search(), 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const chooseClass = (id: string) => {
    setClassId(id === classId ? '' : id);
    setDrafts({});
    setOffset(0);
  };
  const setDraft = (key: string, change: FilterDraft) => {
    setDrafts((current) => ({ ...current, [key]: { ...current[key], ...change } }));
    setOffset(0);
  };
  const columns = result?.attributes ?? [];
  // Only what is on the screen, so that nobody changes a part that a filter has hidden.
  const marked = result?.items.filter((row) => chosen.includes(row.item_id)) ?? [];
  const setStatus = async (status: StandardStatus) => {
    setSaving(true);
    setMessage('');
    const failed: string[] = [];
    for (const row of marked) {
      try {
        await api(`/items/${encodeURIComponent(row.item_id)}/classification`, 'PUT', {
          class_id: row.class_id,
          attribute_values: row.attribute_values,
          standard_status: status,
        });
      } catch (reason) {
        failed.push(`${row.item_number}: ${reason instanceof Error ? reason.message : 'failed'}`);
      }
    }
    setChosen([]);
    await search();
    setSaving(false);
    const label = STANDARD_STATUS_LABELS[status].toLowerCase();
    setMessage(`${marked.length - failed.length} part(s) set to ${label}.`);
    if (failed.length) setError(failed.join(' · '));
  };

  return (
    <div className="standard-components">
      <PageHeader
        title="Standard components"
        description="Classified parts to reuse. Preferred parts are listed first and obsolete ones last."
        actions={
          canClassify && (
            <>
              <Link className="button secondary" to="/standard-parts/import">
                Import parts
              </Link>
              <Link className="button secondary" to="/standard-parts/review">
                Classify items
              </Link>
            </>
          )
        }
      />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="standard-components-layout">
        <aside className="classification-tree" aria-label="Classes">
          <h2>Classes</h2>
          {classes.length === 0 && (
            <p className="muted">
              No classes yet. An administrator adds them under Administration.
            </p>
          )}
          <ul>
            {classes.map((row) => (
              <li key={row.id} style={{ paddingInlineStart: `${(row.path.length - 1) * 1.1}rem` }}>
                <button
                  type="button"
                  className="classification-tree-node"
                  aria-pressed={row.id === classId}
                  onClick={() => chooseClass(row.id)}
                >
                  {row.name}
                  {!row.effectively_active && <span className="muted"> (retired)</span>}
                </button>
              </li>
            ))}
          </ul>
        </aside>
        <section className="standard-components-main">
          <div className="standard-components-filters">
            <label>
              Search
              <input
                type="search"
                value={text}
                placeholder="Part number, name or description"
                onChange={(event) => {
                  setText(event.target.value);
                  setOffset(0);
                }}
              />
            </label>
            <fieldset>
              <legend>Status</legend>
              {STATUSES.map((status) => (
                <label key={status} className="checkbox" title={STANDARD_STATUS_HELP[status]}>
                  <input
                    type="checkbox"
                    checked={statuses.includes(status)}
                    onChange={(event) => {
                      setStatuses((current) =>
                        event.target.checked
                          ? [...current, status]
                          : current.filter((value) => value !== status)
                      );
                      setOffset(0);
                    }}
                  />
                  {STANDARD_STATUS_LABELS[status]}
                </label>
              ))}
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={includeAll}
                  disabled={statuses.length > 0}
                  onChange={(event) => {
                    setIncludeAll(event.target.checked);
                    setOffset(0);
                  }}
                />
                Include parts without a status
              </label>
            </fieldset>
            {attributes.map((attribute) => (
              <AttributeFilterInput
                key={attribute.key}
                attribute={attribute}
                draft={drafts[attribute.key] ?? {}}
                facet={result?.facets[attribute.key]}
                onChange={(change) => setDraft(attribute.key, change)}
              />
            ))}
          </div>
          {result && (
            <p className="muted" role="status">
              {loading ? 'Searching… ' : ''}
              {result.total} part(s)
              {result.applied.length > 0 && ` · ${result.applied.join(' · ')}`}
            </p>
          )}
          {result && result.items.length === 0 && !loading && (
            <p className="empty-panel">No parts match these filters.</p>
          )}
          {message && <p role="status">{message}</p>}
          {canSetStatus && marked.length > 0 && (
            <div className="classification-actions" role="group" aria-label="Set status">
              <span>{marked.length} selected. Set status:</span>
              {STATUSES.map((status) => (
                <button
                  key={status}
                  type="button"
                  className="button secondary"
                  title={STANDARD_STATUS_HELP[status]}
                  disabled={saving}
                  onClick={() => void setStatus(status)}
                >
                  {STANDARD_STATUS_LABELS[status]}
                </button>
              ))}
            </div>
          )}
          {result && result.items.length > 0 && (
            <div className="standard-components-table-wrap">
              <table className="classification-attributes standard-components-table">
                <thead>
                  <tr>
                    {canSetStatus && (
                      <th>
                        <input
                          type="checkbox"
                          aria-label="Select all parts on this page"
                          disabled={saving}
                          checked={marked.length === result.items.length}
                          onChange={(event) =>
                            setChosen(
                              event.target.checked ? result.items.map((row) => row.item_id) : []
                            )
                          }
                        />
                      </th>
                    )}
                    <th>Part</th>
                    <th>Name</th>
                    <th>Status</th>
                    {!classId && <th>Class</th>}
                    {columns.map((attribute) => (
                      <th key={attribute.key}>
                        {attribute.label}
                        {attribute.unit ? ` (${attribute.unit})` : ''}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.items.map((row) => (
                    <tr key={row.item_id}>
                      {canSetStatus && (
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Select ${row.item_number}`}
                            disabled={saving}
                            checked={chosen.includes(row.item_id)}
                            onChange={(event) =>
                              setChosen((current) =>
                                event.target.checked
                                  ? [...current, row.item_id]
                                  : current.filter((id) => id !== row.item_id)
                              )
                            }
                          />
                        </td>
                      )}
                      <td>
                        <Link
                          to={
                            row.revision_id
                              ? `/items/${row.item_id}/revisions/${row.revision_id}`
                              : `/items/${row.item_id}`
                          }
                        >
                          {row.item_number}
                        </Link>
                        {row.revision_code && <span className="muted"> {row.revision_code}</span>}
                        {!row.revision_id && <span className="muted"> no CAD file</span>}
                      </td>
                      <td>{row.name}</td>
                      <td>
                        {row.standard_status ? (
                          <span
                            className={`standard-status standard-status-${row.standard_status.toLowerCase()}`}
                          >
                            {STANDARD_STATUS_LABELS[row.standard_status]}
                          </span>
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      {!classId && <td>{classPathLabel(row.class_path)}</td>}
                      {columns.map((attribute) => (
                        <td key={attribute.key}>
                          {formatAttributeValue(
                            { ...attribute, unit: null },
                            row.attribute_values[attribute.key]
                          )}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {result && result.total > PAGE_SIZE && (
            <div className="classification-actions">
              <button
                className="button secondary"
                type="button"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              >
                Previous
              </button>
              <button
                className="button secondary"
                type="button"
                disabled={offset + PAGE_SIZE >= result.total}
                onClick={() => setOffset(offset + PAGE_SIZE)}
              >
                Next
              </button>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function AttributeFilterInput({
  attribute,
  draft,
  facet,
  onChange,
}: {
  attribute: ClassAttribute;
  draft: FilterDraft;
  facet?: { counts?: Record<string, number>; min?: number; max?: number };
  onChange: (change: FilterDraft) => void;
}) {
  const unit = attribute.unit ? ` (${attribute.unit})` : '';
  if (attribute.data_type === 'NUMBER' || attribute.data_type === 'INTEGER') {
    return (
      <fieldset className="standard-components-range">
        <legend>
          {attribute.label}
          {unit}
        </legend>
        <input
          type="number"
          aria-label={`${attribute.label} from`}
          placeholder={facet?.min !== undefined ? `from ${facet.min}` : 'from'}
          value={draft.min ?? ''}
          onChange={(event) => onChange({ min: event.target.value })}
        />
        <input
          type="number"
          aria-label={`${attribute.label} to`}
          placeholder={facet?.max !== undefined ? `to ${facet.max}` : 'to'}
          value={draft.max ?? ''}
          onChange={(event) => onChange({ max: event.target.value })}
        />
      </fieldset>
    );
  }
  if (attribute.data_type === 'ENUM' || attribute.data_type === 'BOOLEAN') {
    const options =
      attribute.data_type === 'BOOLEAN'
        ? [
            ['true', 'Yes'],
            ['false', 'No'],
          ]
        : attribute.allowed_values.map((value) => [value, value]);
    return (
      <label>
        {attribute.label}
        <select
          value={draft.value ?? ''}
          onChange={(event) => onChange({ value: event.target.value })}
        >
          <option value="">Any</option>
          {options.map(([value, text]) => (
            <option key={value} value={value}>
              {text}
              {facet?.counts ? ` (${facet.counts[value] ?? 0})` : ''}
            </option>
          ))}
        </select>
      </label>
    );
  }
  return (
    <label>
      {attribute.label}
      <input
        value={draft.value ?? ''}
        placeholder="contains"
        onChange={(event) => onChange({ value: event.target.value })}
      />
    </label>
  );
}
