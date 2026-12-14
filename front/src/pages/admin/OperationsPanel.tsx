import { useEffect, useState } from 'react';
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
} from 'lucide-react';
import { api } from '../../api';
import { Button } from '../../components/Button';
import { useResource } from '../../components/ResourceState';
import { readable, shortDate } from '../../components/ListTools';
import { ServerDialog, type ServerAction } from './ExternalWorkers';
import { ServerList } from './ServerList';
import { serverRows, type ExternalWorker, type ExternalWorkerStatus } from './servers';
import type { CadWorkerSettings, CadWorkerStatus, CheckoutNotificationRun, Status } from './types';
import './Operations.css';

function bytes(amount?: number | null) {
  if (amount == null) return '—';
  return amount >= 1024 ** 3
    ? (amount / 1024 ** 3).toFixed(1) + ' GB'
    : (amount / 1024 ** 2).toFixed(1) + ' MB';
}

function SystemMetrics({ status }: { status?: Status }) {
  const metrics = [
    {
      icon: Activity,
      label: 'System',
      value:
        status?.status === 'ok' ? 'Healthy' : status?.status ? readable(status.status) : undefined,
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
          <dd>{value ?? '—'}</dd>
        </div>
      ))}
    </dl>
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
  const { retry: checkDefault, loading: checking } = fallback;
  useEffect(() => {
    if (checking) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) checkDefault();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [checkDefault, checking]);
  const refresh = () => {
    setMessage('');
    for (const { resource } of resources) resource.retry();
  };
  const loading = resources.some(({ resource }) => resource.loading);
  const canEdit = !!registrations.data && !registrations.loading && !registrations.error;
  const canEditDefault = !!config.data && !config.loading && !config.error;
  const rows = serverRows(
    registrations.data ?? [],
    probes.error ? [] : (probes.data ?? []),
    status.data?.workers ?? [],
    fallback.data?.worker
  );
  return (
    <div className="admin-tab-panel operations-panel">
      <SystemMetrics status={status.data} />
      <section className="server-section" aria-labelledby="worker-health-title">
        <div className="admin-panel-heading">
          <div>
            <h2 id="worker-health-title">CAD server availability</h2>
            <p>Select a server to inspect its connection, capabilities and settings.</p>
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
          Last seen shows the latest heartbeat for each queue type and the latest direct check for
          registered and default workers.
        </p>
      </section>
      <CheckoutNotifications status={status.data} refresh={status.retry} />
      {action && (
        <ServerDialog
          action={action}
          registrations={registrations.data ?? []}
          onClose={() => setAction(undefined)}
          onSaved={(text, key) => {
            setAction(undefined);
            setMessage(text);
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
