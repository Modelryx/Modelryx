import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { ComponentPanel, PreviewDock, type PreviewRecord } from './PreviewPanels';
import { ModelStructure } from './ModelStructure';
import { PanelResize, usePanelWidth } from '../components/PanelResize';
import type { ModelryxBomItem } from '../viewer';

const path = '/items/i1/revisions/r1';
const nodes = new Map<string, ModelryxBomItem>(
  ['root', 'a', 'b', 'c'].map((id) => [
    id,
    {
      occurrenceId: id,
      partId: 'part-' + id,
      name: id === 'root' ? 'Assembly' : 'Shaft ' + id,
      parentOccurrenceId: id === 'root' ? undefined : 'root',
      revision: 'A',
      material: 'Steel',
    },
  ])
);
function record(id: string, revision = 'A', quantity = 1): PreviewRecord {
  return {
    previewId: id,
    ambiguous: false,
    node: {
      id,
      occurrence_key: id,
      source_reference: '',
      reference_designator: 'D' + id,
      is_suppressed: false,
      is_visible: true,
      children: [],
      quantity,
      child_item: {
        id: 'shaft',
        item_number: 'MX-10',
        item_type: 'PART',
        status: 'ACTIVE',
        name: 'Shaft',
      },
      child_revision: {
        id: 'rev-' + revision,
        revision_code: revision,
        native_format: 'ipt',
        cad_system: 'Inventor',
        state: 'READY',
        lifecycle_state: 'RELEASED',
        checkout_status: 'CHECKED_IN',
        created_at: '2026-12-01',
      },
    },
  };
}
const records = [
  record('a', 'A', 2),
  record('b'),
  record('c', 'B'),
  { ...record('d', 'C'), ambiguous: true },
  { ...record('e', 'D'), previewId: undefined },
  record('missing', 'E'),
];

function renderDock(selected: string[] = []) {
  const select = vi.fn();
  render(
    <MemoryRouter>
      <PreviewDock
        path={path}
        revisionId="r1"
        snapshotId="v2"
        ready
        assembly={{ records, pending: false, unavailable: false }}
        nodes={nodes}
        selected={selected}
        select={select}
      />
    </MemoryRouter>
  );
  return { select, user: userEvent.setup() };
}

describe('Engineering preview', () => {
  it('groups quantities by referenced revision and selects all linked occurrences', async () => {
    const { select, user } = renderDock(['b']);
    await user.click(screen.getByRole('button', { name: 'BOM' }));
    const table = within(screen.getByRole('table'));
    expect(table.getAllByRole('row')).toHaveLength(6);
    const active = table.getByRole('button', { name: 'Shaft', pressed: true });
    expect(active.closest('tr')).toHaveTextContent('ShaftA32Linked');
    await user.click(active);
    expect(select).toHaveBeenCalledWith(['a', 'b']);
    await user.click(screen.getByRole('button', { name: 'Occurrences' }));
    expect(within(screen.getByRole('table')).getAllByRole('row')).toHaveLength(7);
    await user.click(screen.getByText('Da'));
    expect(select).toHaveBeenLastCalledWith(['a']);
  });

  it('flags mismatches and excludes unlinked or ambiguous records from geometry selection', async () => {
    const { user, select } = renderDock();
    await user.click(screen.getByRole('button', { name: /Validation/ }));
    expect(screen.getByText('Model rev A differs')).toBeVisible();
    for (const label of ['Ambiguous link', 'Unmapped', 'Missing preview node']) {
      const row = screen.getByText(label).closest('tr')!;
      expect(within(row).getByRole('button')).toBeDisabled();
      await user.click(row);
    }
    expect(select).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Full structure' })).toHaveAttribute(
      'href',
      path + '?section=structure&version=v2'
    );
    expect(screen.getByRole('link', { name: 'Compare versions' })).toHaveAttribute(
      'href',
      path + '?section=versions&version=v2'
    );
  });

  it('preserves the version on model shortcuts and opens the actual referenced revision for a selection', () => {
    const panel = (selected: string[]) => (
      <MemoryRouter>
        <ComponentPanel
          path={path}
          number="MX-01"
          name="Assembly"
          revision="A"
          snapshotId="v2"
          nodes={nodes}
          links={new Map([['a', records[0]]])}
          selected={selected}
          clear={vi.fn()}
          close={vi.fn()}
          openProperties={vi.fn()}
        />
      </MemoryRouter>
    );
    const { rerender } = render(panel([]));
    expect(screen.getByRole('link', { name: 'Revision properties' })).toHaveAttribute(
      'href',
      path + '?section=properties&version=v2'
    );
    rerender(panel(['a']));
    expect(screen.getByText('Steel')).toBeVisible();
    expect(screen.getByRole('link', { name: 'Open revision' })).toHaveAttribute(
      'href',
      '/items/shaft/revisions/rev-A'
    );
  });

  it('finds an engineering number inside a collapsed branch without changing the expansion state', async () => {
    const user = userEvent.setup();
    render(
      <ModelStructure
        nodes={nodes}
        links={new Map([['a', records[0]]])}
        viewer={null}
        selected={[]}
        modelName="Assembly"
        close={vi.fn()}
        openMenu={vi.fn()}
        refresh={vi.fn()}
      />
    );
    await user.click(screen.getByRole('button', { name: 'Collapse all' }));
    const filter = screen.getByRole('searchbox');
    await user.type(filter, 'mx-10');
    expect(screen.getByRole('button', { name: /^Shaft × 2 · Da/ })).toBeVisible();
    await user.clear(filter);
    expect(screen.queryByRole('button', { name: /^Shaft × 2 · Da/ })).not.toBeInTheDocument();
  });

  it('lets keyboard users resize, restore, and reset the inspector', async () => {
    function Panel() {
      const panel = usePanelWidth('test-inspector-width', 336, 320, 420);
      return <PanelResize panel={panel} side="right" label="Resize inspector" />;
    }
    const user = userEvent.setup();
    const first = render(<Panel />);
    screen.getByRole('separator').focus();
    await user.keyboard('{ArrowLeft}');
    expect(screen.getByRole('separator')).toHaveAttribute('aria-valuenow', '348');
    first.unmount();
    render(<Panel />);
    const separator = screen.getByRole('separator');
    expect(separator).toHaveAttribute('aria-valuenow', '348');
    separator.focus();
    await user.keyboard('{End}{ArrowLeft}');
    expect(separator).toHaveAttribute('aria-valuenow', '420');
    await user.keyboard('{Enter}');
    expect(separator).toHaveAttribute('aria-valuenow', '336');
    localStorage.removeItem('test-inspector-width');
  });
});
