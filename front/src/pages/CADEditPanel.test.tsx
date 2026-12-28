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

function renderPanel(cadSystem = 'FreeCAD', task: 'edit' | 'drawing' = 'edit') {
  render(
    <MemoryRouter>
      <CADEditPanel
        itemId="item-1"
        revisionId="rev-1"
        cadSystem={cadSystem}
        task={task}
        pollMs={5}
      />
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

  it('edits an AutoCAD title block value and unitless parameters, without material', async () => {
    const drawing = {
      features: [
        {
          id: 'parameters',
          name: 'Parameters',
          type: 'PARAMETERS',
          parameters: [{ name: 'Width', label: 'Width', value: 50, unit: null, editable: true }],
        },
        {
          id: 'title-block',
          name: 'Title block',
          type: 'TITLE_BLOCK',
          parameters: [
            { name: 'REVISION', label: 'REVISION', value: 'A', unit: null, editable: true },
          ],
        },
      ],
      material: null,
      mutation_ready: true,
    };
    const titlePlan = {
      ...plan,
      expected_value: 'A',
      new_value: 'B',
      unit: null,
      preview: { summary: 'Change title block REVISION from "A" to "B"' },
    };
    const calls = stubServer(
      (url, init) =>
        url.endsWith('/cad-inspection')
          ? json(drawing)
          : url.endsWith('/session-1/plans') && init?.method === 'POST'
            ? json(titlePlan, 201)
            : undefined,
      [
        {
          worker_id: 'autocad',
          cad_system: 'autocad',
          available: true,
          operations: ['attribute.set_value', 'parameter.set_value'],
        } as never,
      ]
    );
    renderPanel('autocad');
    fireEvent.click(await screen.findByLabelText(/Title block · REVISION/));
    expect(screen.queryByLabelText(/Material/)).not.toBeInTheDocument();
    const input = screen.getByLabelText(/New REVISION/);
    expect(input).toHaveAttribute('type', 'text');
    fireEvent.change(input, { target: { value: 'A' } });
    expect(screen.getByRole('button', { name: 'Check the change' })).toBeDisabled();
    fireEvent.change(input, { target: { value: 'B' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check the change' }));
    expect(await screen.findByText(/saved drawing holds the new value/)).toBeInTheDocument();
    expect(calls.find((call) => call.url.endsWith('/plans'))?.body).toEqual({
      attribute: 'REVISION',
      text: 'B',
    });
    expect(editTargets(drawing).map((row) => [row.parameter, row.unit, row.text ?? false])).toEqual(
      [
        ['Width', null, false],
        ['REVISION', null, true],
      ]
    );
  });

  it('says what happened to the drawing of an edited part', async () => {
    stubServer((url) =>
      url.endsWith('/cad-executions/exec-1')
        ? json({
            id: 'exec-1',
            status: 'SUCCEEDED',
            error: {},
            result: {
              postconditions: {
                drawing: { status: 'kept', message: 'The drawing was changed by hand.' },
              },
            },
          })
        : undefined
    );
    renderPanel();
    fireEvent.click(await screen.findByLabelText(/Pad · Length/));
    fireEvent.change(screen.getByLabelText(/New Length/), { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check the change' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Apply in FreeCAD' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The drawing was changed by hand.');
  });

  it('does not offer a title block that the worker can only read', async () => {
    const withDrawing = {
      ...inspection,
      features: [
        ...inspection.features,
        {
          id: 'title-block',
          name: 'Title block',
          type: 'TITLE_BLOCK',
          parameters: [{ name: 'title', label: 'title', value: 'Plate', editable: true }],
        },
      ],
    };
    stubServer(
      (url) => (url.endsWith('/cad-inspection') ? json(withDrawing) : undefined),
      [
        {
          worker_id: 'freecad',
          cad_system: 'FreeCAD',
          available: true,
          operations: ['feature.parameter.set_value', 'material.set'],
        } as never,
      ]
    );
    renderPanel();
    expect(await screen.findByLabelText(/Pad · Length/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Title block/)).not.toBeInTheDocument();
  });

  it('says so when no editing worker serves this CAD system', async () => {
    stubServer(() => undefined, []);
    renderPanel();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'No FreeCAD editing worker is available.'
    );
  });
});

describe('Make drawing', () => {
  const drawingWorker = [
    {
      worker_id: 'freecad',
      cad_system: 'FreeCAD',
      available: true,
      operations: ['drawing.create', 'material.set'],
    },
  ];
  const finished = (status: string, extra: object = {}) =>
    json({ id: 'exec-1', status, error: {}, result: {}, ...extra });

  it('makes the drawing with one click and links to the review', async () => {
    // Late in the evening in America it is already the next day in UTC.
    vi.spyOn(Date.prototype, 'getFullYear').mockReturnValue(2026);
    vi.spyOn(Date.prototype, 'getMonth').mockReturnValue(11);
    vi.spyOn(Date.prototype, 'getDate').mockReturnValue(7);
    const calls = stubServer(
      (url) =>
        url.endsWith('/cad-executions/exec-1')
          ? finished('SUCCEEDED', {
              result: {
                postconditions: {
                  drawing: {
                    status: 'created',
                    not_dimensioned: ['the countersink of 1 hole'],
                  },
                },
              },
            })
          : undefined,
      drawingWorker
    );
    renderPanel('FreeCAD', 'drawing');
    fireEvent.click(await screen.findByRole('button', { name: 'Make drawing' }));
    expect(await screen.findByText('The drawing is ready for your review.')).toBeInTheDocument();
    expect(
      screen.getByText(/Without a dimension: the countersink of 1 hole\./)
    ).toBeInTheDocument();
    expect(calls.find((call) => call.url.endsWith('/plans'))?.body).toEqual({
      operation: 'drawing.create',
      date: '2026-12-07',
    });
    vi.restoreAllMocks();
    expect(calls.filter((call) => call.url.endsWith('/plan-1/confirm'))).toHaveLength(1);
    expect(screen.getByRole('link', { name: 'Review and save' })).toHaveAttribute(
      'href',
      '/items/item-1/revisions/rev-1/cad-sessions/session-1'
    );
  });

  it('gives the reason and frees the revision when the drawing is refused', async () => {
    const calls = stubServer(
      (url) =>
        url.endsWith('/session-1/plans')
          ? json({ detail: 'The file of this part already has a drawing page' }, 422)
          : undefined,
      drawingWorker
    );
    renderPanel('FreeCAD', 'drawing');
    fireEvent.click(await screen.findByRole('button', { name: 'Make drawing' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('already has a drawing page');
    expect(calls.some((call) => call.url.endsWith('/session-1/discard'))).toBe(true);
    expect(await screen.findByRole('button', { name: 'Make drawing' })).toBeEnabled();
  });

  it('shows why FreeCAD could not make the drawing', async () => {
    stubServer(
      (url) =>
        url.endsWith('/cad-executions/exec-1')
          ? finished('FAILED', { error: { message: 'this one has 2: Plate, Pin' } })
          : undefined,
      drawingWorker
    );
    renderPanel('FreeCAD', 'drawing');
    fireEvent.click(await screen.findByRole('button', { name: 'Make drawing' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('this one has 2: Plate, Pin');
  });

  it('is not offered by a worker from before drawings', async () => {
    stubServer(() => undefined);
    renderPanel('FreeCAD', 'drawing');
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot make drawings');
    expect(screen.queryByRole('button', { name: 'Make drawing' })).not.toBeInTheDocument();
  });
});

describe('A change that was started in Ask Modelryx', () => {
  const started = (final: object) => {
    let polls = 0;
    stubServer((url, init) => {
      if (url.endsWith('/cad-sessions') && (init?.method ?? 'GET') === 'GET')
        return json([{ id: 'session-1', status: 'EXECUTING', worker_id: 'freecad' }]);
      if (url.endsWith('/cad-sessions/session-1'))
        return json(++polls < 2 ? { id: 'session-1', status: 'VERIFYING' } : final);
      return undefined;
    });
    renderPanel();
  };

  it('is followed until it can be reviewed', async () => {
    started({ id: 'session-1', status: 'READY_TO_REVIEW' });
    expect(await screen.findByText(/in progress/)).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: 'Review and save' })).toHaveAttribute(
      'href',
      '/items/item-1/revisions/rev-1/cad-sessions/session-1'
    );
  });

  it('shows the reason when it fails', async () => {
    started({ id: 'session-1', status: 'FAILED', error: { message: 'this one has 2: A, B' } });
    expect(await screen.findByRole('alert')).toHaveTextContent('this one has 2: A, B');
  });
});
