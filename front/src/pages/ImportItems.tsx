import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, uploadFile } from '../api';
import { Button } from '../components/Button';
import { PageHeader } from '../components/PageHeader';
import { useRequest } from '../components/useRequest';
import { classPathLabel, type PartClass } from './classification/types';
import './classification/classification.css';

type Cell = string | number | boolean | null;
type ImportFile = {
  columns: { title: string; examples: string[] }[];
  rows: Cell[][];
  lines: number[];
  suggested: Record<string, number>;
  attributes: { key: string; label: string; unit: string | null }[];
};
type Result = 'new' | 'update' | 'unchanged' | 'error';
type ImportRow = {
  line: number;
  result: Result;
  message: string;
  item_id: string | null;
  item_number: string | null;
  name: string | null;
  item_type: string | null;
  class_name: string | null;
  changes: { label: string; before: Cell; after: Cell }[];
};
type ImportResult = {
  created: boolean;
  new: number;
  updated: number;
  unchanged: number;
  errors: number;
  rows: ImportRow[];
};
type Project = { id: string; key: string; name: string };

const FIELDS = [
  { target: 'item_number', label: 'Item number' },
  { target: 'name', label: 'Name' },
  { target: 'description', label: 'Description' },
  { target: 'item_type', label: 'Type (Part or Assembly)' },
  { target: 'category', label: 'Category' },
  { target: 'class', label: 'Class' },
];
const SHOWN_ROWS = 200;

const count = (number: number, one: string, many: string) =>
  `${number.toLocaleString()} ${number === 1 ? one : many}`;
const shown = (value: Cell) =>
  value === null || value === ''
    ? 'empty'
    : value === true
      ? 'Yes'
      : value === false
        ? 'No'
        : value;

/**
 * Import items and their properties from an Excel or CSV list. The rows are checked first, and
 * nothing is saved until the user imports them.
 */
export function ImportItems() {
  const [classes, setClasses] = useState<PartClass[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [classId, setClassId] = useState('');
  const [projectId, setProjectId] = useState('');
  const [updateExisting, setUpdateExisting] = useState(false);
  const [file, setFile] = useState<ImportFile>();
  const [fileName, setFileName] = useState('');
  const [columns, setColumns] = useState<Record<string, number>>({});
  const [result, setResult] = useState<ImportResult>();
  const [filter, setFilter] = useState<Result | ''>('');
  const { busy, error, run } = useRequest();

  useEffect(() => {
    void run(async () => {
      const [classRows, projectRows] = await Promise.all([
        api<PartClass[]>('/classification/classes'),
        api<Project[]>('/projects'),
      ]);
      setClasses(classRows);
      setProjects(projectRows);
    });
    // Once, when the page opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const read = (chosen: File) =>
    run(async () => {
      setFile(undefined);
      setResult(undefined);
      const query = new URLSearchParams({ filename: chosen.name });
      const next = await uploadFile<ImportFile>(`/items/import/read?${query}`, chosen);
      setFile(next);
      setFileName(chosen.name);
      setColumns(next.suggested);
    });
  const send = (create: boolean) =>
    run(async () => {
      if (!file) return;
      const next = await api<ImportResult>('/items/import', 'POST', {
        columns,
        rows: file.rows,
        lines: file.lines,
        class_id: classId || null,
        project_id: projectId || null,
        update_existing: updateExisting,
        create,
      });
      setFilter('');
      setResult(next);
    });
  /** Import column `index` as `target`; each target has one column at most. */
  const assign = (index: number, target: string) => {
    setResult(undefined);
    setColumns((current) => {
      const next = Object.fromEntries(
        Object.entries(current).filter(([, column]) => column !== index)
      );
      if (target) next[target] = index;
      return next;
    });
  };

  const done = result?.created;
  const toImport = result ? result.new + result.updated : 0;
  const canCheck = columns.item_number !== undefined || columns.name !== undefined;
  const activeClasses = classes.filter((row) => row.effectively_active);
  const order: Result[] = ['error', 'new', 'update', 'unchanged'];
  const labels: Record<Result, string> = {
    new: done ? 'Added' : 'New',
    update: done ? 'Changed' : 'Will change',
    unchanged: 'No change',
    error: 'Not imported',
  };
  const totals: Record<Result, number> = {
    new: result?.new ?? 0,
    update: result?.updated ?? 0,
    unchanged: result?.unchanged ?? 0,
    error: result?.errors ?? 0,
  };
  // Rows with a problem first, since the list can be long.
  const rows = (result?.rows ?? [])
    .filter((row) => !filter || row.result === filter)
    .sort((a, b) => order.indexOf(a.result) - order.indexOf(b.result));

  return (
    <div className="standard-components standard-import">
      <PageHeader
        title="Import items"
        description="Add parts and assemblies with their properties from an Excel or CSV list, such as one from the system you used before. CAD files can be added later."
        actions={
          <Link className="button button--secondary button-link" to="/library">
            Library
          </Link>
        }
      />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!done && (
        <>
          <div className="standard-components-filters">
            <label>
              Excel or CSV file
              <input
                type="file"
                accept=".xlsx,.xlsm,.csv,.txt"
                disabled={busy}
                onChange={(event) => {
                  const chosen = event.target.files?.[0];
                  // Empty again, so that the same file can be chosen after a change.
                  event.target.value = '';
                  if (chosen) void read(chosen);
                }}
              />
            </label>
            {projects.length > 0 && (
              <label>
                Project of the new items
                <select
                  value={projectId}
                  disabled={busy}
                  onChange={(event) => {
                    setProjectId(event.target.value);
                    setResult(undefined);
                  }}
                >
                  <option value="">General (everyone can read)</option>
                  {projects.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.key} · {project.name} (members only)
                    </option>
                  ))}
                </select>
              </label>
            )}
            {activeClasses.length > 0 && (
              <label>
                Class of items without one
                <select
                  value={classId}
                  disabled={busy}
                  onChange={(event) => {
                    setClassId(event.target.value);
                    setResult(undefined);
                  }}
                >
                  <option value="">No class</option>
                  {activeClasses.map((row) => (
                    <option key={row.id} value={row.id}>
                      {classPathLabel(row.path)}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
          <label className="import-update">
            <input
              type="checkbox"
              checked={updateExisting}
              disabled={busy}
              onChange={(event) => {
                setUpdateExisting(event.target.checked);
                setResult(undefined);
              }}
            />
            Also change items that are already in Modelryx. Empty cells change nothing.
          </label>
          {!file && (
            <p className="muted">
              The first row needs the column titles. One file can have 10,000 rows. A file from
              Export on the Library page can be changed in Excel and imported here.
            </p>
          )}
        </>
      )}

      {file && !done && (
        <section aria-labelledby="import-columns-title">
          <h2 id="import-columns-title">
            Columns of {fileName} ({count(file.rows.length, 'row', 'rows')})
          </h2>
          <div className="standard-components-table-wrap">
            <table className="classification-attributes standard-components-table">
              <thead>
                <tr>
                  <th>Column</th>
                  <th>Examples</th>
                  <th>Import as</th>
                </tr>
              </thead>
              <tbody>
                {file.columns.map((column, index) => (
                  <tr key={index}>
                    <td>{column.title}</td>
                    <td className="muted">{column.examples.join(', ').slice(0, 80) || '—'}</td>
                    <td>
                      <select
                        aria-label={`Import ${column.title} as`}
                        value={
                          Object.keys(columns).find((target) => columns[target] === index) ?? ''
                        }
                        disabled={busy}
                        onChange={(event) => assign(index, event.target.value)}
                      >
                        <option value="">Do not import</option>
                        <optgroup label="Item">
                          {FIELDS.map(({ target, label }) => (
                            <option key={target} value={target}>
                              {label}
                            </option>
                          ))}
                        </optgroup>
                        {file.attributes.length > 0 && (
                          <optgroup label="Properties of classes">
                            {file.attributes.map(({ key, label, unit }) => (
                              <option key={key} value={`attribute:${key}`}>
                                {label}
                                {unit ? ` (${unit})` : ''}
                              </option>
                            ))}
                          </optgroup>
                        )}
                      </select>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted">
            Other properties, such as a supplier, need a class that has them. An administrator adds
            them under Administration, Classification.
          </p>
          <div className="classification-actions">
            <Button
              variant={result ? 'secondary' : 'primary'}
              disabled={busy || !canCheck}
              onClick={() => void send(false)}
            >
              {busy && !result ? 'Checking…' : 'Check the list'}
            </Button>
            {result && (
              <Button disabled={busy || toImport === 0} onClick={() => void send(true)}>
                {busy ? 'Importing…' : `Import ${count(toImport, 'item', 'items')}`}
              </Button>
            )}
            {!canCheck && (
              <span className="muted">Choose the column with the item number or the name.</span>
            )}
          </div>
        </section>
      )}

      {result && (
        <section aria-label={done ? 'Imported items' : 'Check result'}>
          <p role="status">
            {done
              ? `${count(result.new, 'item was', 'items were')} added, ${result.updated.toLocaleString()} changed`
              : `${count(result.new, 'new item', 'new items')}, ${result.updated.toLocaleString()} to change`}
            {`, ${result.unchanged.toLocaleString()} without a change, ${result.errors.toLocaleString()} not imported.`}
          </p>
          <div className="classification-actions">
            <label>
              Show{' '}
              <select
                value={filter}
                onChange={(event) => setFilter(event.target.value as Result | '')}
              >
                <option value="">All rows</option>
                {order
                  .filter((key) => totals[key] > 0)
                  .map((key) => (
                    <option key={key} value={key}>
                      {labels[key]} ({totals[key].toLocaleString()})
                    </option>
                  ))}
              </select>
            </label>
            {done && (
              <>
                <Link className="button button--secondary button-link" to="/library">
                  Open Library
                </Link>
                <Button
                  variant="secondary"
                  onClick={() => {
                    setFile(undefined);
                    setResult(undefined);
                  }}
                >
                  Import another list
                </Button>
              </>
            )}
          </div>
          <div className="standard-components-table-wrap">
            <table className="classification-attributes standard-components-table">
              <thead>
                <tr>
                  <th>Row</th>
                  <th>Result</th>
                  <th>Item number</th>
                  <th>Name</th>
                  <th>Type</th>
                  <th>Class</th>
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, SHOWN_ROWS).map((row) => (
                  <tr key={row.line}>
                    <td>{row.line}</td>
                    <td>
                      <span className={`import-result import-result-${row.result}`}>
                        {labels[row.result]}
                      </span>
                    </td>
                    <td>
                      {row.item_id ? (
                        <Link to={`/items/${row.item_id}`}>{row.item_number}</Link>
                      ) : (
                        (row.item_number ?? (
                          <span className="muted">
                            {row.result === 'new' ? 'assigned on import' : '—'}
                          </span>
                        ))
                      )}
                    </td>
                    <td>{row.name ?? '—'}</td>
                    <td>
                      {row.item_type ? (row.item_type === 'ASSEMBLY' ? 'Assembly' : 'Part') : '—'}
                    </td>
                    <td>{row.class_name ?? '—'}</td>
                    <td>
                      {row.message}
                      {row.changes.map((change) => (
                        <div key={change.label}>
                          {change.label}: <span className="muted">{shown(change.before)}</span> →{' '}
                          {shown(change.after)}
                        </div>
                      ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {rows.length > SHOWN_ROWS && (
            <p className="muted">
              The first {SHOWN_ROWS} of {rows.length.toLocaleString()} rows
              {filter ? '' : ', with problems first'}.
            </p>
          )}
        </section>
      )}
    </div>
  );
}
