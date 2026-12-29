import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setServerUrl } from '../config';
import { NewPartPage } from './NewPart';

vi.mock('./DraftModel', () => ({
  DraftModel: ({ modelUrl, cadSystem }: { modelUrl: string; cadSystem?: string }) => (
    <p>
      Model {modelUrl} {cadSystem}
    </p>
  ),
}));

const ready = {
  id: 'p1',
  name: 'Motor plate',
  status: 'READY',
  file_name: 'Motor plate.FCStd',
  detail: null,
  sizes: [
    { label: 'Width', value: '100 mm', assumed: false },
    { label: 'Hole: position', value: '(9, 9)', assumed: true },
  ],
  left_out: ['1 mm chamfers'],
  measured: { size_mm: [100, 60, 10.00000001], volume_mm3: 58869.027, holes: 4 },
  files: {
    source: { url: '/api/v1/part-drafts/p1/files/source' },
    model: { url: '/api/v1/part-drafts/p1/files/model' },
    preview: { url: '/api/v1/part-drafts/p1/files/preview' },
  },
  can_check_in: true,
  item_id: null,
  expires_at: '2027-01-04T10:00:00Z',
};

function Place() {
  const { pathname, search } = useLocation();
  return <p>At {pathname + search}</p>;
}

function renderPart(answer: (url: string, method: string) => Response) {
  const requests: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      requests.push(`${method} ${new URL(String(input)).pathname}`);
      return answer(String(input), method);
    })
  );
  render(
    <MemoryRouter initialEntries={['/new-parts/p1']}>
      <Routes>
        <Route path="/new-parts/:draftId" element={<NewPartPage />} />
        <Route path="*" element={<Place />} />
      </Routes>
    </MemoryRouter>
  );
  return requests;
}

beforeEach(() => setServerUrl('http://modelryx.test'));
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('New part from a description', () => {
  it('shows the model and its sizes, and continues to the check-in', async () => {
    const requests = renderPart((_url, method) =>
      Response.json(method === 'POST' ? { draft_id: 'p1', staging_id: 's1' } : ready)
    );
    expect(await screen.findByRole('heading', { name: 'Motor plate' })).toBeInTheDocument();
    expect(
      screen.getByText('Model /api/v1/part-drafts/p1/files/model FreeCAD')
    ).toBeInTheDocument();
    expect(screen.getByRole('row', { name: /Hole: position/ })).toHaveTextContent('assumed');
    expect(screen.getByText(/Not included: 1 mm chamfers/)).toBeInTheDocument();
    expect(screen.getByText('100 × 60 × 10 mm')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Continue to check-in' }));
    expect(
      await screen.findByText('At /checkin?resumeStageId=s1&taskName=Motor+plate')
    ).toBeInTheDocument();
    expect(requests).toContain('POST /api/v1/part-drafts/p1/check-in');
  });

  it('stays on the page when the check-in cannot be opened', async () => {
    renderPart((_url, method) =>
      method === 'POST'
        ? Response.json({ detail: 'The file of the part is damaged' }, { status: 409 })
        : Response.json(ready)
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Continue to check-in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The file of the part is damaged');
    expect(screen.getByRole('button', { name: 'Continue to check-in' })).toBeEnabled();
  });

  it('discards only after a question', async () => {
    let discarded = false;
    const requests = renderPart((url) => {
      if (url.endsWith('/discard')) discarded = true;
      return Response.json(
        discarded ? { ...ready, status: 'DISCARDED', files: {}, can_check_in: false } : ready
      );
    });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }));
    expect(requests).toHaveLength(1);
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(await screen.findByText('The part was discarded.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Continue to check-in' })).toBeNull();
    expect(screen.queryByText(/^Model/)).toBeNull();
  });

  it('leads to the Item after the check-in, and shows why a part failed', async () => {
    let part: object = { ...ready, status: 'CHECKED_IN', can_check_in: false, item_id: 'i1' };
    renderPart(() => Response.json(part));
    expect(await screen.findByRole('link', { name: 'Open the Item' })).toHaveAttribute(
      'href',
      '/items/i1'
    );
    expect(screen.queryByRole('button', { name: 'Discard' })).toBeNull();
    part = { ...ready, status: 'FAILED', detail: 'No solid', files: {}, can_check_in: false };
    renderPart(() => Response.json(part));
    expect(await screen.findByText('The part could not be built: No solid')).toBeInTheDocument();
  });

  it('says that a part is gone', async () => {
    renderPart(() => Response.json({ detail: 'Part draft not found' }, { status: 404 }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('deleted after a few days')
    );
  });
});
