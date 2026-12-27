import { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  Layers,
  HardDrive,
  Package,
  Database,
  Plus,
  RefreshCw,
  Settings2,
  Bell,
  DatabaseBackup,
} from 'lucide-react';
import { api } from '../../api';
import { Button } from '../../components/Button';
import { useResource } from '../../components/ResourceState';
import { readable, shortDate } from '../../components/ListTools';
import { ServerDialog, type ServerAction } from './ExternalWorkers';
import { ServerList } from './ServerList';
import {
  needsAttention,
  serverRows,
  type ExternalWorker,
  type ExternalWorkerStatus,
} from './servers';
import type {
  CadWorkload,
  CadWorkerSettings,
  CadWorkerStatus,
  CheckoutNotificationRun,
  Status,
} from './types';
import './Operations.css';

function bytes(amount?: number | null) {
  if (amount == null) return '—';
  return amount >= 1024 ** 3
    ? (amount / 1024 ** 3).toFixed(1) + ' GB'
    : (amount / 1024 ** 2).toFixed(1) + ' MB';
}

function SystemMetrics({ status, attention }: { status?: Status; attention: boolean }) {
  const metrics = [
    {
      icon: Activity,
      label: 'System',
      value:
        status?.status === 'ok'
          ? attention
            ? 'Attention'
            : 'Healthy'
          : status?.status
            ? readable(status.status)
            : undefined,
    },
    { icon: Layers, label: 'Queue depth', value: status?.queue_depth },
    { icon: Package, label: 'Active staging', value: status?.active_staging_sessions },
    { icon: Database, label: 'Stored artifacts', value: bytes(status?.verified_artifact_bytes) },
    { icon: HardDrive, label: 'Storage free', value: bytes(status?.storage_free_bytes) },
  ];
  return (
    <dl className="system-metrics" aria-label="System overview">
      {metrics.map(({ icon: Icon, label, value }) => (
        <div key={label}>
          <dt>
            <Icon size={15} />
            {label}
          </dt>
          <dd data-alert={value === 'Attention'}>{value ?? '—'}</dd>
        </div>
      ))}
    </dl>
  );
}

function QueueOverview({ workload }: { workload: CadWorkload }) {
  const queues = [
    ['Native CAD', workload.native],
    ['STEP', workload.step],
    ['Other jobs', workload.other],
  ] as const;
  return (
    <section className="admin-section queue-overview" aria-labelledby="queue-title">
      <div className="admin-panel-heading">
        <div>
          <h2 id="queue-title">Processing workload</h2>
          <p>
            Waiting jobs are part of the pending queue. Native CAD jobs rotate among eligible
            servers with available capacity.
          </p>
        </div>
      </div>
      <div className="queue-scroll">
        <table aria-label="Processing workload">
          <thead>
            <tr>
              <th scope="col">Queue</th>
              <th scope="col">Pending</th>
              <th scope="col">Waiting for worker</th>
              <th scope="col">Running</th>
              <th scope="col">Completed · 24h</th>
              <th scope="col">Failed · 24h</th>
            </tr>
          </thead>
          <tbody>
            {queues.map(([label, queue]) => (
              <tr key={label}>
                <th scope="row">{label}</th>
                <td>{queue.pending}</td>
                <td data-waiting={queue.waiting_for_worker > 0}>{queue.waiting_for_worker}</td>
                <td>{queue.running}</td>
                <td>{queue.succeeded_24h.toLocaleString()}</td>
                <td data-failed={queue.failed_24h > 0}>{queue.failed_24h.toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function CheckoutNotifications({ status, refresh }: { status?: Status; refresh: () => void }) {
  const [result, setResult] = useState<CheckoutNotificationRun>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run() {
    setBusy(true);
    setError('');
    setResult(undefined);
    try {
      setResult(
        await api<CheckoutNotificationRun>('/admin/maintenance/checkout-notifications/run', 'POST')
      );
      refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to generate notifications.');
    } finally {
      setBusy(false);
    }
  }
  const failures = status?.checkout_notification_consecutive_failures;
  return (
    <section className="admin-section checkout-notifications">
      <div className="admin-panel-heading">
        <div>
          <h2>
            <Bell size={16} /> Checkout expiry notifications{' '}
            {status && (
              <span className="server-status" data-status={status.checkout_notification_health}>
                {readable(status.checkout_notification_health)}
              </span>
            )}
          </h2>
          <p>
            Send missing warnings for expiring checkouts. Existing warnings stay in place and leases
            keep their expiry dates.
          </p>
        </div>
        <Button variant="secondary" disabled={busy} onClick={() => void run()}>
          {busy ? 'Generating…' : 'Generate notifications now'}
        </Button>
      </div>
      <dl>
        <div>
          <dt>Last successful run</dt>
          <dd>
            {status?.checkout_notification_last_success_at
              ? shortDate(status.checkout_notification_last_success_at)
              : '—'}
          </dd>
        </div>
        <div>
          <dt>Examined</dt>
          <dd>{status?.checkout_notification_last_examined ?? '—'}</dd>
        </div>
        <div>
          <dt>Created</dt>
          <dd>{status?.checkout_notification_last_created ?? '—'}</dd>
        </div>
        <div>
          <dt>Consecutive failures</dt>
          <dd>{failures ?? '—'}</dd>
        </div>
      </dl>
      {!!failures && (
        <p className="server-note" role="alert">
          Checkout expiry notifications failed {failures} {failures === 1 ? 'time' : 'times'} in a
          row.
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {result && (
        <p role="status">
          Examined {result.examined} eligible checkouts and created {result.created} notifications.
        </p>
      )}
    </section>
  );
}

const BACKUP_COLORS = {
  NOT_SET_UP: '',
  HEALTHY: 'HEALTHY',
  FAILED: 'DEGRADED',
  OVERDUE: 'WARNING',
};

function Backups({ backup }: { backup: Status['backup'] }) {
  const copied = { encrypted: 'Encrypted', plain: 'Not encrypted' };
  const date = (value: string | null) => (value ? shortDate(value) : 'Never');
  return (
    <section className="admin-section checkout-notifications" aria-labelledby="backups-title">
      <div className="admin-panel-heading">
        <div>
          <h2 id="backups-title">
            <DatabaseBackup size={16} /> Backups{' '}
            <span className="server-status" data-status={BACKUP_COLORS[backup.health]}>
              {readable(backup.health)}
            </span>
          </h2>
          <p>
            {backup.health === 'NOT_SET_UP'
              ? 'No scheduled backups are reported. Set them up on the server with scripts/modelryx_backup.py schedule.'
              : 'Scheduled on the server. Administrators get a notification when a backup fails or is overdue.'}
          </p>
        </div>
      </div>
      {backup.health !== 'NOT_SET_UP' && (
        <dl>
          <div>
            <dt>Last complete backup</dt>
            <dd>{date(backup.last_success_at)}</dd>
          </div>
          <div>
            <dt>Size</dt>
            <dd>{bytes(backup.size_bytes)}</dd>
          </div>
          <div>
            <dt>Second copy</dt>
            <dd>{backup.copied ? copied[backup.copied] : 'None'}</dd>
          </div>
          <div>
            <dt>Last restore test</dt>
            <dd>{date(backup.last_drill_at)}</dd>
          </div>
        </dl>
      )}
      {backup.health === 'FAILED' && (
        <p className="server-note" role="alert">
          The last backup failed. {backup.detail}
        </p>
      )}
      {backup.health === 'OVERDUE' && (
        <p className="server-note" role="alert">
          No backup has run since {date(backup.last_run_at)}. Check the scheduled task on the
          server.
        </p>
      )}
    </section>
  );
}

export function OperationsPanel() {
  const status = useResource<Status>('/operations/status');
  const config = useResource<CadWorkerSettings>('/admin/cad-workers');
  const fallback = useResource<CadWorkerStatus>('/admin/cad-workers/status');
  const registrations = useResource<ExternalWorker[]>('/admin/external-workers');
  const probes = useResource<ExternalWorkerStatus[]>('/admin/external-workers/status');
  const [action, setAction] = useState<ServerAction>();
  const [message, setMessage] = useState('');
  const [added, setAdded] = useState<string>();
  const resources = [
    { label: 'System status', resource: status },
    { label: 'Default settings', resource: config },
    { label: 'Default worker', resource: fallback },
    { label: 'Registrations', resource: registrations },
    { label: 'Availability checks', resource: probes },
  ];
  const [interval, setIntervalSeconds] = useState(30);
  const loading = resources.some(({ resource }) => resource.loading);
  const failed = resources.some(({ resource }) => resource.error);
  const { retry: reloadStatus } = status;
  const { retry: reloadConfig } = config;
  const { retry: checkDefault } = fallback;
  const { retry: reloadRegistrations } = registrations;
  const { retry: checkServers } = probes;
  const reload = useCallback(() => {
    reloadStatus();
    reloadConfig();
    checkDefault();
    reloadRegistrations();
    checkServers();
  }, [reloadStatus, reloadConfig, checkDefault, reloadRegistrations, checkServers]);
  useEffect(() => {
    if (!interval || loading || action) return;
    const tick = () => {
      if (!document.hidden) reload();
    };
    const timer = window.setInterval(tick, interval * 1000);
    document.addEventListener('visibilitychange', tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [interval, loading, action, reload]);
  const refresh = () => {
    setMessage('');
    reload();
  };
  const workload = status.error ? undefined : status.data?.cad_workload;
  const canEdit = !!registrations.data && !registrations.loading && !registrations.error;
  const canEditDefault = !!config.data && !config.loading && !config.error;
  const rows = serverRows(
    registrations.data ?? [],
    probes.error ? [] : (probes.data ?? []),
    status.data?.workers ?? [],
    fallback.data?.worker,
    workload
  );
  const waiting = workload?.native.waiting_for_worker ?? 0;
  const attention = failed || rows.some(needsAttention) || waiting > 0;
  const overdue = status.data?.overdue_approval_requests ?? 0;
  const failedJobs = status.data?.processing_jobs?.FAILED ?? 0;
  const failedRevisions = status.data?.revisions?.FAILED ?? 0;
  const issues = [
    waiting &&
      (waiting === 1
        ? '1 job waiting for a CAD worker'
        : waiting + ' jobs waiting for CAD workers'),
    failedJobs && (failedJobs === 1 ? '1 failed job' : failedJobs + ' failed jobs'),
    failedRevisions &&
      (failedRevisions === 1 ? '1 failed revision' : failedRevisions + ' failed revisions'),
    overdue && (overdue === 1 ? '1 overdue approval' : overdue + ' overdue approvals'),
    status.data?.backup?.health === 'FAILED' && 'Backup failed',
    status.data?.backup?.health === 'OVERDUE' && 'Backup overdue',
  ].filter(Boolean);
  return (
    <div className="admin-tab-panel operations-panel">
      <div>
        <SystemMetrics status={status.data} attention={attention} />
        {issues.length > 0 && <p className="operations-issues">{issues.join(' · ')}</p>}
      </div>
      <section className="server-section" aria-labelledby="worker-health-title">
        <div className="admin-panel-heading">
          <div>
            <h2 id="worker-health-title">CAD server availability</h2>
            <div className="monitor-controls">
              <label>
                Auto-refresh
                <select
                  value={interval}
                  onChange={(event) => setIntervalSeconds(Number(event.target.value))}
                >
                  <option value="0">Off</option>
                  {[15, 30, 60].map((seconds) => (
                    <option key={seconds} value={seconds}>
                      {seconds}s
                    </option>
                  ))}
                </select>
              </label>
              {workload && (
                <span>
                  Sampled{' '}
                  <time dateTime={workload.sampled_at}>
                    {new Date(workload.sampled_at).toLocaleTimeString()}
                  </time>
                </span>
              )}
              {loading && <span>Updating…</span>}
            </div>
          </div>
          <div className="admin-actions">
            <Button variant="secondary" disabled={loading} onClick={refresh}>
              <RefreshCw size={15} />
              Refresh
            </Button>
            <Button
              variant="secondary"
              disabled={!canEditDefault}
              onClick={() => setAction({ kind: 'default', url: config.data?.worker_url ?? '' })}
            >
              <Settings2 size={15} />
              Default worker
            </Button>
            <Button disabled={!canEdit} onClick={() => setAction({ kind: 'add' })}>
              <Plus size={16} />
              Register server
            </Button>
          </div>
        </div>
        {resources.map(
          ({ label, resource }) =>
            resource.error && (
              <div key={label} className="section-error" role="alert">
                <span>
                  <strong>{label}</strong> · {resource.error}{' '}
                  {resource.data ? 'Previously loaded data may be out of date.' : ''}
                </span>
                <Button variant="secondary" onClick={resource.retry}>
                  Retry
                </Button>
              </div>
            )
        )}
        {message && (
          <p role="status" className="server-message">
            {message}
          </p>
        )}
        <ServerList
          key={added}
          requestedKey={added}
          rows={rows}
          loading={loading}
          canEdit={canEdit}
          canEditDefault={canEditDefault}
          manage={setAction}
        />
        <p className="list-hint server-caption">
          {workload
            ? 'Slots show active reservations against the reported limit. Done shows successful jobs and each endpoint’s share of its CAD system over 24 hours.'
            : 'Select a server for connection and capability details.'}{' '}
          Queue rows use the latest heartbeat per worker type.
        </p>
      </section>
      {workload && <QueueOverview workload={workload} />}
      {status.data?.backup && <Backups backup={status.data.backup} />}
      <CheckoutNotifications status={status.data} refresh={status.retry} />
      {action && (
        <ServerDialog
          action={action}
          registrations={registrations.data ?? []}
          onClose={() => setAction(undefined)}
          onSaved={(text, key) => {
            setAction(undefined);
            setMessage(text);
            reloadStatus();
            if (action.kind === 'default') {
              config.retry();
              fallback.retry();
            } else {
              if (action.kind === 'add') setAdded(key);
              registrations.retry();
              probes.retry();
            }
          }}
        />
      )}
    </div>
  );
}
