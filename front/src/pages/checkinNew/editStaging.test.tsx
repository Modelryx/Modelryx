import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { zipSync, strToU8 } from 'fflate';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { StagingResult } from './model';
import * as model from './model';
import { CheckinWorkflow } from './CheckinWorkflow';
import { stageEditCadFile } from './stageEditCadFile';
import { useCheckinWorkflowController } from './useCheckinWorkflowController';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderEdit() {
  const stage = {
    id: 'stage',
    snapshot_version: 1,
    base_revision_id: 'rev',
    base_snapshot_id: 'latest',
    files: [],
    proposal: {
      item: { item_type: 'ASSEMBLY', item_number: 'assembly' },
      revision: { revision_code: 'A' },
      destination: { base_snapshot_id: 'latest', source_snapshot_id: 'earlier' },
      artifacts: [],
    },
  };
  const requests = vi.fn(async (url: string, init: RequestInit) => {
    if (url.endsWith('/edit') || url.endsWith('/ready')) return Response.json(stage);
    if (url.endsWith('/bom?snapshot_id=earlier')) return Response.json({ occurrences: [] });
    if (url.endsWith('/where-used')) return Response.json({ items: [], warnings: [] });
    if (url.endsWith('/validate')) return Response.json({ status: 'PASSED', findings: [] });
    if (url.endsWith('/commit')) return Response.json({ item_id: 'item', revision_id: 'rev' });
    if (url.endsWith('/files')) return Response.json({ detail: 'Staging failed' }, { status: 409 });
    if (init.method === 'DELETE') return new Response(null, { status: 204 });
    return Response.json([]);
  });
  vi.stubGlobal('fetch', requests);
  render(
    <MemoryRouter initialEntries={['/?mode=edit&itemId=item&revisionId=rev&itemType=ASSEMBLY']}>
      <CheckinWorkflow />
    </MemoryRouter>
  );
  return requests;
}

it('distinguishes a resumed restore from the checkout and stops loading after cancel', async () => {
  const user = userEvent.setup();
  const requests = renderEdit();
  expect(await screen.findByText(/Restoring snapshot earlier/)).toBeVisible();
  expect(screen.getByText(/Base snapshot latest/)).toBeVisible();
  expect(requests.mock.calls.some(([url]) => url.endsWith('/metadata'))).toBe(false);
  await user.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(await screen.findByText(/checkout was released/)).toBeVisible();
  expect(screen.queryByText(/Creating the staging session/)).toBeNull();
  expect(screen.queryByText(/Restoring snapshot/)).toBeNull();
});

it('shows processing and removes edit actions after a successful commit', async () => {
  const user = userEvent.setup();
  renderEdit();
  await user.click(await screen.findByRole('button', { name: 'Review changes' }));
  await user.click(screen.getByRole('button', { name: 'Commit all changes' }));
  expect(await screen.findByRole('link', { name: 'Open committed revision' })).toHaveAttribute(
    'href',
    '/items/item/revisions/rev'
  );
  expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Review changes' })).toBeNull();
  expect(screen.queryByText(/Checkout acquired/)).toBeNull();
});

it('reports a failed CAD import without a contradictory success message', async () => {
  const user = userEvent.setup();
  renderEdit();
  vi.spyOn(model, 'fileSha256').mockResolvedValue('digest');
  const manifest = {
    schemaVersion: 2,
    revisionId: 'rev',
    root: { path: 'part.step' },
    files: [{ path: 'part.step', byteSize: 1, sha256: 'digest' }],
  };
  const bytes = zipSync({
    'manifest.json': strToU8(JSON.stringify(manifest)),
    'part.step': strToU8('a'),
  });
  const file = new File([bytes], 'part.zip', { type: 'application/zip' });
  Object.defineProperty(file, 'arrayBuffer', { value: async () => bytes.buffer });
  await user.upload(await screen.findByLabelText('Import CAD package'), file);
  expect(await screen.findByRole('alert')).toHaveTextContent('Staging failed');
  expect(screen.queryByText(/Imported and verified/)).toBeNull();
});

describe('assembly edit source', () => {
  it.each([
    ['current', '', null, ''],
    ['historical', '&sourceSnapshotId=v1', 'v1', '?snapshot_id=v1'],
    ['resumed', '', 'v1', '?snapshot_id=v1'],
  ])('loads the %s BOM', async (_, search, source, query) => {
    const edit = '/items/item/revisions/rev';
    const fetchMock = vi.fn(async (input: string, _init: RequestInit) => {
      const url = String(input);
      if (url.endsWith(edit + '/edit')) {
        return Response.json({
          id: 'stage',
          snapshot_version: 1,
          files: [],
          retained_artifacts: [],
          proposal: {
            item: { item_type: 'ASSEMBLY' },
            destination: { base_snapshot_id: 'v2', source_snapshot_id: source },
          },
        });
      }
      if (url.endsWith(edit + '/bom' + query)) {
        return Response.json({ occurrences: [{ instance_name: 'Bracket' }] });
      }
      return Response.json([]);
    });
    vi.stubGlobal('fetch', fetchMock);
    const route = '/?mode=edit&itemId=item&revisionId=rev&itemType=ASSEMBLY' + search;
    const { result } = renderHook(() => useCheckinWorkflowController(), {
      wrapper: ({ children }) => <MemoryRouter initialEntries={[route]}>{children}</MemoryRouter>,
    });
    await waitFor(() =>
      expect(result.current.editOccurrences).toEqual([{ instance_name: 'Bracket' }])
    );
    const request = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/edit'));
    expect(JSON.parse(String(request?.[1].body)).source_snapshot_id).toBe(
      search ? source : undefined
    );
  });
});

it('cancels an edit on the second try after one child could not be cancelled', async () => {
  const occurrence = (id: string) => ({
    instance_name: id,
    child_item: { id: `item-${id}`, item_type: 'PART' },
    child_revision: { id: `rev-${id}`, checkout_status: 'AVAILABLE' },
  });
  const cancelled = new Set<string>();
  let refuse = true;
  const fetchMock = vi.fn(async (input: string, init: RequestInit) => {
    const url = String(input);
    const id = url.split('/').pop() ?? '';
    if (init.method === 'DELETE') {
      if (cancelled.has(id)) return Response.json({ detail: 'Not safely' }, { status: 409 });
      if (id === 'stage-b' && refuse)
        return Response.json({ detail: 'Try again' }, { status: 503 });
      cancelled.add(id);
      // The answer for the assembly itself is lost once.
      if (id === 'stage' && cancelled.size === 3 && !refuse) {
        refuse = true;
        return Response.json({ detail: 'Bad gateway' }, { status: 502 });
      }
      return new Response(null, { status: 204 });
    }
    if (url.includes('/revisions/rev-'))
      return Response.json({ id: `stage-${url.split('/rev-')[1][0]}`, files: [] });
    if (url.endsWith('/edit')) {
      return Response.json({
        id: 'stage',
        snapshot_version: 1,
        base_revision_id: 'rev',
        files: [],
        proposal: {},
      });
    }
    if (url.endsWith('/staging/stage')) return Response.json({ id: 'stage', status: 'CANCELLED' });
    if (url.includes('/bom'))
      return Response.json({ occurrences: [occurrence('a'), occurrence('b')] });
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetchMock);
  const { result } = renderHook(() => useCheckinWorkflowController(), {
    wrapper: ({ children }) => (
      <MemoryRouter initialEntries={['/?mode=edit&itemId=item&revisionId=rev&itemType=ASSEMBLY']}>
        {children}
      </MemoryRouter>
    ),
  });
  await waitFor(() => expect(result.current.editOccurrences).toHaveLength(2));
  for (const row of [...result.current.editOccurrences]) {
    await act(() => result.current.checkoutChild(row));
  }
  expect(Object.keys(result.current.childEditSessions)).toEqual(['rev-a', 'rev-b']);

  await act(() => result.current.cancelEdit());
  expect(result.current.editStagingError).toBe('Try again');
  expect(Object.keys(result.current.childEditSessions)).toEqual(['rev-b']);
  expect(cancelled).toEqual(new Set(['stage-a']));

  refuse = false;
  await act(() => result.current.cancelEdit());
  expect(result.current.editStagingError).toBe('Bad gateway');
  await act(() => result.current.cancelEdit());
  expect(result.current.editStagingError).toBe('');
  expect(result.current.editStaging).toBeNull();
});

describe('replacing staged CAD', () => {
  const old = {
    id: 'old',
    filename: 'part.step',
    logical_path: 'part.step',
    byte_size: 1,
    sha256: 'hash',
    mime_type: 'application/octet-stream',
    state: 'VERIFIED',
    upload_url: '/old',
  };
  const primary = {
    client_artifact_id: 'original',
    artifact_type: 'STEP',
    name: 'part',
    classification: 'AUTHORITATIVE',
    relation_type: 'SPECIFICATION',
    sequence: 0,
    is_primary: true,
    files: [{ staged_file_id: old.id, role: 'PRIMARY', reference_name: 'PRIMARY' }],
  };
  const child = {
    ...primary,
    owner_staged_file_id: 'child',
    client_artifact_id: 'child',
    files: [],
  };
  const stage: StagingResult = {
    id: 'stage',
    snapshot_version: 2,
    status: 'PREPARING',
    files: [old],
    retained_artifacts: [],
    duplicate_check: { id: 'check', candidates: [] },
    proposal: { artifacts: [primary, child] },
  };
  const file = new File(['a'], 'part.step');
  // jsdom's Blob lacks arrayBuffer in some versions.
  Object.defineProperty(file, 'slice', {
    value: () => ({ arrayBuffer: async () => new Uint8Array([97]).buffer }),
  });

  function mockUpload(status: number) {
    const fetchMock = vi.fn(async (input: string, init: RequestInit) => {
      if (String(input).endsWith('/files')) {
        const added = { ...old, ...JSON.parse(String(init.body)), id: 'new', upload_url: '/new' };
        return Response.json({ ...stage, snapshot_version: 3, files: [old, added] });
      }
      if (String(input).endsWith('/new')) return Response.json({}, { status });
      return Response.json({ ...stage, snapshot_version: 4 });
    });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  it.each(['part', 'part.', '.step'])(
    'rejects %s before staging a file without an extension',
    async (name) => {
      const fetchMock = mockUpload(200);
      await expect(stageEditCadFile(stage, new File([], name), 'PART', vi.fn())).rejects.toThrow(
        'file extension'
      );
      expect(fetchMock).not.toHaveBeenCalled();
    }
  );

  it('uses a temporary path for the same name and only replaces the root primary', async () => {
    const fetchMock = mockUpload(200);
    await stageEditCadFile(stage, file, 'PART', vi.fn());
    const manifest = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(manifest.logical_path).toMatch(/^.+\/part\.step$/);
    expect(manifest.filename).toBe(file.name);
    const proposal = JSON.parse(String(fetchMock.mock.calls[2][1].body));
    expect(proposal.replace_primary_file_id).toBe('old');
    expect(proposal.expected_snapshot_version).toBe(3);
    expect(proposal.artifacts[0]).toEqual(child);
    expect(proposal.artifacts[1].files[0].staged_file_id).toBe('new');
  });

  it('leaves out the save number of a Creo file', async () => {
    const fetchMock = mockUpload(200);
    const numbered = new File(['part'], 'bracket.prt.3');
    await stageEditCadFile(stage, numbered, 'PART', vi.fn()).catch(() => undefined);
    const manifest = JSON.parse(String(fetchMock.mock.calls[0][1].body));
    expect(manifest.filename).toBe('bracket.prt');
    expect(manifest.logical_path).toBe('bracket.prt');
    expect(manifest.byte_size).toBe(4);
  });

  it('removes only the failed upload and refreshes the version for retry', async () => {
    const fetchMock = mockUpload(422);
    const rollback = vi.fn();
    await expect(stageEditCadFile(stage, file, 'PART', rollback)).rejects.toThrow('Upload failed');
    expect(fetchMock).toHaveBeenLastCalledWith(
      expect.stringContaining('/staging/stage/files/new?expected_snapshot_version=3'),
      expect.objectContaining({ method: 'DELETE' })
    );
    expect(rollback).toHaveBeenCalledWith({ ...stage, snapshot_version: 4 });
  });
});
