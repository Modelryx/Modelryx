import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ColumnDef } from '@tanstack/react-table';
import { describe, expect, it, vi } from 'vitest';
import { DataTable } from './DataTable';

type Part = { id: string; number: string; status: string };
const parts: Part[] = [
  { id: '1', number: 'PRT-200', status: 'Released' },
  { id: '2', number: 'PRT-100', status: 'WIP' },
  { id: '3', number: 'PRT-300', status: 'WIP' },
];
const columns: ColumnDef<Part>[] = [
  { accessorKey: 'number', header: 'Number' },
  { accessorKey: 'status', header: 'Status' },
];
const firstColumn = () =>
  within(screen.getByRole('region', { name: 'Table contents' }))
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell')[0].textContent);

const renderTable = (props: Partial<Parameters<typeof DataTable<Part>>[0]> = {}) =>
  render(<DataTable data={parts} columns={columns} getRowId={(row) => row.id} {...props} />);

describe('DataTable', () => {
  it('renders rows and the loaded count', () => {
    renderTable();
    expect(firstColumn()).toEqual(['PRT-200', 'PRT-100', 'PRT-300']);
    expect(screen.getByText('3 of 3 loaded')).toBeInTheDocument();
  });

  it('lets a keyboard user inspect a row with Space and open it with Enter', async () => {
    const user = userEvent.setup();
    const select = vi.fn();
    const open = vi.fn();
    renderTable({ inspection: { selected: parts[0].id, select, open } });
    const row = screen.getByRole('row', { name: /PRT-200/ });
    expect(row).toHaveAttribute('aria-selected', 'true');
    row.focus();
    await user.keyboard(' ');
    expect(select).toHaveBeenCalledWith(parts[0]);
    expect(open).not.toHaveBeenCalled();
    await user.keyboard('{Enter}');
    expect(open).toHaveBeenCalledWith(parts[0]);
    expect(select).toHaveBeenCalledTimes(1);
  });

  it('hides the pager when there are no rows', () => {
    const { rerender } = renderTable({ data: [], emptyMessage: 'Nothing here.' });
    expect(screen.getByText('Nothing here.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Page number')).not.toBeInTheDocument();
    rerender(<DataTable data={parts} columns={columns} getRowId={(row) => row.id} />);
    expect(screen.getByLabelText('Page number')).toHaveValue('1');
  });

  it('sorts when a header is clicked', async () => {
    const user = userEvent.setup();
    renderTable();
    await user.click(screen.getByRole('button', { name: /Number/ }));
    expect(firstColumn()).toEqual(['PRT-100', 'PRT-200', 'PRT-300']);
    await user.click(screen.getByRole('button', { name: /Number/ }));
    expect(firstColumn()).toEqual(['PRT-300', 'PRT-200', 'PRT-100']);
  });

  it('shows loading, error and empty states instead of rows', () => {
    const { rerender } = renderTable({ loading: true });
    expect(screen.getByRole('status')).toHaveTextContent('Loading…');
    expect(firstColumn()).toEqual([]);
    rerender(
      <DataTable data={parts} columns={columns} getRowId={(row) => row.id} error="Server down" />
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Server down');
    expect(firstColumn()).toEqual([]);
    rerender(
      <DataTable data={[]} columns={columns} getRowId={(row) => row.id} emptyMessage="No parts" />
    );
    expect(screen.getByText('No parts')).toBeInTheDocument();
  });

  it('keeps the current rows mounted while refreshing results when requested', () => {
    const { rerender } = renderTable({ keepRowsWhileLoading: true });
    const originalRow = screen.getByText('PRT-200').closest('tr');
    const refresh = (data: Part[], loading: boolean) => (
      <DataTable
        data={data}
        columns={columns}
        getRowId={(row) => row.id}
        loading={loading}
        keepRowsWhileLoading
      />
    );
    rerender(refresh(parts, true));
    expect(screen.getByText('PRT-200').closest('tr')).toBe(originalRow);
    expect(screen.getByRole('status')).toHaveClass('sr-only');
    expect(
      screen.getByRole('region', { name: 'Table contents' }).closest('section')
    ).toHaveAttribute('aria-busy', 'true');
    rerender(refresh([parts[1]], false));
    expect(firstColumn()).toEqual(['PRT-100']);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('pages through client-side rows', async () => {
    const user = userEvent.setup();
    renderTable({ initialPageSize: 2, pageSizeOptions: [2, 10] });
    expect(firstColumn()).toEqual(['PRT-200', 'PRT-100']);
    expect(screen.getByText('of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Next' }));
    expect(firstColumn()).toEqual(['PRT-300']);
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('jumps to a typed page number and clamps it to the page count', async () => {
    const user = userEvent.setup();
    renderTable({ initialPageSize: 2, pageSizeOptions: [2] });
    const input = screen.getByRole('textbox', { name: 'Page number' });
    await user.clear(input);
    await user.type(input, '9{Enter}');
    expect(firstColumn()).toEqual(['PRT-300']);
    expect(screen.getByRole('textbox', { name: 'Page number' })).toHaveValue('2');
  });

  it('filters by column values from the filter menu', async () => {
    const user = userEvent.setup();
    renderTable({ filterColumnIds: ['status'] });
    await user.click(screen.getByRole('button', { name: 'Filter Status' }));
    const dialog = screen.getByRole('dialog', { name: 'Filter Status' });
    await user.click(within(dialog).getByRole('button', { name: 'Select none' }));
    await user.click(within(dialog).getByRole('checkbox', { name: 'WIP' }));
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }));
    expect(firstColumn()).toEqual(['PRT-100', 'PRT-300']);
    expect(screen.getByText('2 of 3 loaded')).toBeInTheDocument();
  });

  it('runs a row action from the actions menu and skips disabled ones', async () => {
    const user = userEvent.setup();
    const open = vi.fn();
    const remove = vi.fn();
    renderTable({
      rowActions: () => [
        { label: 'Open', onSelect: open },
        { label: 'Delete', onSelect: remove, disabled: true, destructive: true },
      ],
    });
    await user.click(screen.getAllByRole('button', { name: 'Row actions' })[1]);
    const menu = screen.getByRole('menu', { name: 'Row actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Delete' })).toBeDisabled();
    await user.click(within(menu).getByRole('menuitem', { name: 'Open' }));
    expect(open).toHaveBeenCalledWith(parts[1]);
    expect(remove).not.toHaveBeenCalled();
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('closes the row menu with Escape', async () => {
    const user = userEvent.setup();
    renderTable({ rowActions: () => [{ label: 'Open', onSelect: vi.fn() }] });
    const trigger = screen.getAllByRole('button', { name: 'Row actions' })[0];
    await user.click(trigger);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it('hands paging to the server in server mode', async () => {
    const user = userEvent.setup();
    const onPaginationChange = vi.fn();
    renderTable({
      server: {
        total: 40,
        pagination: { pageIndex: 0, pageSize: 10 },
        onPaginationChange,
        sorting: [],
        onSortingChange: vi.fn(),
        filters: [],
        onFiltersChange: vi.fn(),
        filterOptions: {},
      },
    });
    expect(screen.getByText('40 total')).toBeInTheDocument();
    expect(screen.getByText('of 4')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Next' }));
    expect(onPaginationChange).toHaveBeenCalled();
  });
});
