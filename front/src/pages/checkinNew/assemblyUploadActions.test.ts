import { expect, it, vi } from 'vitest';
import { api } from '../../workflow-api';
import { createAssemblyUploadActions } from './assemblyUploadActions';
import type { FileEntry } from './model';

vi.mock('../../workflow-api', () => ({ api: vi.fn() }));

it('omits an unavailable placement from the staging proposal and preserves a reported transform', async () => {
  const paths = ['ptu_asm1.asm', 'ptu_asm2.asm', 'ptu_part.prt'];
  const files: FileEntry[] = paths.map((path, index) => ({
    file: new File([], path),
    logicalPath: path,
    sha256: null,
    status: 'ready',
    isDuplicate: false,
    itemNumber: `CAD-${index}`,
    itemName: path,
    description: '',
    revision: 'A',
    category: '',
    uploadProgress: 0,
    documentType: path.endsWith('.asm') ? 'ASSEMBLY' : 'PART',
  }));
  const stage = {
    snapshot_version: 1,
    files: paths.map((path, index) => ({
      id: `file-${index}`,
      logical_path: path,
      state: 'VERIFIED',
    })),
  };
  const transform = [1, 0, 0, 20, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  vi.mocked(api)
    .mockResolvedValueOnce(stage)
    .mockResolvedValueOnce(stage)
    .mockResolvedValueOnce({ progress_percent: 100 });
  const actions = createAssemblyUploadActions({
    files,
    mainFileName: paths[0],
    updateEntry: vi.fn(),
    reviewIdentities: async () => true,
    stagingId: 'stage',
    setFiles: vi.fn(),
    setCommittedItemId: vi.fn(),
    setCommitMessage: vi.fn(),
    targetItemNumber: '',
    targetItemName: '',
    dependencyReport: {
      document_type: 'ASSEMBLY',
      root_file: paths[0],
      root_logical_path: paths[0],
      files: paths.map((logical_path, index) => ({ logical_path, is_root: index === 0 })),
      missing_references: [],
      references: [
        { parent_logical_path: paths[0], child_logical_path: paths[1], transform: null },
        { parent_logical_path: paths[0], child_logical_path: paths[2], transform },
      ],
    },
    setStagingSnapshotVersion: vi.fn(),
    targetItemId: null,
    targetRevisionId: null,
    uploadProjectId: '',
  });

  await actions.uploadAssembly();

  const proposal = vi.mocked(api).mock.calls.find(([path]) => path === '/staging/stage/proposal');
  expect(proposal).toBeDefined();
  const { bom } = JSON.parse(JSON.stringify(proposal?.[2]));
  expect(bom).toHaveLength(2);
  expect(bom[0]).not.toHaveProperty('transform');
  expect(bom[1].transform).toEqual(transform);
  expect(api).toHaveBeenCalledWith('/staging/stage/submit', 'POST');
});
