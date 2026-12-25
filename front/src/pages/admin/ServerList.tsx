import { useEffect, useState } from 'react';
import { ArrowDown, ArrowUp, Server, X, TriangleAlert } from 'lucide-react';
import { Button } from '../../components/Button';
import { ActionDialog } from '../../components/ActionDialog';
import {
  ListSearch,
  matchesQuery,
  readable,
  shortDate,
  ViewOptions,
} from '../../components/ListTools';
import { needsAttention, type ServerRow } from './servers';
import type { ServerAction } from './ExternalWorkers';

function Availability({ value }: { value: string }) {
  return (
    <span className="server-status" data-status={value}>
      {readable(value)}
    </span>
  );
}
function Slots({ row }: { row: ServerRow }) {
  const used = row.load?.occupied_slots;
  if (used == null || (!used && !row.limit)) return <>—</>;
  return (
    <span className="slot-count" data-full={!!row.limit && used >= row.limit}>
      {used} / {row.limit ?? '—'}
    </span>
  );
}

function Completed({ row }: { row: ServerRow }) {
  if (!row.load) return <>—</>;
  return (
    <div className="server-share">
      <span>{row.load.succeeded_24h.toLocaleString()}</span>
      {row.share != null && (
        <>
          <span>{Math.round(row.share * 100)}%</span>
          <div aria-hidden="true">
            <i style={{ width: row.share * 100 + '%' }} />
          </div>
        </>
      )}
    </div>
  );
}

function list(values: unknown) {
  return Array.isArray(values) && values.length ? values.join(', ') : '—';
}

type DetailProps = {
  row: ServerRow;
  manage: (action: ServerAction) => void;
  canEdit: boolean;
  canEditDefault: boolean;
};
function Details({ row, manage, canEdit, canEditDefault }: DetailProps) {
  const { heartbeat, registration, probe, fallback } = row;
  const probeMs = probe?.probeMs ?? fallback?.probe_ms;
  const capabilities = probe?.capabilities ?? registration?.capabilities;
  return (
    <>
      <div className="server-identity">
        <Server size={20} />
        <div>
          <h3>{row.name}</h3>
          <span>
            {row.system} · {row.source}
          </span>
        </div>
        <Availability value={row.availability} />
      </div>
      {(registration || fallback) && (
        <div className="server-actions">
          {registration && (
            <>
              <Button
                disabled={!canEdit}
                onClick={() => manage({ kind: 'edit', worker: registration })}
              >
                {row.availability === 'CHANGED' ? 'Re-register' : 'Edit'}
              </Button>
              <Button
                variant="secondary"
                disabled={!canEdit}
                onClick={() => manage({ kind: 'toggle', worker: registration })}
              >
                {registration.enabled ? 'Disable' : 'Enable'}
              </Button>
              <Button
                variant="ghost"
                className="remove-server"
                disabled={!canEdit}
                onClick={() => manage({ kind: 'remove', worker: registration })}
              >
                Remove
              </Button>
            </>
          )}
          {fallback && (
            <Button
              variant="secondary"
              disabled={!canEditDefault}
              onClick={() => manage({ kind: 'default', url: fallback.url ?? '' })}
            >
              Edit default
            </Button>
          )}
        </div>
      )}
      {row.superseded && (
        <p className="server-note">
          Enabled {row.system} registrations take precedence. Register this address too if it should
          share the workload.
        </p>
      )}
      {row.duplicate && (
        <p className="server-note">
          Multiple enabled registrations use this address. Disable the duplicate to restore routing.
        </p>
      )}
      {row.detail && <p className="server-note">{row.detail}</p>}
      {row.conversion?.status === 'UNAVAILABLE' && (
        <p className="server-note">
          3D previews are unavailable
          {row.conversion.detail ? ` because ${row.conversion.detail}` : '.'} Metadata and drawings
          still work.
        </p>
      )}
      <dl className="server-facts">
        <div>
          <dt>Endpoint</dt>
          <dd>{row.url || 'Queue worker'}</dd>
        </div>
        <div>
          <dt>{heartbeat ? 'Last heartbeat' : 'Last checked'}</dt>
          <dd>{row.checked ? shortDate(row.checked) : heartbeat ? 'Never' : 'Not checked'}</dd>
        </div>
        <div>
          <dt>Worker version</dt>
          <dd>{row.version || '—'}</dd>
        </div>
        <div>
          <dt>CAD version</dt>
          <dd>{row.cadVersion || (row.availability === 'ONLINE' ? 'Not reported' : '—')}</dd>
        </div>
        {row.conversion && (
          <div>
            <dt>3D previews</dt>
            <dd>{readable(row.conversion.status)}</dd>
          </div>
        )}
        {probeMs != null && (
          <div>
            <dt>Check duration</dt>
            <dd>{probeMs.toLocaleString()} ms</dd>
          </div>
        )}
        {row.load && (
          <>
            <div>
              <dt>Slots in use</dt>
              <dd>
                {!row.limit && !row.load.occupied_slots ? (
                  'Limit not reported'
                ) : (
                  <Slots row={row} />
                )}
              </dd>
            </div>
            <div>
              <dt>Completed · 24h</dt>
              <dd>{row.load.succeeded_24h.toLocaleString()}</dd>
            </div>
            <div>
              <dt>System share</dt>
              <dd>
                {row.share != null
                  ? Math.round(row.share * 100) + '% of ' + row.system
                  : 'No completions'}
              </dd>
            </div>
            <div>
              <dt>Last success · 24h</dt>
              <dd>{row.load.last_success_24h ? shortDate(row.load.last_success_24h) : '—'}</dd>
            </div>
          </>
        )}
        {heartbeat && (
          <>
            <div>
              <dt>Machine</dt>
              <dd>{heartbeat.machine_name || 'No heartbeat'}</dd>
            </div>
            <div>
              <dt>Current work</dt>
              <dd>
                {heartbeat.current_job
                  ? 'Processing'
                  : heartbeat.status
                    ? readable(heartbeat.status)
                    : '—'}
              </dd>
            </div>
            <div>
              <dt>Adapter</dt>
              <dd>{heartbeat.adapter_version || '—'}</dd>
            </div>
            <div>
              <dt>Compatibility</dt>
              <dd>{readable(heartbeat.compatibility_state)}</dd>
            </div>
            <div>
              <dt>Capabilities</dt>
              <dd>
                {list(
                  Object.entries(heartbeat.capabilities)
                    .filter(([, value]) => value === true)
                    .map(([key]) => readable(key))
                )}
              </dd>
            </div>
          </>
        )}
        {capabilities && (
          <>
            <div>
              <dt>Worker name</dt>
              <dd>{capabilities.workerName || '—'}</dd>
            </div>
            <div>
              <dt>File formats</dt>
              <dd>{list(capabilities.sourceExtensions)}</dd>
            </div>
            <div>
              <dt>Documents</dt>
              <dd>{list(capabilities.documentKinds)}</dd>
            </div>
            <div>
              <dt>Outputs</dt>
              <dd>{list(capabilities.outputRoles)}</dd>
            </div>
            {typeof capabilities.dependencyAnalysis === 'boolean' && (
              <div>
                <dt>Dependencies</dt>
                <dd>{capabilities.dependencyAnalysis ? 'Supported' : 'Unsupported'}</dd>
              </div>
            )}
          </>
        )}
        {fallback && (
          <>
            {registration && (
              <div>
                <dt>Default worker</dt>
                <dd>
                  <Availability value={fallback.availability} />
                </dd>
              </div>
            )}
            <div>
              <dt>Configuration</dt>
              <dd>{readable(fallback.configuration_source)}</dd>
            </div>
            <div>
              <dt>Processing</dt>
              <dd>{readable(fallback.processing_readiness)}</dd>
            </div>
            {!registration && (
              <div>
                <dt>File formats</dt>
                <dd>{list(fallback.capabilities.sourceExtensions)}</dd>
              </div>
            )}
          </>
        )}
      </dl>
      {heartbeat && (
        <p className="list-hint">
          Latest heartbeat for this queue type. Queue settings are managed on the host.
        </p>
      )}
      {fallback?.readiness_detail && <p className="server-note">{fallback.readiness_detail}</p>}
      {registration && fallback && (
        <p className="server-note">
          This endpoint is also the default worker. Changing the registration leaves the default
          setting in place. {fallback.detail}
        </p>
      )}
    </>
  );
}

const columns = {
  name: 'Server',
  url: 'Server address',
  system: 'CAD system',
  availability: 'Availability',
  slots: 'Slots',
  completed: 'Done · 24h',
  version: 'Version',
  checked: 'Last seen',
};
type SortKey = keyof typeof columns;
function useSmallScreen() {
  const [small, setSmall] = useState(
    () => window.matchMedia?.('(max-width: 1020px)').matches ?? false
  );
  useEffect(() => {
    const media = window.matchMedia?.('(max-width: 1020px)');
    if (!media) return;
    const update = () => setSmall(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  return small;
}

export function ServerList({
  rows,
  loading,
  manage,
  canEdit,
  canEditDefault,
  requestedKey,
}: Omit<DetailProps, 'row'> & {
  rows: ServerRow[];
  loading: boolean;
  requestedKey?: string;
}) {
  const small = useSmallScreen();
  const [selected, setSelected] = useState<string | null | undefined>(requestedKey);
  const [search, setSearch] = useState('');
  const [system, setSystem] = useState('');
  const [view, setView] = useState('all');
  const [sort, setSort] = useState<{ key: SortKey; asc: boolean }>({ key: 'system', asc: true });
  const systems = [...new Set(rows.map((row) => row.system))].sort();
  const matches = rows.filter(
    (row) =>
      (!system || row.system === system) &&
      matchesQuery(
        search,
        row.name,
        row.url,
        row.system,
        row.version,
        row.cadVersion,
        row.source,
        row.heartbeat?.machine_name,
        row.registration?.capabilities.workerName
      )
  );
  const attention = matches.filter(needsAttention);
  const online = matches.filter((row) => row.availability === 'ONLINE');
  const disabled = matches.filter((row) => row.availability === 'DISABLED');
  const visible = (
    view === 'attention'
      ? attention
      : view === 'disabled'
        ? disabled
        : view === 'online'
          ? online
          : matches
  ).sort((a, b) => {
    const key = sort.key;
    if (key === 'slots' || key === 'completed') {
      const metric = (row: ServerRow) =>
        key === 'completed'
          ? row.load?.succeeded_24h
          : row.limit || row.load?.occupied_slots
            ? row.load?.occupied_slots
            : undefined;
      const left = metric(a);
      const right = metric(b);
      if (left == null || right == null) return Number(left == null) - Number(right == null);
      return (left - right) * (sort.asc ? 1 : -1) || a.name.localeCompare(b.name);
    }
    const diff =
      key === 'checked'
        ? (a.checked ? Date.parse(a.checked) : 0) - (b.checked ? Date.parse(b.checked) : 0)
        : (a[key] ?? '').localeCompare(b[key] ?? '', undefined, { numeric: true });
    return diff * (sort.asc ? 1 : -1) || a.name.localeCompare(b.name, undefined, { numeric: true });
  });
  const current =
    selected === undefined && !small ? visible[0] : visible.find((row) => row.key === selected);
  const close = () => setSelected(null);
  const detail = current && (
    <Details
      row={current}
      manage={(action) => {
        if (small) close();
        manage(action);
      }}
      canEdit={canEdit}
      canEditDefault={canEditDefault}
    />
  );
  return (
    <>
      <div className="list-tools server-tools">
        <ViewOptions
          label="Server status"
          value={view}
          onChange={setView}
          options={[
            { key: 'all', label: 'All', count: matches.length },
            { key: 'online', label: 'Online', count: online.length },
            { key: 'attention', label: 'Needs attention', count: attention.length },
            { key: 'disabled', label: 'Disabled', count: disabled.length },
          ]}
        />
        <div className="list-fields">
          <select
            aria-label="CAD system"
            value={system}
            onChange={(event) => setSystem(event.target.value)}
          >
            <option value="">All CAD systems</option>
            {system && !systems.includes(system) && <option>{system}</option>}
            {systems.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
          <ListSearch
            label="Search servers"
            placeholder="Server, URL or version"
            value={search}
            onChange={setSearch}
          />
        </div>
      </div>
      {!visible.length ? (
        <div className="list-empty" role="status">
          {loading
            ? 'Checking server availability…'
            : rows.length
              ? 'No servers match the filters.'
              : 'No CAD servers to display.'}
          {(search || system || view !== 'all') && (
            <Button
              variant="ghost"
              onClick={() => {
                setSearch('');
                setSystem('');
                setView('all');
              }}
            >
              Clear filters
            </Button>
          )}
        </div>
      ) : (
        <div className="server-layout" data-inspecting={!!current && !small}>
          <div className="server-table-wrap">
            <table className="server-table" aria-label="CAD servers">
              <thead>
                <tr>
                  {(Object.keys(columns) as SortKey[]).map((key) => (
                    <th
                      scope="col"
                      key={key}
                      data-col={key}
                      aria-sort={
                        sort.key === key ? (sort.asc ? 'ascending' : 'descending') : undefined
                      }
                    >
                      <button
                        type="button"
                        onClick={() => setSort({ key, asc: sort.key !== key || !sort.asc })}
                      >
                        {columns[key]}
                        {sort.key === key &&
                          (sort.asc ? <ArrowUp size={13} /> : <ArrowDown size={13} />)}
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {visible.map((row) => {
                  const active = row.key === current?.key;
                  return (
                    <tr key={row.key} data-selected={active} onClick={() => setSelected(row.key)}>
                      <th scope="row" data-col="name">
                        <button
                          type="button"
                          aria-pressed={active}
                          title={row.name}
                          className="server-name"
                        >
                          <strong>{row.name}</strong>
                          <small>
                            {row.source}
                            {row.registration && row.fallback ? ' + default' : ''}
                            <span className="compact-system"> · {row.system}</span>
                          </small>
                        </button>
                      </th>
                      <td data-col="url" title={row.url || undefined}>
                        {row.url || '—'}
                      </td>
                      <td data-col="system" title={row.system}>
                        {row.system}
                      </td>
                      <td data-col="availability">
                        <Availability value={row.availability} />
                        {needsAttention(row) &&
                          !['CHANGED', 'OFFLINE', 'UNKNOWN'].includes(row.availability) && (
                            <TriangleAlert aria-label="Needs attention" size={14} />
                          )}
                        {row.conversion?.status === 'UNAVAILABLE' && <small>No 3D previews</small>}
                        {row.heartbeat?.status && <small>{readable(row.heartbeat.status)}</small>}
                      </td>
                      <td data-col="slots">
                        <Slots row={row} />
                      </td>
                      <td data-col="completed">
                        <Completed row={row} />
                      </td>
                      <td data-col="version" title={row.version ?? ''}>
                        {row.version || '—'}
                      </td>
                      <td data-col="checked">
                        {row.checked ? (
                          <time dateTime={row.checked}>{shortDate(row.checked)}</time>
                        ) : row.heartbeat ? (
                          'Never'
                        ) : (
                          '—'
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {current &&
            (small ? (
              <ActionDialog title="Server details" onClose={close} className="server-dialog">
                {detail}
                <Button variant="secondary" onClick={close}>
                  Close
                </Button>
              </ActionDialog>
            ) : (
              <aside className="server-inspector" aria-label="Server details">
                <header>
                  <span>Server details</span>
                  <Button variant="ghost" aria-label="Close server details" onClick={close}>
                    <X size={16} />
                  </Button>
                </header>
                {detail}
              </aside>
            ))}
        </div>
      )}
    </>
  );
}
