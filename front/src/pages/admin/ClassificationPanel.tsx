import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '../../api';
import {
  ATTRIBUTE_TYPE_LABELS,
  classPathLabel,
  type AttributeType,
  type ClassAttribute,
  type PartClass,
} from '../classification/types';
import '../classification/classification.css';

const splitValues = (text: string) =>
  text
    .split(/[\n,]/)
    .map((value) => value.trim())
    .filter(Boolean);

/**
 * Part classification admin (C1): the class tree and each class's attributes.
 * Subclasses inherit every attribute of their parents.
 */
export function ClassificationPanel() {
  const [classes, setClasses] = useState<PartClass[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      setClasses(await api<PartClass[]>('/classification/classes'));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load classes');
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const selected = classes.find((row) => row.id === selectedId);

  async function run(action: () => Promise<unknown>, done: string) {
    setError('');
    setMessage('');
    try {
      await action();
      setMessage(done);
      await load();
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update classes');
      return false;
    }
  }

  /** Add the ISO/DIN starter classes that are missing; existing classes stay as they are. */
  async function loadStarter() {
    setError('');
    setMessage('');
    try {
      const result = await api<{ created_classes: string[]; created_attributes: number }>(
        '/classification/starter-tree',
        'POST'
      );
      setMessage(
        result.created_classes.length
          ? `Added ${result.created_classes.length} starter classes with ${result.created_attributes} attributes. Existing classes were kept as they were.`
          : 'Every starter class is already in the tree.'
      );
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to add the starter classes');
    }
  }

  return (
    <section className="classification-admin">
      <h2>Part classification</h2>
      <p>
        Classes group parts such as fasteners or bearings. Each class has typed attributes, and
        subclasses inherit their parents’ attributes. Designers pick a class on the item’s
        Properties tab.
      </p>
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="classification-admin-layout">
        <div className="classification-tree">
          <h3>Classes</h3>
          {loading && <p role="status">Loading classes…</p>}
          {!loading && classes.length === 0 && (
            <p>No classes yet. Add the first one below, or start from the ISO/DIN classes.</p>
          )}
          <ul aria-label="Class tree">
            {classes.map((row) => (
              <li key={row.id} style={{ paddingInlineStart: `${(row.path.length - 1) * 1.1}rem` }}>
                <button
                  type="button"
                  className="classification-tree-node"
                  aria-pressed={row.id === selectedId}
                  onClick={() => setSelectedId(row.id)}
                >
                  {row.name} <code>{row.code}</code>
                  {!row.effectively_active && <span className="muted"> (retired)</span>}
                  <span className="muted"> · {row.item_count}</span>
                </button>
              </li>
            ))}
          </ul>
          <button
            className="button secondary"
            type="button"
            title="Fasteners, bearings, keys and seals to ISO and DIN, with their attributes. Existing classes are kept."
            onClick={() => void loadStarter()}
          >
            Add ISO/DIN starter classes
          </button>
          <NewClassForm
            parent={selected}
            onCreate={(body) =>
              run(() => api('/classification/classes', 'POST', body), `Added ${body.name}.`)
            }
          />
        </div>
        <div className="classification-detail">
          {selected ? (
            <ClassDetail
              key={selected.id}
              row={selected}
              run={run}
              onDeleted={() => setSelectedId('')}
            />
          ) : (
            <p>Select a class to see and change its attributes.</p>
          )}
        </div>
      </div>
    </section>
  );
}

function NewClassForm({
  parent,
  onCreate,
}: {
  parent?: PartClass;
  onCreate: (body: { code: string; name: string; parent_id: string | null }) => Promise<boolean>;
}) {
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [under, setUnder] = useState(true);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const ok = await onCreate({
      code,
      name,
      parent_id: parent && under ? parent.id : null,
    });
    if (ok) {
      setCode('');
      setName('');
    }
  };
  return (
    <form className="classification-new-class" onSubmit={submit}>
      <h4>New class</h4>
      <label>
        Code
        <input
          value={code}
          maxLength={64}
          placeholder="FASTENER.SCREW"
          onChange={(event) => setCode(event.target.value)}
        />
      </label>
      <label>
        Name
        <input value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />
      </label>
      {parent && (
        <label className="checkbox">
          <input
            type="checkbox"
            checked={under}
            onChange={(event) => setUnder(event.target.checked)}
          />
          Under {parent.name}
        </label>
      )}
      <button className="button primary" type="submit" disabled={!code.trim() || !name.trim()}>
        Add class
      </button>
    </form>
  );
}

function ClassDetail({
  row,
  run,
  onDeleted,
}: {
  row: PartClass;
  run: (action: () => Promise<unknown>, done: string) => Promise<boolean>;
  onDeleted: () => void;
}) {
  const [name, setName] = useState(row.name);
  const [description, setDescription] = useState(row.description ?? '');
  const path = `/classification/classes/${encodeURIComponent(row.id)}`;
  const saveDetails = (event: FormEvent) => {
    event.preventDefault();
    void run(() => api(path, 'PATCH', { name, description }), `Saved ${name}.`);
  };
  return (
    <>
      <h3>{classPathLabel(row.path)}</h3>
      <p className="muted">
        Code {row.code} · {row.item_count} item(s) · {row.is_active ? 'Active' : 'Retired'}
        {row.is_active && !row.effectively_active && ' (a parent is retired)'}
      </p>
      <form className="classification-class-form" onSubmit={saveDetails}>
        <label>
          Name
          <input value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />
        </label>
        <label>
          Description
          <textarea
            value={description}
            maxLength={2000}
            onChange={(event) => setDescription(event.target.value)}
          />
        </label>
        <div className="classification-actions">
          <button className="button primary" type="submit" disabled={!name.trim()}>
            Save class
          </button>
          <button
            className="button secondary"
            type="button"
            onClick={() =>
              void run(
                () => api(path, 'PATCH', { is_active: !row.is_active }),
                row.is_active
                  ? `${row.name} is retired; it takes no new items.`
                  : `${row.name} is active again.`
              )
            }
          >
            {row.is_active ? 'Retire class' : 'Reactivate class'}
          </button>
          <button
            className="button secondary"
            type="button"
            onClick={async () => {
              if (await run(() => api(path, 'DELETE'), `Deleted ${row.name}.`)) onDeleted();
            }}
          >
            Delete class
          </button>
        </div>
      </form>
      <h4>Attributes</h4>
      {row.inherited_attributes.length > 0 && (
        <p className="muted">
          Inherited: {row.inherited_attributes.map((attribute) => attribute.label).join(', ')}
        </p>
      )}
      {row.attributes.length === 0 ? (
        <p>This class adds no attributes of its own.</p>
      ) : (
        <table className="classification-attributes">
          <thead>
            <tr>
              <th>Label</th>
              <th>Key</th>
              <th>Type</th>
              <th>Unit or values</th>
              <th>Required</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {row.attributes.map((attribute) => (
              <AttributeRow key={attribute.id} attribute={attribute} run={run} />
            ))}
          </tbody>
        </table>
      )}
      <NewAttributeForm
        onCreate={(body) =>
          run(
            () => api(`${path}/attributes`, 'POST', body),
            `Added ${String(body.label)} to ${row.name}.`
          )
        }
      />
    </>
  );
}

function AttributeRow({
  attribute,
  run,
}: {
  attribute: ClassAttribute;
  run: (action: () => Promise<unknown>, done: string) => Promise<boolean>;
}) {
  const [values, setValues] = useState(attribute.allowed_values.join(', '));
  const path = `/classification/attributes/${encodeURIComponent(attribute.id)}`;
  return (
    <tr>
      <td>{attribute.label}</td>
      <td>
        <code>{attribute.key}</code>
      </td>
      <td>{ATTRIBUTE_TYPE_LABELS[attribute.data_type]}</td>
      <td>
        {attribute.data_type === 'ENUM' ? (
          <span className="classification-enum-edit">
            <input
              aria-label={`${attribute.label} allowed values`}
              value={values}
              onChange={(event) => setValues(event.target.value)}
            />
            <button
              className="button secondary"
              type="button"
              disabled={values === attribute.allowed_values.join(', ')}
              onClick={() =>
                void run(
                  () => api(path, 'PATCH', { allowed_values: splitValues(values) }),
                  `Saved values of ${attribute.label}.`
                )
              }
            >
              Save values
            </button>
          </span>
        ) : (
          attribute.unit || '—'
        )}
      </td>
      <td>
        <input
          type="checkbox"
          aria-label={`${attribute.label} required`}
          checked={attribute.required}
          onChange={(event) =>
            void run(
              () => api(path, 'PATCH', { required: event.target.checked }),
              `${attribute.label} is ${event.target.checked ? 'required' : 'optional'}.`
            )
          }
        />
      </td>
      <td>
        <button
          className="button secondary"
          type="button"
          onClick={() => void run(() => api(path, 'DELETE'), `Removed ${attribute.label}.`)}
        >
          Remove
        </button>
      </td>
    </tr>
  );
}

function NewAttributeForm({
  onCreate,
}: {
  onCreate: (body: Record<string, unknown>) => Promise<boolean>;
}) {
  const [label, setLabel] = useState('');
  const [key, setKey] = useState('');
  const [dataType, setDataType] = useState<AttributeType>('TEXT');
  const [unit, setUnit] = useState('');
  const [values, setValues] = useState('');
  const [required, setRequired] = useState(false);
  const suggestedKey = label
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .replace(/^(\d)/, 'a_$1');
  const numeric = dataType === 'NUMBER' || dataType === 'INTEGER';
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const ok = await onCreate({
      label,
      key: key || suggestedKey,
      data_type: dataType,
      unit: numeric ? unit || null : null,
      allowed_values: dataType === 'ENUM' ? splitValues(values) : [],
      required,
    });
    if (ok) {
      setLabel('');
      setKey('');
      setUnit('');
      setValues('');
      setRequired(false);
    }
  };
  return (
    <form className="classification-new-attribute" onSubmit={submit}>
      <h4>New attribute</h4>
      <label>
        Label
        <input value={label} maxLength={120} onChange={(event) => setLabel(event.target.value)} />
      </label>
      <label>
        Key
        <input
          value={key}
          maxLength={64}
          placeholder={suggestedKey || 'thread_size'}
          onChange={(event) => setKey(event.target.value)}
        />
      </label>
      <label>
        Type
        <select
          value={dataType}
          onChange={(event) => setDataType(event.target.value as AttributeType)}
        >
          {(Object.keys(ATTRIBUTE_TYPE_LABELS) as AttributeType[]).map((value) => (
            <option key={value} value={value}>
              {ATTRIBUTE_TYPE_LABELS[value]}
            </option>
          ))}
        </select>
      </label>
      {numeric && (
        <label>
          Unit
          <input
            value={unit}
            maxLength={32}
            placeholder="mm"
            onChange={(event) => setUnit(event.target.value)}
          />
        </label>
      )}
      {dataType === 'ENUM' && (
        <label>
          Allowed values (comma separated)
          <input
            value={values}
            placeholder="M4, M5, M6"
            onChange={(event) => setValues(event.target.value)}
          />
        </label>
      )}
      <label className="checkbox">
        <input
          type="checkbox"
          checked={required}
          onChange={(event) => setRequired(event.target.checked)}
        />
        Required
      </label>
      <button className="button primary" type="submit" disabled={!label.trim()}>
        Add attribute
      </button>
    </form>
  );
}
