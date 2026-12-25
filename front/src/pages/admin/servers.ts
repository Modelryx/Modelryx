import type {
  CadWorkerConnectionStatus,
  GeometryConversion,
  WorkerStatus,
  CadWorkload,
  EndpointLoad,
} from './types';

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
  maxConcurrentJobs?: number | null;
  /** Native CAD runtime the worker reported on its last check, such as "Autodesk Inventor 2027". */
  cadVersion?: string | null;
  geometryConversion?: GeometryConversion | null;
  probeMs?: number;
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
  /** The CAD software (or geometry kernel) version, separate from the worker's own version. */
  cadVersion?: string | null;
  conversion?: GeometryConversion | null;
  checked?: string | null;
  detail?: string | null;
  registration?: ExternalWorker;
  probe?: ExternalWorkerStatus;
  fallback?: CadWorkerConnectionStatus;
  heartbeat?: WorkerStatus;
  load?: EndpointLoad;
  limit?: number;
  share?: number;
  duplicate?: boolean;
  superseded?: boolean;
};

const endpoint = (url: string) => url.replace(/\/+$/, '');
export function serverRows(
  registrations: ExternalWorker[],
  probes: ExternalWorkerStatus[],
  queue: WorkerStatus[],
  fallback?: CadWorkerConnectionStatus,
  workload?: CadWorkload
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
      cadVersion: probe?.cadVersion,
      conversion: probe?.geometryConversion,
      checked: enabled ? probe?.checkedAt : null,
      detail: probe?.detail,
      registration,
      probe,
    };
  });
  if (fallback?.url) {
    const url = fallback.url;
    const matching = rows.find((row) => row.url && endpoint(row.url) === endpoint(url));
    if (matching) {
      matching.fallback = fallback;
      matching.cadVersion ??= fallback.cad_version;
      matching.conversion ??= fallback.geometry_conversion;
    } else {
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
        cadVersion: fallback.cad_version,
        conversion: fallback.geometry_conversion,
        checked: fallback.checked_at,
        detail: fallback.detail,
        fallback,
      });
    }
  }
  // Calculate shares before any UI filtering. Multiple aliases of one endpoint
  // must never inflate its contribution to a CAD system.
  const byUrl = new Map(workload?.endpoints.map((load) => [endpoint(load.url), load]));
  const totals = new Map<string, number>();
  const seen = new Set<string>();
  const enabled = new Map<string, ServerRow>();
  for (const row of rows) {
    if (!row.url) continue;
    const url = endpoint(row.url);
    row.load = byUrl.get(url);
    row.limit = row.probe?.maxConcurrentJobs ?? row.fallback?.max_concurrent_jobs ?? undefined;
    if (row.registration?.enabled) {
      const key = url.toLowerCase();
      const previous = enabled.get(key);
      if (previous) previous.duplicate = row.duplicate = true;
      enabled.set(key, row);
    }
    if (!row.load || seen.has(url)) continue;
    seen.add(url);
    totals.set(row.system, (totals.get(row.system) ?? 0) + row.load.succeeded_24h);
  }
  for (const row of rows) {
    if (row.source === 'Default') {
      row.superseded = rows.some(
        (peer) => peer.system === row.system && peer.registration?.enabled
      );
    }
    const total = totals.get(row.system);
    if (row.load && total) row.share = row.load.succeeded_24h / total;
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
      cadVersion: heartbeat.application_version,
      checked: heartbeat.last_heartbeat_at,
      detail: heartbeat.detail,
      heartbeat,
    });
  }
  return rows;
}
export function needsAttention(row: ServerRow) {
  return (
    !!row.duplicate ||
    ['OFFLINE', 'CHANGED', 'UNKNOWN'].includes(row.availability) ||
    (row.availability === 'ONLINE' && row.conversion?.status === 'UNAVAILABLE') ||
    row.heartbeat?.status === 'DEGRADED' ||
    row.heartbeat?.compatibility_state === 'INCOMPATIBLE' ||
    row.fallback?.processing_readiness === 'NOT_READY' ||
    row.fallback?.availability === 'OFFLINE'
  );
}
