import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { setServerUrl } from '../../config';
import { CheckinWorkflow } from './CheckinWorkflow';
import { fileSha256 } from './model';

const CONTENT = 'native part';
const match = {
  item_id: 'i9',
  item_number: 'PF-9',
  item_name: 'Old plate',
  item_type: 'PART',
  revision_id: 'r9',
  revision_code: 'A',
  duplicate_check_id: 'c1',
  duplicate_candidate_id: 'd1',
  classification: 'engineering_duplicate',
  restricted_projects: [],
  can_make_general: false,
};

async function openStage(more: object = {}, duplicates: object[] = [], content = CONTENT) {
  const stage = {
    id: 's1',
    snapshot_version: 1,
    status: 'APPROVED',
    operation: 'CREATE_ITEM',
    proposal: {},
    result: {},
    files: [
      {
        id: 'f1',
        logical_path: 'Motor plate.FCStd',
        filename: 'Motor plate.FCStd',
        byte_size: CONTENT.length,
        sha256: await fileSha256(new File([CONTENT], 'x')),
        mime_type: 'application/octet-stream',
        state: 'VERIFIED',
        upload_url: '/api/v1/staging/files/f1/content',
      },
    ],
    ...more,
  };
  const requests: Array<{ method: string; path: string; body: unknown }> = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      const path = new URL(String(input)).pathname.replace('/api/v1', '');
      requests.push({
        method,
        path,
        body: typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body,
      });
      if (path === '/staging/files/f1/content') return new Response(content);
      if (path === '/staging/s1/duplicates') return Response.json(duplicates);
      if (path === '/staging/s1/submit')
        return Response.json({ staging_id: 's1', progress_percent: 65 });
      if (path === '/staging/s1' || path === '/staging/s1/proposal') return Response.json(stage);
      if (path === '/staging/s1/reuse') return Response.json({});
      if (path === '/staging/upload-preflight')
        return Response.json({
          files: [
            {
              logical_path: 'Motor plate.FCStd',
              item_number_exists: false,
              existing_item_id: null,
              duplicates: [],
            },
          ],
        });
      if (path === '/staging/item-numbers/generate')
        return Response.json({ item_number: 'PF-100' });
      if (path === '/workers/external-formats')
        return Response.json([
          { cadSystem: 'FreeCAD', sourceExtensions: ['.fcstd'], documentKinds: ['part'] },
        ]);
      return Response.json([]);
    })
  );
  render(
    <MemoryRouter initialEntries={['/checkin?resumeStageId=s1&taskName=Motor%20plate']}>
      <CheckinWorkflow />
    </MemoryRouter>
  );
  return requests;
}

beforeEach(() => setServerUrl('http://modelryx.test'));
afterEach(() => vi.unstubAllGlobals());

describe('Check-in of a file that the server already has', () => {
  it('loads the file itself and commits it without sending it again', async () => {
    const requests = await openStage();
    expect(await screen.findByDisplayValue('PF-100')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'New Item' })).toBeInTheDocument();
    expect(screen.getByDisplayValue('Motor plate')).toBeInTheDocument();
    expect(screen.queryByText(/Select original/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open CAD File' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Commit New Item' }));
    expect(await screen.findByText(/Upload complete/)).toBeInTheDocument();
    const proposal = requests.find(({ path }) => path === '/staging/s1/proposal')?.body;
    expect(proposal).toMatchObject({
      operation: 'CREATE_ITEM',
      item: { item_number: 'PF-100', item_type: 'PART' },
      revision: { cad_system: 'FreeCAD' },
    });
    expect(requests.filter(({ method }) => method === 'PUT')).toHaveLength(1);
    expect(requests.filter(({ path }) => path === '/staging/files/f1/content')).toHaveLength(1);
  });

  it('asks about a part with the same shape, and can use it', async () => {
    const requests = await openStage({ status: 'REVIEW_REQUIRED' }, [match]);
    const choice = await screen.findByLabelText('Duplicate choice for Motor plate.FCStd');
    expect(choice).toHaveTextContent('PF-9 · Rev A · engineering duplicate');
    fireEvent.click(screen.getByRole('button', { name: 'Commit New Item' }));
    expect(await screen.findByText(/Potential duplicate found\. Choose/)).toBeInTheDocument();
    fireEvent.change(choice, { target: { value: 'r9' } });
    await waitFor(() =>
      expect(requests.find(({ path }) => path === '/duplicate-check/c1/decision')?.body).toEqual(
        expect.objectContaining({ decision: 'USE_EXISTING', candidate_id: 'd1' })
      )
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Use existing Item' }));
    await waitFor(() =>
      expect(requests.some(({ path }) => path === '/staging/s1/reuse')).toBe(true)
    );
  });

  it('can load the file again after it was removed', async () => {
    const requests = await openStage();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove file' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Load the file again' }));
    expect(await screen.findByDisplayValue('Motor plate')).toBeInTheDocument();
    expect(requests.filter(({ path }) => path === '/staging/files/f1/content')).toHaveLength(2);
  });

  it('refuses a file that is not the saved one', async () => {
    await openStage({}, [], 'other bytes');
    // Same length, other content.
    expect((await screen.findAllByText(/do not match this saved stage/)).length).toBeGreaterThan(0);
  });

  it.each([
    ['an unfinished upload', (file: object) => ({ files: [{ ...file, state: 'PENDING' }] })],
    ['a new revision', () => ({ operation: 'CREATE_REVISION' })],
    ['a check-in that is running', () => ({ result: { workflow: { state: 'RUNNING' } } })],
  ])('does not load %s by itself', async (_name, change) => {
    const file = {
      id: 'f1',
      logical_path: 'Motor plate.FCStd',
      filename: 'Motor plate.FCStd',
      byte_size: CONTENT.length,
      sha256: '0'.repeat(64),
      state: 'VERIFIED',
      upload_url: '/api/v1/staging/files/f1/content',
    };
    const requests = await openStage(change(file));
    expect(await screen.findByText('Select original file')).toBeInTheDocument();
    expect(requests.some(({ path }) => path === '/staging/files/f1/content')).toBe(false);
  });
});
