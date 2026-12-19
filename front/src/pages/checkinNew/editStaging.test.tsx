import { renderHook, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { StagingResult } from './model';
import { stageEditCadFile } from './stageEditCadFile';
import { useCheckinWorkflowController } from './useCheckinWorkflowController';

afterEach(() => vi.unstubAllGlobals());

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
