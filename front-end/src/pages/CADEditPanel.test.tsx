import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CADEditPanel, editTargets } from './CADEditPanel';

const inspection = {
  features: [
    {
      id: 'Pad',
      name: 'Pad',
      type: 'EXTRUSION',
      parameters: [
        { name: 'length_mm', label: 'Length', value: 8, unit: 'mm', editable: true },
        { name: 'volumeMm3', value: 19200, unit: null, editable: false },
      ],
    },
    {
      id: 'HoleSketch',
      name: 'HoleSketch',
      type: 'SKETCH',
      parameters: [
        { name: 'Constraints[0]', label: 'HoleDiameter', value: 10, unit: 'mm', editable: true },
      ],
    },
  ],
  material: null,
  mutation_ready: true,
};
const plan = {
  id: 'plan-1',
  session_id: 'session-1',
  expected_value: 8,
  new_value: 12,
  unit: 'mm',
  preview: { summary: 'Change Pad Length from 8 mm to 12 mm' },
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

type Handler = (url: string, init?: RequestInit) => Response | undefined;

function stubServer(
  handler: Handler,
  workers = [{ worker_id: 'freecad', cad_system: 'FreeCAD', available: true }]
) {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const handled = handler(url, init);
      if (handled) return handled;
      if (url.endsWith('/cad/workers')) return json(workers);
      if (url.endsWith('/cad-inspection')) return json(inspection);
      if (url.endsWith('/cad-sessions') && method === 'GET') return json([]);
      if (url.endsWith('/cad-sessions') && method === 'POST')
        return json({ id: 'session-1', status: 'READY', worker_id: 'freecad' }, 201);
      if (url.endsWith('/session-1/plans')) return json(plan, 201);
      if (url.endsWith('/plan-1/confirm'))
        return json({ id: 'exec-1', status: 'QUEUED', error: {}, result: {} });
      if (url.endsWith('/discard')) return json({ id: 'session-1', status: 'DISCARDED' });
      return json({ detail: 'unexpected' }, 500);
    })
  );
  return calls;
}

function renderPanel() {
  render(
    <MemoryRouter>
      <CADEditPanel itemId="item-1" revisionId="rev-1" cadSystem="FreeCAD" pollMs={5} />
    </MemoryRouter>
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('Edit CAD dimensions', () => {
  it('offers only editable numeric values, with their labels', () => {
    expect(editTargets(inspection).map((row) => `${row.featureName} ${row.label}`)).toEqual([
      'Pad Length',
      'HoleSketch HoleDiameter',
    ]);
  });

  it('checks the change, applies it after confirmation, and links to the review', async () => {
    const calls = stubServer((url) =>
      url.endsWith('/cad-executions/exec-1')
        ? json({
            id: 'exec-1',
            status: 'SUCCEEDED',
            error: {},
            result: {
              comparison: { changed: { volume_mm3: { before: 18571.68, after: 28171.68 } } },
            },
          })
        : undefined
    );
    renderPanel();
    fireEvent.click(await screen.findByLabelText(/Pad · Length/));
    fireEvent.change(screen.getByLabelText(/New Length/), { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check the change' }));

    expect(await screen.findByText('Change Pad Length from 8 mm to 12 mm')).toBeInTheDocument();
    expect(calls.find((call) => call.url.endsWith('/plans'))?.body).toEqual({
      target_id: 'Pad',
      parameter: 'length_mm',
      value: 12,
      unit: 'mm',
    });
    // Checking the change prepares a plan only; nothing is applied yet.
    expect(calls.some((call) => call.url.endsWith('/confirm'))).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Apply in FreeCAD' }));
    expect(await screen.findByText(/The change worked/)).toBeInTheDocument();
    expect(screen.getByText('Volume (mm³)')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Review and save' })).toHaveAttribute(
      'href',
      '/items/item-1/revisions/rev-1/cad-sessions/session-1'
    );
    const confirm = calls.find((call) => call.url.endsWith('/plan-1/confirm'));
    expect(confirm?.body).toMatchObject({ confirmed: true });
  });

  it('shows why the CAD system refused and frees the working copy', async () => {
    const calls = stubServer((url) =>
      url.endsWith('/cad-executions/exec-1')
        ? json({
            id: 'exec-1',
            status: 'FAILED',
            error: { message: 'FreeCAD could not apply the edit: Fillet failed to rebuild' },
            result: {},
          })
        : undefined
    );
    renderPanel();
    fireEvent.click(await screen.findByLabelText(/Pad · Length/));
    fireEvent.change(screen.getByLabelText(/New Length/), { target: { value: '14' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check the change' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Apply in FreeCAD' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Fillet failed to rebuild');
    expect(
      calls.some((call) => call.method === 'POST' && call.url.endsWith('/session-1/discard'))
    ).toBe(true);
    expect(screen.getByRole('button', { name: 'Check the change' })).toBeInTheDocument();
  });

  it('says so when no editing worker serves this CAD system', async () => {
    stubServer(() => undefined, []);
    renderPanel();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'No FreeCAD editing worker is available.'
    );
  });
});
