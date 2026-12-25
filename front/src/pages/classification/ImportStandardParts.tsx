import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, uploadFile } from '../../api';
import { Button } from '../../components/Button';
import { PageHeader } from '../../components/PageHeader';
import { useRequest } from '../../components/useRequest';
import { classAttributes } from './ClassificationSection';
import { classPathLabel, formatAttributeValue, type PartClass } from './types';
import './classification.css';

type Cell = string | number | boolean | null;
type ImportFile = {
  columns: { title: string; examples: string[] }[];
  rows: Cell[][];
  lines: number[];
  suggested: Record<string, number>;
};
type ImportRow = {
  line: number;
  result: 'new' | 'exists' | 'error';
  message: string;
  item_id: string | null;
  item_number: string | null;
  name: string | null;
  values: Record<string, string | number | boolean>;
  adds_cad_name: boolean;
};
type ImportResult = {
  created: boolean;
  new: number;
  existing: number;
  errors: number;
  cad_names: number;
  rows: ImportRow[];
};

const RESULT_LABELS = { new: 'New', exists: 'In the library', error: 'Not imported' } as const;
const CAD_SYSTEMS = ['Inventor', 'SOLIDWORKS', 'Solid Edge', 'NX', 'Creo', 'FreeCAD', 'AutoCAD'];
const ITEM_TARGETS = [
  { target: 'name', label: 'Name', hint: 'required' },
  { target: 'item_number', label: 'Item number', hint: 'assigned when empty' },
  { target: 'description', label: 'Description', hint: '' },
  { target: 'cad_name', label: 'Name in the CAD system', hint: 'finds the part in later uploads' },
];
const SHOWN_ROWS = 200;

const count = (number: number, one: string, many: string) =>
  `${number.toLocaleString()} ${number === 1 ? one : many}`;

/**
 * Import a parts list, such as one exported from the library of a CAD system. The rows are
 * checked first, and nothing is saved until the user imports them.
 */
export function ImportStandardParts() {
  const [classes, setClasses] = useState<PartClass[]>([]);
  const [classId, setClassId] = useState('');
  const [cadSystem, setCadSystem] = useState('');
  const [file, setFile] = useState<ImportFile>();
  const [fileName, setFileName] = useState('');
  const [columns, setColumns] = useState<Record<string, number>>({});
  const [result, setResult] = useState<ImportResult>();
  const { busy, error, run } = useRequest();

  useEffect(() => {
    void run(async () => setClasses(await api<PartClass[]>('/classification/classes')));
    // Once, when the page opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const attributes = useMemo(
    () => classAttributes(classes.find((row) => row.id === classId)),
    [classes, classId]
  );
  const targets = [
    ...ITEM_TARGETS,
    ...attributes.map((attribute) => ({
      target: `attribute:${attribute.key}`,
      label: attribute.label + (attribute.unit ? ` (${attribute.unit})` : ''),
      hint: attribute.required ? 'needed for approval' : '',
    })),
  ];

  const read = (chosen: File) =>
    run(async () => {
      setFile(undefined);
      setResult(undefined);
      const query = new URLSearchParams({ class_id: classId, filename: chosen.name });
      const next = await uploadFile<ImportFile>(`/classification/import/read?${query}`, chosen);
      setFile(next);
      setFileName(chosen.name);
      setColumns(next.suggested);
    });
  const send = (create: boolean) =>
    run(async () => {
      if (!file) return;
      setResult(
        await api<ImportResult>('/classification/import', 'POST', {
          class_id: classId,
          columns,
          rows: file.rows,
          lines: file.lines,
          cad_system: cadSystem.trim(),
          create,
        })
      );
    });

  const done = result?.created;
  const toImport = result ? result.new + result.cad_names : 0;
  const usedAttributes = attributes.filter(
    (attribute) => columns[`attribute:${attribute.key}`] !== undefined
  );

  return (
    <div className="standard-components standard-import">
      <PageHeader
        title="Import standard parts"
        description="Add parts from an Excel or CSV list, such as one exported from the library of a CAD system. CAD files can be added later."
        actions={
          <Link className="button secondary" to="/standard-parts">
            Standard parts
          </Link>
        }
      />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!done && (
        <div className="standard-components-filters">
          <label>
            Class of the parts
            <select
              value={classId}
              disabled={busy}
              onChange={(event) => {
                setClassId(event.target.value);
                setFile(undefined);
                setResult(undefined);
              }}
            >
              <option value="">Choose a class</option>
              {classes
                .filter((row) => row.effectively_active)
                .map((row) => (
                  <option key={row.id} value={row.id}>
                    {classPathLabel(row.path)}
                  </option>
                ))}
            </select>
          </label>
          <label>
            CAD system of the list
            <input
              value={cadSystem}
              list="import-cad-systems"
              maxLength={100}
              placeholder="Optional"
              disabled={busy}
              onChange={(event) => {
                setCadSystem(event.target.value);
                setResult(undefined);
              }}
            />
            <datalist id="import-cad-systems">
              {CAD_SYSTEMS.map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
          </label>
          <label>
            Excel or CSV file
            <input
              type="file"
              accept=".xlsx,.xlsm,.csv,.txt"
              disabled={!classId || busy}
              onChange={(event) => {
                const chosen = event.target.files?.[0];
                // Empty again, so that the same file can be chosen after a change.
                event.target.value = '';
                if (chosen) void read(chosen);
              }}
            />
          </label>
        </div>
      )}
      {!classId && !error && classes.length > 0 && (
        <p className="muted">
          Choose the class first. Its attributes are matched with the columns of the file.
        </p>
      )}

      {file && !done && (
        <section aria-labelledby="import-columns-title">
          <h2 id="import-columns-title">
            Columns of {fileName} ({count(file.rows.length, 'row', 'rows')})
          </h2>
          <div className="standard-components-filters">
            {targets.map(({ target, label, hint }) => (
              <label key={target}>
                <span>
                  {label} {hint && <small className="muted">{hint}</small>}
                </span>
                <select
                  aria-label={label}
                  value={columns[target] ?? ''}
                  disabled={busy}
                  onChange={(event) => {
                    const { value } = event.target;
                    setResult(undefined);
                    setColumns((current) => {
                      const next = { ...current };
                      if (value === '') delete next[target];
                      else next[target] = Number(value);
                      return next;
                    });
                  }}
                >
                  <option value="">Not in the file</option>
                  {file.columns.map((column, index) => (
                    <option key={index} value={index}>
                      {column.title}
                      {column.examples.length > 0 && `: ${column.examples.join(', ').slice(0, 60)}`}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <div className="classification-actions">
            <Button
              variant={result ? 'secondary' : 'primary'}
              disabled={busy || columns.name === undefined}
              onClick={() => void send(false)}
            >
              {busy && !result ? 'Checking…' : 'Check the list'}
            </Button>
            {result && (
              <Button disabled={busy || toImport === 0} onClick={() => void send(true)}>
                {busy
                  ? 'Importing…'
                  : result.new || !result.cad_names
                    ? `Import ${count(result.new, 'part', 'parts')}`
                    : `Add ${count(result.cad_names, 'CAD name', 'CAD names')}`}
              </Button>
            )}
          </div>
        </section>
      )}

      {result && (
        <section aria-label={done ? 'Imported parts' : 'Check result'}>
          <p role="status">
            {done
              ? `${count(result.new, 'part was', 'parts were')} added`
              : `${count(result.new, 'new part', 'new parts')}`}
            {`, ${result.existing.toLocaleString()} already in the library`}
            {result.cad_names > 0 &&
              ` (${count(result.cad_names, 'CAD name', 'CAD names')} ${done ? 'added' : 'to add'})`}
            {`, ${result.errors.toLocaleString()} not imported.`}
          </p>
          {done && (
            <p>
              New parts have no status yet. A reviewer decides under{' '}
              <Link to="/standard-parts">Standard parts</Link>, with “Include parts without a
              status”, which ones to recommend.{' '}
              <button
                type="button"
                className="button secondary"
                onClick={() => {
                  setFile(undefined);
                  setResult(undefined);
                }}
              >
                Import another list
              </button>
            </p>
          )}
          <div className="standard-components-table-wrap">
            <table className="classification-attributes standard-components-table">
              <thead>
                <tr>
                  <th>Row</th>
                  <th>Result</th>
                  <th>Item number</th>
                  <th>Name</th>
                  {usedAttributes.map((attribute) => (
                    <th key={attribute.key}>
                      {attribute.label}
                      {attribute.unit ? ` (${attribute.unit})` : ''}
                    </th>
                  ))}
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {/* Rows with a problem first, since the list can be long. */}
                {[...result.rows]
                  .sort((a, b) => Number(b.result === 'error') - Number(a.result === 'error'))
                  .slice(0, SHOWN_ROWS)
                  .map((row) => (
                    <tr key={row.line}>
                      <td>{row.line}</td>
                      <td>
                        <span className={`import-result import-result-${row.result}`}>
                          {RESULT_LABELS[row.result]}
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
                      {usedAttributes.map((attribute) => (
                        <td key={attribute.key}>
                          {formatAttributeValue(
                            { ...attribute, unit: null },
                            row.values[attribute.key]
                          )}
                        </td>
                      ))}
                      <td>
                        {row.message ||
                          (row.adds_cad_name && (done ? 'CAD name added' : 'Adds its CAD name'))}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          {result.rows.length > SHOWN_ROWS && (
            <p className="muted">
              The first {SHOWN_ROWS} of {result.rows.length.toLocaleString()} rows, with problems
              first.
            </p>
          )}
        </section>
      )}
    </div>
  );
}
