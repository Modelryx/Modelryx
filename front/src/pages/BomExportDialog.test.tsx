import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import type { Item } from '../api';
import { StructureSection } from './RevisionViews';

const item = { id: 'i1', item_number: 'ASM 1001/ü', item_type: 'ASSEMBLY' } as Item;
const line = {
  id: '1',
  occurrence_key: 'bolt',
  quantity: 2,
  child_item: { id: 'i2', name: 'Bolt', item_number: 'B-01', item_type: 'PART' },
  child_revision: { id: 'r2', revision_code: 'A' },
  children: [],
};
let files: string[];

beforeEach(() => {
  files = [];
  localStorage.setItem('modelryx-server', 'https://api.example');
  vi.stubGlobal(
    'URL',
    class extends URL {
      static createObjectURL = () => 'blob:file';
      static revokeObjectURL = () => {};
    }
  );
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement
  ) {
    files.push(this.download);
  });
});

function show(
  bom: { state?: string; release_root_id?: string; occurrences?: unknown[] } = {},
  {
    snapshotId,
    answer = () => new Response('file'),
  }: {
    snapshotId?: string;
    answer?: () => Response;
  } = {}
) {
  const exports: URL[] = [];
  vi.stubGlobal('fetch', async (address: string | URL) => {
    const url = new URL(address, 'http://localhost');
    if (url.pathname.endsWith('/bom/export')) {
      exports.push(url);
      return answer();
    }
    return Response.json({
      assembly_item: item,
      assembly_revision: { id: 'r1', revision_code: 'B', lifecycle_state: bom.state ?? 'WORKING' },
      release_root_id: bom.release_root_id ?? null,
      occurrences: bom.occurrences ?? [line],
    });
  });
  render(
    <MemoryRouter>
      <StructureSection item={item} revisionId="r1" snapshotId={snapshotId} />
    </MemoryRouter>
  );
  return exports;
}
const open = async () => userEvent.click(await screen.findByRole('button', { name: 'Export' }));
const save = () => userEvent.click(screen.getAllByRole('button', { name: 'Export' }).at(-1)!);

it('saves the parts list as an Excel file at first', async () => {
  const exports = show();
  await open();
  expect(screen.getByRole('radio', { name: /Parts list/ })).toBeChecked();
  expect(screen.getByText('Working BOM of revision B, can still change')).toBeVisible();
  await save();
  expect(exports.map((url) => url.pathname + url.search)).toEqual([
    '/api/v1/items/i1/revisions/r1/bom/export?contents=parts&format=xlsx',
  ]);
  expect(files).toEqual(['ASM-1001-ü_B_parts-list.xlsx']);
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('exports the chosen contents and format of a released BOM', async () => {
  const exports = show({ state: 'RELEASED', release_root_id: 'r1' });
  await open();
  expect(screen.getByText('Released BOM of revision B')).toBeVisible();
  await userEvent.click(screen.getByRole('radio', { name: /Structure/ }));
  await userEvent.click(screen.getByRole('radio', { name: /CSV/ }));
  await save();
  expect(exports[0].search).toBe('?contents=structure&format=csv');
  expect(files).toEqual(['ASM-1001-ü_B_structure.csv']);
});

it('offers only the direct components of an older version', async () => {
  const exports = show({}, { snapshotId: 'v1' });
  await open();
  expect(screen.getByRole('radio', { name: /Direct components/ })).toBeChecked();
  expect(screen.queryByRole('radio', { name: /Parts list/ })).toBeNull();
  await save();
  expect(exports[0].search).toBe('?contents=direct&format=xlsx&snapshot_id=v1');
});

it('offers everything of a released version that is not the newest', async () => {
  show({ state: 'RELEASED', release_root_id: 'r1' }, { snapshotId: 'v1' });
  await open();
  expect(screen.getByRole('radio', { name: /Parts list/ })).toBeChecked();
});

it('stays open with the reason when there is no file', async () => {
  const detail = 'A referenced component is not authorized';
  show({}, { answer: () => Response.json({ detail }, { status: 403 }) });
  await open();
  await save();
  expect(await screen.findByRole('alert')).toHaveTextContent(detail);
  expect(screen.getByRole('dialog')).toBeVisible();
  expect(files).toEqual([]);
});

it('has no button for an assembly without components', async () => {
  show({ occurrences: [] });
  await screen.findByText('No assembly occurrences are recorded for this revision.');
  expect(screen.queryByRole('button', { name: 'Export' })).toBeNull();
});
