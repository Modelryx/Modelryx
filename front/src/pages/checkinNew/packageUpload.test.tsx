import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { strToU8, zipSync } from 'fflate';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CheckinWorkflow } from './CheckinWorkflow';
import {
  createsManagedItem,
  rootedAtDrawnModel,
  savedDocumentTypes,
  type CadDependencyReport,
  type FileEntry,
  type StagingResult,
} from './model';

const AGENT = 'http://127.0.0.1:47832';
const typeOf = (path: string) => (path.endsWith('.ipt') ? 'PART' : 'DRAWING');

/** The report of a plate with drawings, as the Inventor preprocessor writes it. */
const plateReport = (root: string, paths: string[]): CadDependencyReport => ({
  contract_version: '1.0',
  document_type: typeOf(root),
  root_file: root,
  root_logical_path: root,
  files: paths.map((path) => ({
    logical_path: path,
    is_root: path === root,
    document_type: typeOf(path),
  })),
  references: paths
    .filter((path) => typeOf(path) === 'DRAWING')
    .map((path) => ({ parent_logical_path: path, child_logical_path: 'Plate.ipt' })),
  missing_references: [],
  isolated_reopen_validated: true,
});

type Proposal = {
  item: Record<string, unknown>;
  revision: Record<string, unknown>;
  artifacts: Array<{
    artifact_type: string;
    is_primary: boolean;
    files: Array<{ reference_name: string }>;
  }>;
};

type Stage = {
  id: string;
  snapshot_version: number;
  files: Array<{ id: string; logical_path: string; state: string; upload_url: string }>;
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
});

/** A server that, like the real one, refuses a submit while a staged file is not uploaded. */
async function openPackage(report: CadDependencyReport) {
  const stages = new Map<string, Stage>();
  const proposals: Array<Proposal> = [];
  const submitted: string[] = [];
  const deleted: string[] = [];
  const requests = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url === `${AGENT}/health`) return Response.json({ status: 'ok' });
    if (url === `${AGENT}/api/v1/selections`)
      return Response.json({
        status: 'complete',
        report,
        package_url: `${AGENT}/package`,
        worker_id: 'inventor',
        cad_system: 'inventor',
      });
    if (url === `${AGENT}/package`) {
      const archive = zipSync(
        Object.fromEntries(report.files.map((file) => [file.logical_path, strToU8('native')]))
      );
      return new Response(archive.slice().buffer as ArrayBuffer);
    }
    if (url.includes('/workers/external-formats'))
      return Response.json([
        {
          id: 'inventor',
          cadSystem: 'inventor',
          workerName: 'Inventor',
          version: '1.0.0',
          sourceExtensions: ['.ipt', '.idw', '.dwg'],
          documentKinds: ['part', 'drawing'],
        },
      ]);
    if (url.endsWith('/staging/item-numbers/generate'))
      return Response.json({ item_number: 'PART-000041', item_type: 'PART', template: '' });
    if (url.endsWith('/staging/upload-preflight')) {
      const body = JSON.parse(String(init?.body));
      return Response.json({
        files: body.files.map((file: { logical_path: string }) => ({
          logical_path: file.logical_path,
          item_number_exists: false,
          existing_item_id: null,
          duplicates: [],
        })),
      });
    }
    if (url.endsWith('/staging') && method === 'POST') {
      const id = `stage-${stages.size + 1}`;
      const body = JSON.parse(String(init?.body));
      stages.set(id, {
        id,
        snapshot_version: 1,
        files: body.files.map((file: { logical_path: string }, index: number) => ({
          id: `${id}-${index}`,
          logical_path: file.logical_path,
          state: 'PENDING',
          upload_url: `/api/v1/staging/files/${id}-${index}/content`,
        })),
      });
      return Response.json(stages.get(id));
    }
    const upload = /staging\/files\/((stage-\d+)-\d+)\/content/.exec(url);
    if (upload) {
      const stage = stages.get(upload[2])!;
      stage.files.find((file) => file.id === upload[1])!.state = 'VERIFIED';
      return Response.json(stage);
    }
    const match = /\/staging\/(stage-\d+)(\/proposal|\/submit)?$/.exec(url);
    if (match) {
      const stage = stages.get(match[1])!;
      if (method === 'DELETE') {
        deleted.push(stage.id);
        return new Response(null, { status: 204 });
      }
      if (match[2] === '/proposal') {
        stage.snapshot_version += 1;
        proposals.push(JSON.parse(String(init?.body)));
      }
      if (match[2] === '/submit') {
        if (stage.files.some((file) => file.state !== 'VERIFIED'))
          return Response.json({ detail: 'Upload is incomplete' }, { status: 422 });
        submitted.push(stage.id);
        return Response.json({ staging_id: stage.id, state: 'QUEUED', progress_percent: 60 });
      }
      return Response.json(stage);
    }
    return Response.json([]);
  });
  vi.stubGlobal('fetch', requests);
  const user = userEvent.setup();
  render(
    <MemoryRouter>
      <CheckinWorkflow />
    </MemoryRouter>
  );
  await user.click(await screen.findByRole('button', { name: 'Open CAD File' }));
  const list = await screen.findByRole('listbox', { name: 'Item files' });
  await screen.findByDisplayValue('PART-000041');
  return { user, list, stages, proposals, submitted, deleted };
}

const artifactFiles = (proposal: Proposal) =>
  proposal.artifacts.map((artifact) => [
    artifact.artifact_type,
    artifact.is_primary,
    artifact.files.map((file) => file.reference_name),
  ]);

describe('a part opened with its drawings', () => {
  it('lists every file and commits them as one Item', async () => {
    const page = await openPackage(
      plateReport('Plate.ipt', ['Plate.ipt', 'Plate.dwg', 'Plate.idw'])
    );
    const rows = within(page.list).getAllByRole('option');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent('Plate.ipt');
    expect(rows[0]).toHaveTextContent('PART-000041');
    expect(rows[1]).toHaveTextContent('Drawing · attached to model');
    expect(rows[2]).toHaveTextContent('Drawing · attached to model');

    await page.user.click(screen.getByRole('button', { name: 'Commit New Item (3 files)' }));
    await waitFor(() => expect(page.submitted).toEqual(['stage-1']));
    expect(page.proposals[0].item).toMatchObject({ item_number: 'PART-000041', item_type: 'PART' });
    expect(page.proposals[0].revision).toMatchObject({
      cad_system: 'inventor',
      native_format: 'IPT',
    });
    expect(artifactFiles(page.proposals[0])).toEqual([
      ['CAD_MODEL', true, ['Plate.ipt']],
      ['DRAWING', false, ['Plate.dwg']],
      ['DRAWING', false, ['Plate.idw']],
    ]);
  });

  it('commits the model as the Item when its drawing was opened', async () => {
    const page = await openPackage(plateReport('Plate.idw', ['Plate.idw', 'Plate.ipt']));
    const rows = within(page.list).getAllByRole('option');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Plate.ipt');
    await page.user.click(screen.getByRole('button', { name: 'Commit New Item (2 files)' }));
    await waitFor(() => expect(page.submitted).toEqual(['stage-1']));
    expect(artifactFiles(page.proposals[0])).toEqual([
      ['CAD_MODEL', true, ['Plate.ipt']],
      ['DRAWING', false, ['Plate.idw']],
    ]);
  });

  it('commits without a drawing that was removed from the list', async () => {
    const page = await openPackage(
      plateReport('Plate.ipt', ['Plate.ipt', 'Plate.dwg', 'Plate.idw'])
    );
    const rows = within(page.list).getAllByRole('option');
    await page.user.click(within(rows[1]).getByRole('button', { name: 'Remove' }));
    await page.user.click(screen.getByRole('button', { name: 'Commit New Item (2 files)' }));
    await waitFor(() => expect(page.submitted).toEqual(['stage-2']));
    expect(page.stages.get('stage-2')?.files.map((file) => file.logical_path)).toEqual([
      'Plate.ipt',
      'Plate.idw',
    ]);
    expect(page.deleted).toEqual(['stage-1']);
  });

  it('clears the selection when the model is removed', async () => {
    const page = await openPackage(plateReport('Plate.ipt', ['Plate.ipt', 'Plate.idw']));
    await page.user.click(screen.getByRole('button', { name: 'Remove all' }));
    expect(screen.queryByRole('listbox', { name: 'Item files' })).not.toBeInTheDocument();
  });
});

describe('rootedAtDrawnModel', () => {
  it('keeps parts, and drawings of several models, as they are', () => {
    const part = plateReport('Plate.ipt', ['Plate.ipt', 'Plate.idw']);
    expect(rootedAtDrawnModel(part)).toBe(part);
    const sheet = plateReport('Sheet.idw', ['Sheet.idw', 'Plate.ipt', 'Cover.ipt']);
    sheet.references!.push({ parent_logical_path: 'Sheet.idw', child_logical_path: 'Cover.ipt' });
    expect(rootedAtDrawnModel(sheet)).toBe(sheet);
  });

  it('turns the drawing of an assembly into an assembly upload', () => {
    const report = rootedAtDrawnModel({
      ...plateReport('Top.idw', ['Top.idw', 'Plate.ipt']),
      files: [
        { logical_path: 'Top.idw', is_root: true, document_type: 'DRAWING' },
        { logical_path: 'Plate.ipt', is_root: false, document_type: 'PART' },
        { logical_path: 'Top.iam', is_root: false, document_type: 'ASSEMBLY' },
      ],
      references: [
        { parent_logical_path: 'Top.idw', child_logical_path: 'Top.iam' },
        { parent_logical_path: 'Top.iam', child_logical_path: 'Plate.ipt' },
      ],
    });
    expect(report).toMatchObject({ document_type: 'ASSEMBLY', root_logical_path: 'Top.iam' });
    expect(report.files.map((file) => [file.logical_path, file.is_root])).toEqual([
      ['Top.iam', true],
      ['Top.idw', false],
      ['Plate.ipt', false],
    ]);
    const entry = (path: string, documentType: FileEntry['documentType']) =>
      ({ logicalPath: path, documentType }) as FileEntry;
    expect(createsManagedItem(entry('Plate.ipt', 'PART'), report)).toBe(true);
    expect(createsManagedItem(entry('Top.idw', 'DRAWING'), report)).toBe(false);
  });
});

describe('savedDocumentTypes', () => {
  const stage = (item_type: string) =>
    ({
      files: [
        { id: 'a', logical_path: 'Plate.ipt' },
        { id: 'b', logical_path: 'Plate.idw' },
      ],
      proposal: {
        item: { item_type },
        artifacts: [
          { artifact_type: 'CAD_MODEL', files: [{ staged_file_id: 'a' }] },
          { artifact_type: 'DRAWING', files: [{ staged_file_id: 'b' }] },
        ],
      },
    }) as unknown as StagingResult;

  it('restores a part upload from its proposal', () => {
    expect(savedDocumentTypes(stage('PART'), 'Plate.ipt')).toEqual({
      'Plate.ipt': 'PART',
      'Plate.idw': 'DRAWING',
    });
  });

  it('leaves assembly uploads to the existing resume path', () => {
    expect(savedDocumentTypes(stage('ASSEMBLY'), 'Plate.ipt')).toBeUndefined();
    expect(
      savedDocumentTypes(stage('ASSEMBLY'), 'Plate.ipt', { 'Plate.ipt': 'ASSEMBLY' })
    ).toBeUndefined();
  });
});
