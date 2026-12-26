import { beforeEach, expect, it, vi } from 'vitest';
import { api } from '../../workflow-api';
import { createAssemblyUploadActions } from './assemblyUploadActions';
import type { CadDependencyReport, FileEntry } from './model';

vi.mock('../../workflow-api', () => ({ api: vi.fn() }));
beforeEach(() => vi.mocked(api).mockReset());

/** Uploads an assembly package, with the first path as its root, and returns the proposal. */
async function proposalFor(
  paths: string[],
  references: NonNullable<CadDependencyReport['references']>
) {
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
    documentType: path.endsWith('.asm') ? 'ASSEMBLY' : path.endsWith('.drw') ? 'DRAWING' : 'PART',
  }));
  const stage = {
    snapshot_version: 1,
    files: paths.map((path, index) => ({
      id: `file-${index}`,
      logical_path: path,
      state: 'VERIFIED',
    })),
  };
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
      references,
    },
    setStagingSnapshotVersion: vi.fn(),
    targetItemId: null,
    targetRevisionId: null,
    uploadProjectId: '',
  });

  await actions.uploadAssembly();

  const proposal = vi.mocked(api).mock.calls.find(([path]) => path === '/staging/stage/proposal');
  expect(proposal).toBeDefined();
  expect(api).toHaveBeenCalledWith('/staging/stage/submit', 'POST');
  return JSON.parse(JSON.stringify(proposal?.[2]));
}

it('omits an unavailable placement from the staging proposal and preserves a reported transform', async () => {
  const transform = [1, 0, 0, 20, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  const { bom } = await proposalFor(
    ['ptu_asm1.asm', 'ptu_asm2.asm', 'ptu_part.prt'],
    [
      { parent_logical_path: 'ptu_asm1.asm', child_logical_path: 'ptu_asm2.asm', transform: null },
      { parent_logical_path: 'ptu_asm1.asm', child_logical_path: 'ptu_part.prt', transform },
    ]
  );
  expect(bom).toHaveLength(2);
  expect(bom[0]).not.toHaveProperty('transform');
  expect(bom[1].transform).toEqual(transform);
});

it('leaves the link of a derived part to its master out of the BOM', async () => {
  const link = (parent_logical_path: string, child_logical_path: string) => ({
    parent_logical_path,
    child_logical_path,
  });
  const paths = ['stapler.asm', 'bottom.asm', 'back.prt', 'front.prt', 'master.prt'];
  const proposal = await proposalFor(paths, [
    link('stapler.asm', 'bottom.asm'),
    link('bottom.asm', 'back.prt'),
    link('back.prt', 'master.prt'),
    link('bottom.asm', 'front.prt'),
    link('front.prt', 'master.prt'),
  ]);
  expect(
    proposal.bom.map((line: { parent_staged_file_id: string; child_staged_file_id: string }) => [
      line.parent_staged_file_id,
      line.child_staged_file_id,
    ])
  ).toEqual([
    ['file-0', 'file-1'],
    ['file-1', 'file-2'],
    ['file-1', 'file-3'],
  ]);
  // The master is still saved: in the packages that need it and as an Item.
  const packaged = (artifact: { files: Array<{ staged_file_id: string }> }) =>
    artifact.files.map((file) => file.staged_file_id);
  expect(packaged(proposal.artifacts[0])).toContain('file-4');
  expect(packaged(proposal.artifacts[1])).toContain('file-4');
  expect(
    proposal.identity_decisions.map((row: { staged_file_id: string }) => row.staged_file_id)
  ).toContain('file-4');
});

it('gives a drawing to the assembly it shows, and lists it after the models', async () => {
  const link = (parent_logical_path: string, child_logical_path: string) => ({
    parent_logical_path,
    child_logical_path,
  });
  const paths = ['stapler.asm', 'channel.asm', 'base.prt', 'top.drw', 'channel.drw', 'base.drw'];
  const { artifacts } = await proposalFor(paths, [
    link('stapler.asm', 'channel.asm'),
    link('channel.asm', 'base.prt'),
    link('top.drw', 'base.prt'),
    link('top.drw', 'stapler.asm'),
    link('channel.drw', 'base.prt'),
    link('channel.drw', 'channel.asm'),
    link('base.drw', 'base.prt'),
  ]);
  expect(
    artifacts.map((artifact: { name: string; owner_staged_file_id: string | null }) => [
      artifact.name,
      artifact.owner_staged_file_id,
    ])
  ).toEqual([
    ['stapler.asm', null],
    ['channel.asm', 'file-1'],
    ['base.prt', 'file-2'],
    ['top', null],
    ['channel', 'file-1'],
    ['base', 'file-2'],
  ]);
});
