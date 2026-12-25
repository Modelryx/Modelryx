import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { Library, type LibraryPosition } from './Library';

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

const row = { item_id: 'i1', item_number: 'B-01', name: 'Bolt', item_type: 'PART' };

function show(total: number, address = '/library', position: Partial<LibraryPosition> = {}) {
  const exports: { method?: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal('fetch', async (input: string | URL, init?: RequestInit) => {
    const { pathname } = new URL(input, 'http://localhost');
    if (pathname.endsWith('/search/export')) {
      exports.push({ method: init?.method, body: JSON.parse(String(init?.body)) });
      return new Response('file');
    }
    if (pathname.endsWith('/search'))
      return Response.json({ results: total ? [row] : [], total, warnings: [] });
    return Response.json([]);
  });
  const state = {
    library: {
      filters: [],
      sorting: [],
      visibility: {},
      sizing: {},
      density: 'compact',
      selectedView: '',
      pagination: { pageIndex: 0, pageSize: 10 },
      ...position,
    },
  };
  const [pathname, search = ''] = address.split('?');
  render(
    <MemoryRouter initialEntries={[{ pathname, search, state }]}>
      <Library positions={new Map()} canCreate={false} username="ada" isAdmin={false} />
    </MemoryRouter>
  );
  return exports;
}
const open = async () => {
  await screen.findByText(/^[\d,.]+ items$/);
  await userEvent.click(screen.getByRole('button', { name: 'Export' }));
};

it('exports what the list shows, with its search, filters and order', async () => {
  const exports = show(214, '/library?q=^B-&text=bolt', {
    filters: [{ id: 'item_type', value: ['PART'] }],
    sorting: [{ id: 'name', desc: true }],
  });
  await open();
  await userEvent.click(screen.getByRole('radio', { name: /CSV/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Export 214 items' }));
  expect(exports).toHaveLength(1);
  expect(exports[0].method).toBe('POST');
  expect(exports[0].body).toMatchObject({
    format: 'csv',
    text: { terms: ['bolt'] },
    filters: { item_number_regex: '^B-', item_types: ['PART'] },
    sort: [{ field: 'name', direction: 'desc' }],
  });
  expect(files).toHaveLength(1);
  expect(files[0]).toMatch(/^Library_\d{4}-\d\d-\d\d\.csv$/);
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('asks to filter a list that is too long for a file', async () => {
  show(10_001);
  await open();
  expect(screen.getByText(/Filter it more/)).toBeVisible();
  expect(screen.getByRole('button', { name: /^Export 10/ })).toBeDisabled();
});

it('has nothing to export from an empty list', async () => {
  show(0);
  await screen.findByText('0 items');
  expect(screen.getByRole('button', { name: 'Export' })).toBeDisabled();
});
