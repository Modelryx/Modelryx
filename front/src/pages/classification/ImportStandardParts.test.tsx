import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { ItemActions } from '../ItemActions';
import { ImportStandardParts } from './ImportStandardParts';
import { StandardComponents } from './StandardComponents';

const length = {
  id: 'a1',
  class_id: 'c1',
  key: 'length',
  label: 'Length',
  data_type: 'NUMBER',
  unit: 'mm',
  allowed_values: [],
  required: true,
  sort_order: 0,
};
const screw = {
  id: 'c1',
  code: 'SCREW',
  name: 'Screw',
  description: null,
  parent_id: null,
  path: [{ id: 'c1', code: 'SCREW', name: 'Screw' }],
  is_active: true,
  effectively_active: true,
  sort_order: 0,
  item_count: 0,
  attributes: [length],
  inherited_attributes: [],
};
const row = {
  line: 2,
  result: 'new',
  message: '',
  item_id: null,
  item_number: null,
  name: 'Screw M6x20',
  values: { length: 20 },
  adds_cad_name: false,
};

type Call = { url: string; method: string; body: unknown };

function stubApi(answer: (call: Call) => unknown) {
  const calls: Call[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const raw = init?.body;
      const call = {
        url: String(input),
        method: init?.method ?? 'GET',
        body: typeof raw === 'string' ? JSON.parse(raw) : raw,
      };
      calls.push(call);
      return new Response(JSON.stringify(answer(call)), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    })
  );
  return calls;
}

describe('Import standard parts', () => {
  it('reads a file, checks it and imports only when asked', async () => {
    const calls = stubApi(({ url, body }) => {
      if (url.includes('/import/read'))
        return {
          columns: [
            { title: 'Name', examples: ['Screw M6x20'] },
            { title: 'L', examples: ['20'] },
          ],
          rows: [['Screw M6x20', '20']],
          lines: [2],
          suggested: { name: 0 },
        };
      if (url.endsWith('/classification/import')) {
        const { create } = body as { create: boolean };
        return {
          created: create,
          new: 1,
          existing: 0,
          errors: 1,
          cad_names: 0,
          rows: [
            create ? { ...row, item_id: 'i1', item_number: 'SCR-1' } : row,
            { ...row, line: 3, result: 'error', message: 'The name is missing', name: null },
          ],
        };
      }
      return [screw];
    });
    render(
      <MemoryRouter>
        <ImportStandardParts />
      </MemoryRouter>
    );
    const fileInput = screen.getByLabelText('Excel or CSV file');
    expect(fileInput).toBeDisabled();
    await screen.findByRole('option', { name: 'Screw' });
    fireEvent.change(screen.getByLabelText('Class of the parts'), { target: { value: 'c1' } });
    fireEvent.change(screen.getByLabelText('CAD system of the list'), {
      target: { value: 'Inventor' },
    });
    const file = new File(['x'], 'screws.xlsx');
    fireEvent.change(fileInput, { target: { files: [file] } });

    fireEvent.change(await screen.findByLabelText('Length (mm)'), { target: { value: '1' } });
    const read = calls.find((call) => call.url.includes('/import/read'));
    expect(read?.url).toContain('class_id=c1&filename=screws.xlsx');
    expect(read?.body).toBe(file);
    expect(screen.queryByRole('button', { name: /^Import/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Check the list' }));

    const confirm = await screen.findByRole('button', { name: 'Import 1 part' });
    expect(calls.at(-1)?.body).toEqual({
      class_id: 'c1',
      columns: { name: 0, 'attribute:length': 1 },
      rows: [['Screw M6x20', '20']],
      lines: [2],
      cad_system: 'Inventor',
      create: false,
    });
    expect(screen.getByText('assigned on import')).toBeInTheDocument();
    // The row with a problem comes first.
    expect(within(screen.getAllByRole('row')[1]).getByText('Not imported')).toBeInTheDocument();

    fireEvent.click(confirm);
    expect(await screen.findByRole('link', { name: 'SCR-1' })).toHaveAttribute('href', '/items/i1');
    expect(calls.at(-1)?.body).toMatchObject({ create: true });
    expect(screen.getByRole('status')).toHaveTextContent('1 part was added');
  });
});

describe('Imported parts', () => {
  const part = {
    item_id: 'i1',
    item_number: 'SCR-1',
    name: 'Screw',
    description: null,
    revision_id: null,
    revision_code: null,
    class_id: 'c1',
    class_path: screw.path,
    standard_status: null,
    attribute_values: { length: 20 },
  };
  const answer = ({ url }: Call) =>
    url.endsWith('/library/search')
      ? { items: [part], total: 1, attributes: [], facets: {}, applied: [] }
      : url.endsWith('/classes')
        ? [screw]
        : {};

  it('lets a reviewer set the status of several parts', async () => {
    const calls = stubApi(answer);
    render(
      <MemoryRouter>
        <StandardComponents canSetStatus />
      </MemoryRouter>
    );
    fireEvent.click(await screen.findByLabelText('Select SCR-1'));
    expect(screen.getByText('no CAD file')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Preferred' }));
    expect(await screen.findByText('1 part(s) set to preferred.')).toBeInTheDocument();
    const put = calls.find((call) => call.method === 'PUT');
    expect(put?.url).toContain('/items/i1/classification');
    expect(put?.body).toEqual({
      class_id: 'c1',
      attribute_values: { length: 20 },
      standard_status: 'PREFERRED',
    });
  });

  it('does not offer the status to others', async () => {
    stubApi(answer);
    render(
      <MemoryRouter>
        <StandardComponents />
      </MemoryRouter>
    );
    await screen.findByText('no CAD file');
    expect(screen.queryByRole('checkbox', { name: 'Select SCR-1' })).not.toBeInTheDocument();
  });

  it('offers to add the first CAD file', async () => {
    const item = {
      id: 'i1',
      item_number: 'SCR-1',
      name: 'Screw',
      item_type: 'PART',
      status: 'ACTIVE',
      current_revision_id: null,
    };
    render(
      <MemoryRouter>
        <ItemActions item={item as never} revisions={[]} refresh={() => undefined} />
      </MemoryRouter>
    );
    await waitFor(() =>
      expect(screen.getByRole('link', { name: 'Add CAD file' }).getAttribute('href')).toContain(
        '/checkin?itemId=i1&revisionId=&itemNumber=SCR-1'
      )
    );
    expect(screen.queryByRole('button', { name: 'Create revision' })).not.toBeInTheDocument();
  });
});
