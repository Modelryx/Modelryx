import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { StandardComponents, libraryFilters, type LibraryResponse } from './StandardComponents';
import type { ClassAttribute, PartClass } from './types';

const thread: ClassAttribute = {
  id: 'a-thread',
  class_id: 'c-screw',
  key: 'thread',
  label: 'Thread',
  data_type: 'ENUM',
  unit: null,
  allowed_values: ['M5', 'M6'],
  required: true,
  sort_order: 0,
};
const length: ClassAttribute = {
  ...thread,
  id: 'a-length',
  key: 'length',
  label: 'Length',
  data_type: 'NUMBER',
  unit: 'mm',
  allowed_values: [],
};
const screw: PartClass = {
  id: 'c-screw',
  code: 'SCREW',
  name: 'Screw',
  description: null,
  parent_id: null,
  path: [{ id: 'c-screw', code: 'SCREW', name: 'Screw' }],
  is_active: true,
  effectively_active: true,
  sort_order: 0,
  item_count: 2,
  attributes: [thread, length],
  inherited_attributes: [],
};
const response: LibraryResponse = {
  items: [
    {
      item_id: 'i1',
      item_number: 'SCR-0001',
      name: 'Socket screw M6x20',
      description: null,
      revision_id: 'r1',
      revision_code: 'A',
      class_id: 'c-screw',
      class_path: screw.path,
      standard_status: 'PREFERRED',
      attribute_values: { thread: 'M6', length: 20 },
    },
  ],
  total: 1,
  attributes: [thread, length],
  facets: { thread: { counts: { M6: 3, M5: 1 } }, length: { min: 10, max: 40 } },
  applied: ['class Screw', 'standard parts only'],
};

afterEach(() => vi.unstubAllGlobals());

describe('Standard components', () => {
  it('builds attribute filters from typed values', () => {
    expect(
      libraryFilters([thread, length], {
        thread: { value: 'M6' },
        length: { min: '15', max: '' },
      })
    ).toEqual([
      { key: 'thread', equals: 'M6' },
      { key: 'length', min: 15 },
    ]);
    expect(libraryFilters([length], { length: { min: ' ', max: '' } })).toEqual([]);
  });

  it('filters a class by attribute values and links to the part', async () => {
    const bodies: Record<string, unknown>[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.body) bodies.push(JSON.parse(String(init.body)));
        const body = url.endsWith('/classification/classes') ? [screw] : response;
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      })
    );
    render(
      <MemoryRouter>
        <StandardComponents />
      </MemoryRouter>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Screw' }));
    fireEvent.change(await screen.findByLabelText('Thread'), { target: { value: 'M6' } });
    fireEvent.change(screen.getByLabelText('Length from'), { target: { value: '15' } });
    await waitFor(() =>
      expect(bodies.at(-1)).toMatchObject({
        class_id: 'c-screw',
        filters: [
          { key: 'thread', equals: 'M6' },
          { key: 'length', min: 15 },
        ],
        standard_only: true,
      })
    );
    expect(await screen.findByRole('link', { name: 'SCR-0001' })).toHaveAttribute(
      'href',
      '/items/i1/revisions/r1'
    );
    expect(screen.getByText('Preferred', { selector: '.standard-status' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'M5 (1)' })).toBeInTheDocument();
    expect(screen.getByLabelText('Length from')).toHaveAttribute('placeholder', 'from 10');
    expect(screen.getByText(/class Screw · standard parts only/)).toBeInTheDocument();
  });
});
