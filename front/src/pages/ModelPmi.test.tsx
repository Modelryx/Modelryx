import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api, fetchPreviewBlob } from '../api';
import type { AnnotationMode, ModelryxViewer } from '../viewer';
import { ModelPmiPanel, useModelPmi, type ModelPmi } from './ModelPmi';
import type { PmiAnnotation } from './pmiText';

vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: vi.fn(),
  fetchPreviewBlob: vi.fn(),
}));

const annotations: PmiAnnotation[] = [
  {
    stable_id: 'hole',
    type: 'DIMENSION',
    subtype: 'diameter',
    value: 12,
    unit: 'mm',
    fit: 'H7',
    name: 'Diameter Dimension 1',
    picture: 'p1',
  },
  { stable_id: 'place', type: 'GDT', subtype: 'position', value: 0.2, unit: 'mm', picture: 'p1' },
  { stable_id: 'inside', type: 'DIMENSION', value: 5, unit: 'mm', picture: 'p2', hidden: true },
  { stable_id: 'radii', type: 'DIMENSION', subtype: 'radius', value: 1, unit: 'mm', count: 4 },
  { stable_id: 'note', type: 'NOTE', text: 'Remove sharp edges' },
];

let picked: (event: { picture: string }) => void;
const makeViewer = () => ({
  loadAnnotations: vi.fn(() => Promise.resolve()),
  showAnnotations: vi.fn(),
  selectAnnotation: vi.fn(),
  lookAtAnnotation: vi.fn(),
  fitAll: vi.fn(),
  on: vi.fn((_: string, listener: typeof picked) => {
    picked = listener;
    return () => undefined;
  }),
});
let viewer: ReturnType<typeof makeViewer>;
let adopt: (mode: AnnotationMode | undefined) => void;
let pmi: ModelPmi;

function Page({ model = viewer, exploded = false, snapshotId }: PageProps) {
  pmi = useModelPmi({
    viewer: model as unknown as ModelryxViewer,
    revisionId: 'rev',
    snapshotId,
  });
  adopt = pmi.adopt;
  return (
    <>
      {pmi.available && <button onClick={pmi.toggle}>PMI</button>}
      <ModelPmiPanel
        pmi={pmi}
        cadViews={{ list: [], select: vi.fn(), showAll: pmi.showAll }}
        exploded={exploded}
      />
    </>
  );
}
type PageProps = { model?: typeof viewer; exploded?: boolean; snapshotId?: string };

const open = async (props: PageProps = {}) => {
  const result = render(<Page {...props} />);
  await userEvent.click(await screen.findByRole('button', { name: 'PMI' }));
  return result;
};
const row = (name: string | RegExp) => screen.getByRole('button', { name });

describe('dimensions and tolerances on the model', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    viewer = makeViewer();
    vi.mocked(api).mockResolvedValue({ annotations, pictures: true } as never);
    vi.mocked(fetchPreviewBlob).mockResolvedValue(new Blob(['glb']));
  });

  it('is offered only for a model that has some', async () => {
    vi.mocked(api).mockResolvedValue({ annotations: [], pictures: false } as never);
    render(<Page snapshotId="v 1" />);
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/revisions/rev/preview/pmi?snapshot_id=v%201')
    );
    expect(screen.queryByRole('button', { name: 'PMI' })).not.toBeInTheDocument();
  });

  it('loads the pictures when they are wanted, and lists everything', async () => {
    await open();
    await waitFor(() =>
      expect(viewer.showAnnotations).toHaveBeenLastCalledWith('shown', ['p1', 'p1'], undefined)
    );
    expect(fetchPreviewBlob).toHaveBeenCalledExactlyOnceWith(
      '/revisions/rev/preview/pmi/model',
      expect.anything()
    );
    // Pictures around the model can be outside the view.
    expect(viewer.fitAll).toHaveBeenCalledOnce();
    const dimensions = within(screen.getByRole('list', { name: 'Dimensions' }));
    expect(dimensions.getAllByRole('button').map((button) => button.textContent)).toEqual([
      'Ø 12 H7 mm',
      '5 mmhidden',
      '4 × R 1 mm',
    ]);
    await userEvent.click(screen.getByRole('checkbox', { name: /Also show 1 that is hidden/ }));
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith('all', ['p1', 'p1', 'p2'], undefined);
    // Switched off and on again, nothing is loaded twice.
    await userEvent.click(row('Hide dimensions and tolerances'));
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith(undefined);
    expect(screen.queryByRole('region')).not.toBeInTheDocument();
    await userEvent.click(row('PMI'));
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith('shown', ['p1', 'p1'], undefined);
    expect(fetchPreviewBlob).toHaveBeenCalledOnce();
  });

  it('turns the model to a chosen one', async () => {
    await open();
    await waitFor(() => expect(viewer.fitAll).toHaveBeenCalled());
    await userEvent.click(row(/^4 × R 1 mm/));
    const target = { id: 'radii', picture: undefined, label: '4 × R 1 mm' };
    expect(viewer.lookAtAnnotation).toHaveBeenLastCalledWith(target, 0);
    expect(viewer.selectAnnotation).toHaveBeenLastCalledWith(target);
    expect(row(/^4 × R 1 mm/)).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(row(/^4 × R 1 mm/));
    expect(viewer.lookAtAnnotation).toHaveBeenCalledOnce();
    expect(viewer.selectAnnotation).toHaveBeenLastCalledWith(undefined);
  });

  it('marks what was clicked on in the model, one after the other if they share a picture', async () => {
    await open();
    await waitFor(() => expect(viewer.fitAll).toHaveBeenCalled());
    const pressed = () => screen.getByRole('button', { pressed: true }).textContent;
    act(() => picked({ picture: 'p1' }));
    expect(pressed()).toBe('Ø 12 H7 mm');
    act(() => picked({ picture: 'p1' }));
    expect(pressed()).toContain('Position');
    act(() => picked({ picture: 'p1' }));
    expect(pressed()).toBe('Ø 12 H7 mm');
    // The user is looking at it already.
    expect(viewer.lookAtAnnotation).not.toHaveBeenCalled();
  });

  it('finds by value, kind and the name in the CAD system', async () => {
    await open({ exploded: true });
    expect(screen.getByText(/Not shown on the model while it is exploded/)).toBeInTheDocument();
    const find = screen.getByRole('searchbox');
    const rows = () => screen.queryAllByRole('listitem').map((item) => item.textContent);
    await userEvent.type(find, 'h7');
    expect(rows()).toEqual(['Ø 12 H7 mm']);
    await userEvent.clear(find);
    await userEvent.type(find, 'POSITION');
    expect(rows()).toEqual(['Position 0.2 mm']);
    await userEvent.clear(find);
    await userEvent.type(find, 'dimension 1');
    expect(rows()).toEqual(['Ø 12 H7 mm']);
    await userEvent.type(find, 'x');
    expect(screen.getByText('Nothing found.')).toBeInTheDocument();
  });

  it('shows only what an answer is about', async () => {
    render(<Page />);
    // The answer can be faster than the list of annotations.
    act(() => void expect(pmi.ask(['hole', 'radii'], 'look')).toBe(true));
    await waitFor(() => expect(viewer.fitAll).toHaveBeenCalledOnce());
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith('shown', ['p1'], undefined);
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByText(/^2 of 5, as asked\./)).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    await userEvent.click(row('Show all'));
    expect(screen.getAllByRole('listitem')).toHaveLength(5);
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith('shown', ['p1', 'p1'], undefined);
    expect(viewer.fitAll).toHaveBeenCalledTimes(2);
    // Asked for by itself, a hidden one is shown too, and the model turns to it.
    act(() => void pmi.ask(['inside'], 'look'));
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith('shown', ['p2'], undefined);
    const target = { id: 'inside', picture: 'p2', label: '5 mm' };
    expect(viewer.lookAtAnnotation).toHaveBeenCalledExactlyOnceWith(target, 0);
    expect(viewer.selectAnnotation).toHaveBeenLastCalledWith(target);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    // Together with other changes, the picture is left alone.
    act(() => void pmi.ask([]));
    expect(screen.getAllByRole('listitem')).toHaveLength(5);
    expect(viewer.fitAll).toHaveBeenCalledTimes(2);
    act(() => void expect(pmi.ask(['gone'], 'look')).toBe(false));
    expect(screen.getAllByRole('listitem')).toHaveLength(5);
    // Switched off and on by hand, they are all there.
    act(() => void pmi.ask(['hole'], 'look'));
    await userEvent.click(row('Hide dimensions and tolerances'));
    await userEvent.click(row('PMI'));
    expect(screen.getAllByRole('listitem')).toHaveLength(5);
  });

  it('opens with a saved view, without moving its camera', async () => {
    render(<Page />);
    await screen.findByRole('button', { name: 'PMI' });
    act(() => adopt('all'));
    await waitFor(() =>
      expect(viewer.showAnnotations).toHaveBeenLastCalledWith('all', ['p1', 'p1', 'p2'], undefined)
    );
    expect(viewer.fitAll).not.toHaveBeenCalled();
    act(() => adopt(undefined));
    expect(viewer.showAnnotations).toHaveBeenLastCalledWith(undefined);
  });

  it('keeps the list when the pictures cannot be loaded, and tries again', async () => {
    vi.mocked(fetchPreviewBlob).mockRejectedValueOnce(new Error('Not found'));
    await open();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The pictures could not be loaded. Not found'
    );
    expect(row(/H7/)).toBeInTheDocument();
    await userEvent.click(row('Try again'));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(viewer.loadAnnotations).toHaveBeenCalledOnce();
  });

  it('loads the pictures of another model anew', async () => {
    const { rerender } = await open();
    await waitFor(() => expect(viewer.loadAnnotations).toHaveBeenCalledOnce());
    const other = makeViewer();
    rerender(<Page model={other} />);
    await waitFor(() => expect(other.loadAnnotations).toHaveBeenCalledOnce());
  });
});
