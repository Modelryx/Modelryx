import { act, render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { OperationsPanel } from './OperationsPanel';
import { needsAttention, serverRows, type ExternalWorkerStatus } from './servers';

const workers = ['inventor-a', 'inventor-b', 'nx-01'].map((id, i) => ({
  id,
  url: 'http://' + id + ':8090',
  enabled: i !== 2,
  capabilities: {
    cadSystem: i === 2 ? 'NX' : 'Inventor',
    workerName: id + ' worker',
    workerVersion: '3.' + i,
    sourceExtensions: ['ipt'],
    documentKinds: ['part'],
    outputRoles: ['metadata'],
  },
}));
const probes: ExternalWorkerStatus[] = workers.map((row, i) => ({
  ...row,
  cadSystem: row.capabilities.cadSystem,
  availability: i === 2 ? 'DISABLED' : i === 1 ? 'OFFLINE' : 'ONLINE',
  checkedAt: '2026-12-01T12:00Z',
  detail: i === 1 ? 'Connection failed' : null,
}));

function setup(failProbes = false, overrides: Record<string, unknown> = {}) {
  const requests = vi.fn(async (url: string, options?: RequestInit) => {
    const endpoints: Record<string, unknown> = {
      '/operations/status': { status: 'ok', workers: [], checkout_notification_health: 'HEALTHY' },
      '/admin/cad-workers': { worker_url: null },
      '/admin/cad-workers/status': { worker: { url: null } },
      '/admin/external-workers': workers,
      '/admin/external-workers/status': probes,
      ...overrides,
    };
    const path = Object.keys(endpoints).find((key) => url.endsWith(key));
    if (failProbes && path === '/admin/external-workers/status')
      return new Response('Unavailable', { status: 503 });
    return new Response(JSON.stringify(path ? endpoints[path] : (options?.body ?? {})), {
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', requests);
  render(<OperationsPanel />);
  return { requests, user: userEvent.setup() };
}

it('labels STEP and offline FreeCAD rows while keeping the machine ID in details', async () => {
  const { user } = setup(false, {
    '/operations/status': {
      status: 'ok',
      checkout_notification_health: 'HEALTHY',
      workers: [
        {
          worker_type: 'STEP',
          machine_name: '8ec07f4b2fca',
          configured_url: 'http://step:8091',
          availability: 'ONLINE',
          compatibility_state: 'COMPATIBLE',
          capabilities: {},
        },
      ],
    },
    '/admin/cad-workers/status': {
      worker: {
        url: 'http://freecad:8090',
        cad_system: 'worker',
        availability: 'OFFLINE',
        configuration_source: 'ENVIRONMENT_DEFAULT',
        processing_readiness: 'UNKNOWN',
        capabilities: {},
      },
    },
  });
  const table = within(await screen.findByRole('table', { name: 'CAD servers' }));
  const freecad = await table.findByRole('row', { name: /FreeCAD.*Default.*FreeCAD.*Offline/ });
  expect(freecad).toBeVisible();
  expect(within(freecad).getByText('http://freecad:8090')).toBeVisible();
  expect(table.getByText('http://step:8091')).toBeVisible();
  expect(table.queryByText('8ec07f4b2fca')).toBeNull();
  await user.click(await table.findByText('step'));
  expect(within(screen.getByRole('complementary')).getByText('8ec07f4b2fca')).toBeVisible();
});

it('sorts registered servers by address and finds a server by its URL', async () => {
  const { user } = setup();
  const table = within(await screen.findByRole('table', { name: 'CAD servers' }));
  const sort = table.getByRole('button', { name: 'Server address' });
  await user.click(sort);
  await user.click(sort);
  expect(within(table.getAllByRole('row')[1]).getByText(workers[2].url)).toBeVisible();
  await user.type(screen.getByRole('searchbox'), 'inventor-b:8090');
  expect(table.getAllByRole('row')).toHaveLength(2);
  expect(table.getByText(workers[1].url)).toBeVisible();
});

it('selects servers by ID and keeps selection across refreshes and sorting', async () => {
  const { user } = setup();
  await user.click(await screen.findByRole('button', { name: /inventor-b/ }));
  const details = within(screen.getByRole('complementary', { name: 'Server details' }));
  expect(details.getByText('Connection failed')).toBeVisible();
  expect(details.getByText(workers[1].url)).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Server' }));
  await user.click(screen.getByRole('button', { name: 'Refresh' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled());
  expect(details.getByText(workers[1].url)).toBeVisible();
  await user.selectOptions(screen.getByLabelText('CAD system'), 'Inventor');
  expect(screen.queryByRole('button', { name: /nx-01/ })).toBeNull();
  await user.click(screen.getByRole('button', { name: /Needs attention/ }));
  expect(screen.queryByRole('button', { name: /inventor-a/ })).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Close server details' }));
  expect(screen.queryByRole('complementary')).toBeNull();
});

it('requires confirmation and sends only the selected registration for disabling', async () => {
  const { requests, user } = setup();
  await user.click(await screen.findByRole('button', { name: /inventor-b/ }));
  await user.click(screen.getByRole('button', { name: 'Disable' }));
  expect(requests.mock.calls.every(([, options]) => options?.method !== 'PUT')).toBe(true);
  await user.click(screen.getByRole('button', { name: 'Disable server' }));
  const call = requests.mock.calls.find(([, options]) => options?.method === 'PUT');
  expect(call?.[0]).toMatch(/\/admin\/external-workers\/inventor-b$/);
  expect(JSON.parse(String(call?.[1]?.body))).toEqual({ url: workers[1].url, enabled: false });
});

it('keeps registered servers available for inspection when checks fail', async () => {
  const { user } = setup(true);
  await screen.findByRole('alert');
  await user.click(await screen.findByRole('button', { name: /inventor-a/ }));
  expect(within(screen.getByRole('complementary')).getByText('Unknown')).toBeVisible();
  expect(screen.getByRole('button', { name: /nx-01/ })).toBeVisible();
});

it('keeps one row for a shared default endpoint and discards stale probe results', () => {
  const rows = serverRows(workers, [{ ...probes[0], url: 'http://old-host' }], [], {
    cad_system: 'Inventor',
    url: workers[0].url + '/',
    availability: 'ONLINE',
    configuration_source: 'ADMIN_OVERRIDE',
    checked_at: '2026-12-01T12:00Z',
    capabilities: {},
    processing_readiness: 'READY',
    readiness_code: null,
    readiness_detail: null,
    detail: null,
  });
  expect(rows).toHaveLength(3);
  expect(rows[0].fallback).toBeDefined();
  expect(rows[0].availability).toBe('UNKNOWN');
  expect(rows[2].availability).toBe('DISABLED');
});

const emptyQueue = {
  pending: 0,
  running: 0,
  waiting_for_worker: 0,
  succeeded_24h: 0,
  failed_24h: 0,
};
const workload = {
  sampled_at: '2026-12-01T12:00Z',
  native: { pending: 5, running: 2, waiting_for_worker: 3, succeeded_24h: 20, failed_24h: 1 },
  step: emptyQueue,
  other: emptyQueue,
  endpoints: workers.slice(0, 2).map((w, i) => ({
    url: w.url + '/',
    occupied_slots: i === 0 ? 2 : 0,
    succeeded_24h: i === 0 ? 15 : 5,
    last_success_24h: '2026-12-01T11:30Z',
  })),
};

it('compares slots and completions across peers and retains the full share after filtering', async () => {
  const { user } = setup(false, {
    '/operations/status': {
      status: 'ok',
      workers: [],
      checkout_notification_health: 'HEALTHY',
      cad_workload: workload,
    },
    '/admin/external-workers/status': probes.map((probe, i) => ({
      ...probe,
      maxConcurrentJobs: i === 0 ? 2 : null,
    })),
  });
  const table = within(await screen.findByRole('table', { name: 'CAD servers' }));
  await table.findByText('2 / 2');
  expect(table.getByText('75%')).toBeVisible();
  expect(table.getByText('25%')).toBeVisible();
  expect(screen.getByText('3 jobs waiting for CAD workers')).toBeVisible();
  const queue = within(screen.getByRole('table', { name: 'Processing workload' }));
  expect(queue.getByRole('row', { name: 'Native CAD 5 3 2 20 1' })).toBeVisible();
  await user.click(table.getByRole('button', { name: /Done/ }));
  expect(table.getAllByRole('row')[1]).toHaveTextContent('inventor-b');
  await user.type(screen.getByRole('searchbox'), 'inventor-a');
  expect(table.getByText('75%')).toBeVisible();
  await user.click(table.getByRole('button', { name: /inventor-a/ }));
  expect(screen.getByText('75% of Inventor')).toBeVisible();
});

it('does not inflate totals for duplicate addresses or count queue heartbeats as reservations', () => {
  const rows = serverRows(
    [...workers, { ...workers[0], id: 'alias' }],
    probes,
    [],
    undefined,
    workload
  );
  expect(rows[0].share).toBe(0.75);
  expect(rows[3].share).toBe(0.75);
  expect(needsAttention(rows[0])).toBe(true);
  expect(rows[1].limit).toBeUndefined();
  expect(rows[2].load).toBeUndefined();
});

it('refreshes the whole dashboard together and pauses when hidden or switched off', async () => {
  const { requests, user } = setup();
  const refresh = await screen.findByRole('button', { name: 'Refresh' });
  await waitFor(() => expect(refresh).toBeEnabled());
  const count = () => requests.mock.calls.length;
  const initial = count();
  expect(initial).toBe(5);
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  try {
    await act(() => vi.advanceTimersByTimeAsync(31000));
    expect(count()).toBe(initial);
    hidden.mockReturnValue(false);
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(count()).toBe(initial * 2);
    await act(() => vi.advanceTimersByTimeAsync(31000));
    expect(count()).toBe(initial * 3);
  } finally {
    hidden.mockRestore();
    vi.useRealTimers();
  }
  await user.selectOptions(screen.getByLabelText('Auto-refresh'), '0');
  await act(async () => {
    document.dispatchEvent(new Event('visibilitychange'));
  });
  expect(count()).toBe(initial * 3);
});

it('shows the CAD version each server reports, separate from the worker version', async () => {
  const { user } = setup(false, {
    '/operations/status': {
      status: 'ok',
      checkout_notification_health: 'HEALTHY',
      workers: [
        {
          worker_type: 'STEP',
          machine_name: '8ec07f4b2fca',
          configured_url: 'http://step:8091',
          availability: 'ONLINE',
          worker_version: '2.0.0',
          application_version: 'OpenCascade 8.0.1',
          adapter_version: 'pythonOCC 8.0.1.2',
          compatibility_state: 'COMPATIBLE',
          capabilities: {},
        },
      ],
    },
    '/admin/external-workers/status': probes.map((probe, i) => ({
      ...probe,
      cadVersion: i === 0 ? 'Autodesk Inventor 2027' : null,
    })),
  });
  const table = within(await screen.findByRole('table', { name: 'CAD servers' }));
  await user.click(await table.findByRole('button', { name: /inventor-a/ }));
  const facts = () => document.querySelector('.server-facts') as HTMLElement;
  expect(within(facts()).getByText('Autodesk Inventor 2027')).toBeVisible();
  expect(within(facts()).getByText('3.0')).toBeVisible();
  await user.click(table.getByRole('button', { name: /^step/ }));
  expect(within(facts()).getByText('OpenCascade 8.0.1')).toBeVisible();
  expect(within(facts()).getByText('pythonOCC 8.0.1.2')).toBeVisible();
  expect(within(facts()).queryByText(/Python 3/)).toBeNull();
});

it('shows an online server that cannot reach the STEP server', async () => {
  const conversion = (status: string, detail: string | null = null) => ({ status, detail });
  const { user } = setup(false, {
    '/admin/external-workers/status': probes.map((probe, i) => ({
      ...probe,
      geometryConversion:
        i === 0 ? conversion('UNAVAILABLE', 'the STEP server at http://step:8080 is gone.') : null,
    })),
  });
  const table = within(await screen.findByRole('table', { name: 'CAD servers' }));
  const row = (await table.findByRole('button', { name: /inventor-a/ })).closest('tr')!;
  expect(row).toHaveTextContent('No 3D previews');
  expect(within(row).getByLabelText('Needs attention')).toBeVisible();
  await user.click(table.getByRole('button', { name: /inventor-a/ }));
  expect(
    screen.getByText(/3D previews are unavailable because the STEP server at http:\/\/step:8080/)
  ).toBeVisible();
});

it('needs no attention when 3D previews work or are not reported', () => {
  const [available, unreported] = [
    { geometryConversion: { status: 'AVAILABLE' as const, detail: null } },
    {},
  ].map((extra) => serverRows(workers, [{ ...probes[0], ...extra }], [])[0]);
  expect(needsAttention(available)).toBe(false);
  expect(needsAttention(unreported)).toBe(false);
});

it('says an online server has not reported its CAD version yet', () => {
  const rows = serverRows(workers, probes, []);
  expect(rows[0].cadVersion).toBeUndefined();
  const reported = serverRows(
    workers,
    probes.map((probe) => ({ ...probe, cadVersion: 'Siemens NX 2406' })),
    []
  );
  expect(reported[0].cadVersion).toBe('Siemens NX 2406');
});

const backup = {
  detail: '',
  last_run_at: '2026-12-20T02:00:00Z',
  last_success_at: '2026-12-19T02:00:00Z',
  size_bytes: 1024 ** 3,
  copied: 'encrypted',
  last_drill_at: null,
};
const withBackup = (values: object) =>
  setup(false, {
    '/operations/status': {
      status: 'attention',
      workers: [],
      checkout_notification_health: 'HEALTHY',
      backup: { ...backup, ...values },
    },
  });

it('says why the last backup failed', async () => {
  withBackup({ health: 'FAILED', detail: 'The copy folder is missing.' });
  const section = within(await screen.findByRole('region', { name: /Backups/ }));
  expect(section.getByRole('alert')).toHaveTextContent(
    'The last backup failed. The copy folder is missing.'
  );
  expect(section.getByText('1.0 GB')).toBeVisible();
  expect(section.getByText('Encrypted')).toBeVisible();
  expect(section.getByText('Never')).toBeVisible();
  expect(screen.getByText('Backup failed')).toBeVisible();
});

it('explains how to set up backups when none are scheduled', async () => {
  withBackup({ health: 'NOT_SET_UP' });
  const section = within(await screen.findByRole('region', { name: /Backups/ }));
  expect(section.getByText(/modelryx_backup.py schedule/)).toBeVisible();
  expect(section.queryByRole('alert')).toBeNull();
});
