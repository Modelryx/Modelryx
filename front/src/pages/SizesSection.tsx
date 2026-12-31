import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, downloadManagedFile } from '../api';
import { Button } from '../components/Button';
import { ResourceState, useResource } from '../components/ResourceState';
import './SizesSection.css';

type SizeItem = { id: string; item_number: string; name: string; revision_id: string | null };
export type Size = {
  name: string;
  active: boolean;
  error: string | null;
  parameters: Record<string, string>;
  overall_mm: (number | null)[] | null;
  volume_mm3: number | null;
  mass_kg: number | null;
  material: string | null;
  files: string[];
  has_item: boolean;
  /** Missing with `has_item` when it belongs to a project of other people. */
  item: SizeItem | null;
};
export type Sizes = {
  total: number;
  parameters: string[];
  not_saved: string | null;
  can_create: boolean;
  sizes: Size[];
};

const number = (value: number | null | undefined, digits: number) =>
  value === null || value === undefined
    ? '–'
    : value.toLocaleString(undefined, { maximumSignificantDigits: digits });
const overall = (values: Size['overall_mm']) =>
  values ? values.map((value) => number(value, 5)).join(' × ') : '–';
const items = (count: number) => `${count} ${count === 1 ? 'Item' : 'Items'}`;

/** Every size of a part with a configuration table, and the Items that are made from them. */
export function SizesSection({
  itemId,
  revisionId,
  itemNumber,
  canEdit,
}: {
  itemId: string;
  revisionId: string;
  itemNumber: string;
  canEdit: boolean;
}) {
  const path = `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}/sizes`;
  const table = useResource<Sizes>(path);
  const [chosen, setChosen] = useState<string[]>([]);
  const [made, setMade] = useState<Record<string, SizeItem>>({});
  const [failed, setFailed] = useState<Record<string, string>>({});
  const [progress, setProgress] = useState<{ done: number; total: number }>();
  const [downloadError, setDownloadError] = useState('');
  const stop = useRef(false);
  useEffect(() => {
    stop.current = false;
    return () => {
      stop.current = true;
    };
  }, []);

  if (!table.data) return <ResourceState state={table} />;
  const { sizes, parameters, total, not_saved: notSaved } = table.data;
  const mayCreate = canEdit && table.data.can_create;
  const free = (size: Size) =>
    !size.has_item && !made[size.name] && size.files.includes('source') && !size.error;
  const open = sizes.filter(free).map((size) => size.name);
  const selected = open.filter((name) => chosen.includes(name));
  const working = !!progress;

  const create = async () => {
    setFailed({});
    stop.current = false;
    // One at a time, so that a problem with one size does not stop the others.
    for (const [index, size] of selected.entries()) {
      if (stop.current) break;
      setProgress({ done: index, total: selected.length });
      try {
        const item = await api<SizeItem>(`${path}/items`, 'POST', { size });
        setMade((current) => ({ ...current, [size]: item }));
      } catch (reason) {
        const message = reason instanceof Error ? reason.message : 'The Item could not be made';
        setFailed((current) => ({ ...current, [size]: message }));
      }
    }
    setProgress(undefined);
    setChosen([]);
  };
  const download = async (size: Size) => {
    setDownloadError('');
    try {
      await downloadManagedFile(
        `/api/v1${path}/files/step?${new URLSearchParams({ size: size.name })}`,
        `${itemNumber} ${size.name}.step`
      );
    } catch (reason) {
      setDownloadError(reason instanceof Error ? reason.message : 'The download failed');
    }
  };

  const madeCount = Object.keys(made).length;
  return (
    <section className="sizes" aria-label="Sizes">
      <header>
        <div>
          <h2>Sizes</h2>
          <p>
            Each size comes from the configuration table in the CAD file. To see one in 3D, choose
            it in{' '}
            <Link to={`/items/${itemId}/revisions/${revisionId}?section=generate`}>
              Generate metadata &amp; preview
            </Link>
            .
          </p>
        </div>
        {mayCreate && open.length > 0 && (
          <div className="sizes-actions">
            {working && (
              <Button
                variant="secondary"
                onClick={() => {
                  stop.current = true;
                }}
              >
                Stop
              </Button>
            )}
            <Button disabled={!selected.length || working} onClick={() => void create()}>
              {progress
                ? `Creating ${progress.done + 1} of ${progress.total}…`
                : selected.length
                  ? `Create ${items(selected.length)}`
                  : 'Create Items'}
            </Button>
          </div>
        )}
      </header>
      {total > sizes.length && (
        <p className="sizes-note">
          The table has {total} sizes. The first {sizes.length} are shown.
        </p>
      )}
      {notSaved && <p className="sizes-note">No Items can be made from these sizes: {notSaved}</p>}
      <p role="status" className="sizes-status">
        {!working && madeCount > 0 && `${items(madeCount)} created.`}
      </p>
      {downloadError && <p role="alert">{downloadError}</p>}
      <div className="table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              {mayCreate && open.length > 0 && (
                <th>
                  <input
                    type="checkbox"
                    aria-label="Select all sizes without an Item"
                    checked={selected.length === open.length}
                    disabled={working}
                    onChange={(event) => setChosen(event.target.checked ? open : [])}
                  />
                </th>
              )}
              <th>Size</th>
              {parameters.map((name) => (
                <th key={name}>{name}</th>
              ))}
              <th>Overall size (mm)</th>
              <th>Volume (cm³)</th>
              <th>Weight (kg)</th>
              <th>Material</th>
              <th>File</th>
              <th>Item</th>
            </tr>
          </thead>
          <tbody>
            {sizes.map((size) => {
              const item = made[size.name] ?? size.item;
              return (
                <tr key={size.name}>
                  {mayCreate && open.length > 0 && (
                    <td>
                      {free(size) && (
                        <input
                          type="checkbox"
                          aria-label={`Select ${size.name}`}
                          checked={chosen.includes(size.name)}
                          disabled={working}
                          onChange={(event) =>
                            setChosen((current) =>
                              event.target.checked
                                ? [...current, size.name]
                                : current.filter((name) => name !== size.name)
                            )
                          }
                        />
                      )}
                    </td>
                  )}
                  <th scope="row">
                    {size.name}
                    {size.active && <small>Saved in this file</small>}
                  </th>
                  {size.error ? (
                    <td colSpan={parameters.length + 5} className="sizes-error">
                      This size does not rebuild. {size.error}
                    </td>
                  ) : (
                    <>
                      {parameters.map((name) => (
                        <td key={name}>{size.parameters[name] ?? '–'}</td>
                      ))}
                      <td>{overall(size.overall_mm)}</td>
                      <td>{number(size.volume_mm3 === null ? null : size.volume_mm3 / 1000, 4)}</td>
                      <td>{number(size.mass_kg, 4)}</td>
                      <td>{size.material ?? '–'}</td>
                      <td>
                        {size.files.includes('step') ? (
                          <button
                            type="button"
                            className="sizes-link"
                            aria-label={`Download STEP file of ${size.name}`}
                            onClick={() => void download(size)}
                          >
                            STEP
                          </button>
                        ) : (
                          '–'
                        )}
                      </td>
                    </>
                  )}
                  <td>
                    {item ? (
                      item.id === itemId ? (
                        'This Item'
                      ) : (
                        <Link
                          to={
                            item.revision_id
                              ? `/items/${item.id}/revisions/${item.revision_id}`
                              : `/items/${item.id}`
                          }
                        >
                          {item.item_number}
                        </Link>
                      )
                    ) : size.has_item ? (
                      'In another project'
                    ) : failed[size.name] ? (
                      <span role="alert" className="sizes-error">
                        {failed[size.name]}
                      </span>
                    ) : (
                      '–'
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
