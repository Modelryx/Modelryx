import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { ImportItems } from './ImportItems';

const row = {
  line: 2,
  result: 'new',
  message: '',
  item_id: null,
  item_number: 'P-1',
  name: 'Plate',
  item_type: 'PART',
  class_name: null,
  changes: [],
};

it('matches the columns, shows what will change and imports only when asked', async () => {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : init?.body;
      calls.push({ url, body });
      const answer = url.includes('/import/read')
        ? {
            columns: [
              { title: 'No.', examples: ['P-1'] },
              { title: 'Text', examples: ['Plate'] },
            ],
            rows: [
              ['P-1', 'Plate'],
              ['P-2', 'Bolt'],
              ['P 3', null],
            ],
            lines: [2, 3, 4],
            suggested: { item_number: 0 },
            attributes: [{ key: 'length', label: 'Length', unit: 'mm' }],
          }
        : url.endsWith('/items/import')
          ? {
              created: body.create,
              new: 1,
              updated: 1,
              unchanged: 0,
              errors: 1,
              rows: [
                row,
                {
                  ...row,
                  line: 3,
                  result: 'update',
                  item_id: 'i2',
                  item_number: 'P-2',
                  changes: [{ label: 'Name', before: 'Screw', after: 'Bolt' }],
                },
                { ...row, line: 4, result: 'error', message: 'The name is missing' },
              ],
            }
          : url.endsWith('/projects')
            ? [{ id: 'p1', key: 'PUMP', name: 'Pump' }]
            : [];
      return new Response(JSON.stringify(answer), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    })
  );
  render(
    <MemoryRouter>
      <ImportItems />
    </MemoryRouter>
  );
  fireEvent.change(await screen.findByLabelText('Project of the new items'), {
    target: { value: 'p1' },
  });
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.change(screen.getByLabelText('Excel or CSV file'), {
    target: { files: [new File(['x'], 'parts.xlsx')] },
  });
  const text = await screen.findByLabelText('Import Text as');
  expect(screen.getByLabelText('Import No. as')).toHaveValue('item_number');
  // A target has one column: choosing it again moves it.
  fireEvent.change(text, { target: { value: 'item_number' } });
  expect(screen.getByLabelText('Import No. as')).toHaveValue('');
  fireEvent.change(screen.getByLabelText('Import No. as'), { target: { value: 'item_number' } });
  fireEvent.change(text, { target: { value: 'name' } });
  expect(screen.queryByRole('button', { name: /^Import / })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Check the list' }));

  const confirm = await screen.findByRole('button', { name: 'Import 2 items' });
  expect(calls.at(-1)?.body).toMatchObject({
    columns: { item_number: 0, name: 1 },
    lines: [2, 3, 4],
    project_id: 'p1',
    class_id: null,
    update_existing: true,
    create: false,
  });
  const results = within(screen.getByRole('region', { name: 'Check result' }));
  expect(within(results.getAllByRole('row')[1]).getByText('Not imported')).toBeInTheDocument();
  expect(results.getByText('Screw')).toBeInTheDocument();
  fireEvent.change(results.getByLabelText('Show'), { target: { value: 'update' } });
  expect(results.getAllByRole('row')).toHaveLength(2);

  fireEvent.click(confirm);
  expect(await screen.findByText(/1 item was added, 1 changed/)).toBeInTheDocument();
  expect(calls.at(-1)?.body).toMatchObject({ create: true });
});
