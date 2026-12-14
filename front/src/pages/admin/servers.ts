import type { CadWorkerConnectionStatus, WorkerStatus } from './types';

export type ExternalWorker = {
  id: string;
  url: string;
  enabled: boolean;
  cadSystemLabel?: string;
  capabilities: {
    cadSystem: string;
    workerName?: string;
    workerVersion?: string;
    sourceExtensions: string[];
    documentKinds: string[];
    outputRoles: string[];
    dependencyAnalysis?: boolean;
  };
};

export type ExternalWorkerStatus = {
  id: string;
  cadSystem: string;
  cadSystemLabel?: string;
  url: string;
  availability: 'ONLINE' | 'OFFLINE' | 'DISABLED' | 'CHANGED';
  checkedAt: string;
  detail: string | null;
  capabilities?: ExternalWorker['capabilities'];
};

export type ServerRow = {
  key: string;
  name: string;
  system: string;
  source: 'Registered' | 'Default' | 'Queue';
  url?: string | null;
  availability: ExternalWorkerStatus['availability'] | 'UNKNOWN';
  version?: string | null;
  checked?: string | null;
  detail?: string | null;
  registration?: ExternalWorker;
  probe?: ExternalWorkerStatus;
  fallback?: CadWorkerConnectionStatus;
  heartbeat?: WorkerStatus;
};

const endpoint = (url: string) => url.replace(/\/+$/, '');
export function serverRows(
  registrations: ExternalWorker[],
  probes: ExternalWorkerStatus[],
  queue: WorkerStatus[],
  fallback?: CadWorkerConnectionStatus
): ServerRow[] {
  const byId = new Map(probes.map((probe) => [probe.id, probe]));
  const rows: ServerRow[] = registrations.map((registration) => {
    const { id, url, enabled, capabilities } = registration;
    const result = byId.get(id);
    // A previous probe can still be visible while a replacement endpoint is being checked.
    const probe =
      result &&
      endpoint(result.url) === endpoint(url) &&
      enabled === (result.availability !== 'DISABLED')
        ? result
        : undefined;
    return {
      key: 'registered/' + id,
      name: id,
      system: registration.cadSystemLabel || capabilities.cadSystem,
      source: 'Registered',
      url,
      availability: enabled ? (probe?.availability ?? 'UNKNOWN') : 'DISABLED',
      version: probe?.capabilities?.workerVersion ?? capabilities.workerVersion,
      checked: enabled ? probe?.checkedAt : null,
      detail: probe?.detail,
      registration,
      probe,
    };
  });
  if (fallback?.url) {
    const url = fallback.url;
    const matching = rows.find((row) => row.url && endpoint(row.url) === endpoint(url));
    if (matching) matching.fallback = fallback;
    else {
      // The default FreeCAD endpoint reports only "worker" when its probe fails.
      const system =
        fallback.cad_system_label ||
        (['worker', 'freecad'].includes(fallback.cad_system.toLowerCase())
          ? 'FreeCAD'
          : fallback.cad_system);
      rows.push({
        key: 'default',
        name: system,
        system,
        source: 'Default',
        url,
        availability:
          fallback.availability === 'NOT_CONFIGURED' ? 'UNKNOWN' : fallback.availability,
        version: String(fallback.capabilities.workerVersion ?? '—'),
        checked: fallback.checked_at,
        detail: fallback.detail,
        fallback,
      });
    }
  }
  for (const heartbeat of queue) {
    rows.push({
      key: 'queue/' + heartbeat.worker_type,
      source: 'Queue',
      name:
        heartbeat.worker_type === 'STEP'
          ? 'step'
          : heartbeat.machine_name || heartbeat.worker_type + ' queue',
      system: heartbeat.worker_type,
      url: heartbeat.configured_url,
      availability: heartbeat.availability,
      version: heartbeat.worker_version,
      checked: heartbeat.last_heartbeat_at,
      detail: heartbeat.detail,
      heartbeat,
    });
  }
  return rows;
}
export function needsAttention(row: ServerRow) {
  return (
    ['OFFLINE', 'CHANGED', 'UNKNOWN'].includes(row.availability) ||
    row.heartbeat?.status === 'DEGRADED' ||
    row.heartbeat?.compatibility_state === 'INCOMPATIBLE' ||
    row.fallback?.processing_readiness === 'NOT_READY' ||
    row.fallback?.availability === 'OFFLINE'
  );
}
