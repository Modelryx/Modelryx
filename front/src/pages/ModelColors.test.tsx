import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api';
import type { ColorShape, ModelryxViewer } from '../viewer';
import { ModelColorsPanel, useModelColors } from './ModelColors';
import type { ColorBy, PreviewPartData } from './partColors';

vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: vi.fn(),
}));

const part = (id: string, material: string | null, release_state: string) => ({
  item_id: id,
  item_number: id,
  item_name: id,
  item_type: 'PART',
  revision_id: id,
  revision_code: 'A',
  material,
  class_path: [],
  standard_status: null,
  release_state,
});
const link = (preview_id: string, revision_id: string) => ({
  preview_id,
  revision_id,
  by_name: false,
});
let data: PreviewPartData;
let shapes: ColorShape[];
let visible: Set<string>;
const viewer = {
  getColorShapes: vi.fn(() => shapes),
  colorParts: vi.fn(),
  selectShapes: vi.fn(),
  isAnyShapeVisible: (ids: string[]) => ids.some((id) => visible.has(id)),
  showShapes: vi.fn((ids: string[], show: boolean) =>
    ids.forEach((id) => (show ? visible.add(id) : visible.delete(id)))
  ),
};
const refresh = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  shapes = ['a', 'b', 'c'].map((id) => ({ id, path: ['root', id] }));
  visible = new Set(['a', 'b', 'c']);
  data = {
    parts: [part('one', 'Steel', 'RELEASED'), part('two', null, 'WORKING')],
    links: [link('a', 'one'), link('b', 'one'), link('c', 'two')],
    unlinked: 2,
    whole: null,
  };
  vi.mocked(api).mockImplementation(async () => data as never);
});

function Harness({ selected = [] as string[], saved }: { selected?: string[]; saved?: ColorBy }) {
  const colors = useModelColors({
    viewer: viewer as unknown as ModelryxViewer,
    revisionId: 'rev',
    snapshotId: 'v1',
  });
  return (
    <>
      <button onClick={colors.toggle}>Color</button>
      <button onClick={() => colors.adopt(saved)}>Open saved view</button>
      <ModelColorsPanel
        colors={colors}
        viewer={viewer as unknown as ModelryxViewer}
        selected={selected}
        refresh={refresh}
      />
    </>
  );
}
const panel = () => screen.findByRole('region', { name: 'Color by' });
const rows = () => screen.getAllByRole('listitem').map((row) => row.textContent);
const painted = () => {
  const [by, colors] = viewer.colorParts.mock.lastCall! as [string, Map<string, string>];
  return [by, colors && new Set(colors.values()).size, colors && [...colors.keys()].join()];
};

describe('coloring by data', () => {
  it('loads the data when it is opened and starts with what there is', async () => {
    const user = userEvent.setup();
    render(<Harness selected={['b']} />);
    expect(api).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Color' }));
    const box = await panel();
    await waitFor(() => expect(rows()).toEqual(['Steel2', 'No material1']));
    expect(api).toHaveBeenCalledWith('/revisions/rev/preview/part-data?snapshot_id=v1');
    expect(painted()).toEqual(['material', 2, 'a,b,c']);
    expect(within(box).getByRole('option', { name: 'Class (no data)' })).toBeDisabled();
    expect(box).toHaveTextContent('2 BOM lines have no part in the 3D model.');
    // The legend says what the selected part is, for those who cannot tell the colors apart.
    const current = screen.getAllByRole('listitem').filter((row) => row.dataset.current);
    expect(current.map((row) => row.textContent)).toEqual(['Steel2']);
  });

  it('changes the data, and returns to the CAD colors', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Color' }));
    await screen.findByText('Steel');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Color parts by' }), 'release');
    expect(rows()).toEqual(['Working1', 'Released2']);
    expect(painted()[0]).toBe('release');
    await user.click(screen.getByRole('button', { name: 'Show CAD colors' }));
    expect(screen.queryByRole('region')).toBeNull();
    expect(viewer.colorParts.mock.lastCall).toEqual([undefined]);
  });

  it('selects and hides the parts of a row', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Color' }));
    await user.click(await screen.findByRole('button', { name: /Steel/ }));
    expect(viewer.selectShapes).toHaveBeenCalledWith(['a', 'b']);
    await user.click(screen.getByRole('checkbox', { name: 'Show Steel' }));
    expect(viewer.showShapes).toHaveBeenCalledWith(['a', 'b'], false);
    expect(refresh).toHaveBeenCalledOnce();
  });

  it('follows a saved view, also when its data is gone', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<Harness saved="class" />);
    await user.click(screen.getByRole('button', { name: 'Open saved view' }));
    await waitFor(() => expect(rows()).toEqual(['No class3']));
    expect(painted()[0]).toBe('class');
    rerender(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Open saved view' }));
    expect(screen.queryByRole('region')).toBeNull();
  });

  it('still shows materials of the 3D file without access to the items', async () => {
    vi.mocked(api).mockRejectedValue(new Error('A referenced component is not authorized'));
    shapes = [{ id: 'a', path: ['a'], material: 'Brass' }];
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Color' }));
    const box = await panel();
    await waitFor(() => expect(rows()).toEqual(['Brass1']));
    expect(box).toHaveTextContent('Only materials from the 3D file can be shown.');
    expect(within(box).getByRole('option', { name: 'Release state (no data)' })).toBeDisabled();
  });

  it('says when there is nothing to color by', async () => {
    data = { parts: [], links: [], unlinked: 0, whole: null };
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Color' }));
    const box = await panel();
    await waitFor(() => expect(box).toHaveTextContent('There is no material, class or state'));
    expect(viewer.colorParts.mock.calls.every(([by]) => by === undefined)).toBe(true);
  });
});
