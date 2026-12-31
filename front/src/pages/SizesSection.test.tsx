import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SizesSection, type Size, type Sizes } from './SizesSection';

const size = (name: string, more: Partial<Size> = {}): Size => ({
  name,
  active: false,
  error: null,
  parameters: { Length: `${name} mm` },
  overall_mm: [10, 5, 2.5],
  volume_mm3: 1250,
  mass_kg: 0.0098,
  material: 'Steel',
  files: ['step', 'source'],
  has_item: false,
  item: null,
  ...more,
});
const itself = { id: 'i1', item_number: 'P-1', name: 'Bolt', revision_id: 'r1' };
const other = { id: 'i2', item_number: 'P-2', name: 'Bolt M8', revision_id: 'r2' };
const table: Sizes = {
  total: 4,
  parameters: ['Length'],
  not_saved: null,
  can_create: true,
  sizes: [
    size('M6', { active: true, has_item: true, item: itself }),
    size('M8', { has_item: true, item: other }),
    size('M10'),
    size('M12'),
  ],
};

function open(data: Sizes, make?: (size: string) => Response) {
  const asked: string[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method !== 'POST') return Response.json(data);
      const { size: name } = JSON.parse(String(init.body)) as { size: string };
      asked.push(name);
      return make!(name);
    })
  );
  render(
    <MemoryRouter>
      <SizesSection itemId="i1" revisionId="r1" itemNumber="P-1" canEdit />
    </MemoryRouter>
  );
  return asked;
}
const row = async (name: string) =>
  within(await screen.findByRole('row', { name: new RegExp(name) }));

describe('Sizes', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('shows what differs, the measurements and the Item of each size', async () => {
    open(table);
    const first = await row('^M6');
    expect(first.getByText('10 × 5 × 2.5')).toBeInTheDocument();
    expect(first.getByText('1.25')).toBeInTheDocument();
    expect(first.getByText('This Item')).toBeInTheDocument();
    expect(first.queryByRole('checkbox')).not.toBeInTheDocument();
    expect((await row('M8')).getByRole('link', { name: 'P-2' })).toHaveAttribute(
      'href',
      '/items/i2/revisions/r2'
    );
    expect(screen.getByRole('button', { name: 'Create Items' })).toBeDisabled();
  });

  it('makes the chosen sizes one after the other and keeps going after a problem', async () => {
    const asked = open(table, (name) =>
      name === 'M10'
        ? Response.json({ detail: 'Exact duplicate detected' }, { status: 409 })
        : Response.json({ ...other, id: 'i3', item_number: 'P-3', revision_id: 'r3' })
    );
    fireEvent.click(await screen.findByLabelText('Select all sizes without an Item'));
    fireEvent.click(screen.getByRole('button', { name: 'Create 2 Items' }));
    expect(await screen.findByText('1 Item created.')).toBeInTheDocument();
    expect(asked).toEqual(['M10', 'M12']);
    expect((await row('M12')).getByRole('link', { name: 'P-3' })).toBeInTheDocument();
    expect((await row('M10')).getByRole('alert')).toHaveTextContent('Exact duplicate detected');
    // The size that failed can be tried again.
    fireEvent.click(screen.getByLabelText('Select M10'));
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Create 1 Item' })).toBeEnabled()
    );
  });

  it('explains sizes that do not rebuild and files that cannot be saved', async () => {
    open({
      ...table,
      total: 140,
      not_saved: 'The file is from a newer FreeCAD',
      sizes: [size('M6', { files: ['step'] }), size('M99', { error: 'Pad failed', files: [] })],
    });
    expect((await row('M99')).getByText(/does not rebuild. Pad failed/)).toBeInTheDocument();
    expect(screen.getByText(/140 sizes/)).toBeInTheDocument();
    expect(screen.getByText(/newer FreeCAD/)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Create/ })).not.toBeInTheDocument();
  });

  it('only shows the table to people who make no Items', async () => {
    open({ ...table, can_create: false });
    await row('M10');
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });
});
