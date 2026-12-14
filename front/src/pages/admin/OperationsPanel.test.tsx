import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { OperationsPanel } from './OperationsPanel';
import { serverRows, type ExternalWorkerStatus } from './servers';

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
