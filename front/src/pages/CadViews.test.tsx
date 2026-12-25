import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api, fetchPreviewBlob } from '../api';
import type { ModelryxViewer, ModelViewState } from '../viewer';
import { ModelPmiPanel, useModelPmi } from './ModelPmi';
import { ModelViewsPanel } from './ModelViews';
import type { PmiAnnotation, PmiView } from './pmiText';
import { useCadViews } from './useCadViews';
import { useModelViews } from './useModelViews';

vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: vi.fn(),
  fetchPreviewBlob: vi.fn(),
}));

const dimension = (stable_id: string, value: number, hidden = false): PmiAnnotation => ({
  stable_id,
  type: 'DIMENSION',
  value,
  unit: 'mm',
  picture: `picture-${stable_id}`,
  hidden,
});
const annotations = [dimension('a', 10), dimension('b', 20, true), dimension('c', 30, true)];
const holes: PmiView = {
  stable_id: 'view-1',
  name: 'Holes',
  direction: [0, 0, 1],
  up: '-y',
  annotations: ['a', 'b'],
};
const bore: PmiView = {
  stable_id: 'view-2',
  name: 'Bore & seat',
  direction: [1, 0, 0],
  up: 'z',
  section: { axis: 'x', position_mm: 12, removed: 'above' },
  hidden_parts: [{ id: 'step-root/2', path: ['Cover:1'] }],
  annotations: ['c'],
};

let camera: number;
let redrawn: () => void;
/** What the viewer remembers about the annotations. */
let kept: Pick<ModelViewState, 'pmi' | 'cadView'>;
/** The state of the saved view that the server has. */
let stored: ModelViewState;
const listeners: Record<string, () => void> = {};
const state = () =>
  ({
    version: 1,
    explosion: 0,
    camera: { up: '-y', size: camera },
    ...kept,
  }) as unknown as ModelViewState;
const viewer = {
  loadAnnotations: vi.fn(() => Promise.resolve()),
  showAnnotations: vi.fn((pmi?: 'shown' | 'all', _?: string[], cadView?: string) => {
    kept = { ...(pmi && { pmi }), ...(pmi && cadView !== undefined && { cadView }) };
  }),
  selectAnnotation: vi.fn(),
  lookAtAnnotation: vi.fn(),
  showAnnotationView: vi.fn(),
  applyViewState: vi.fn(({ pmi, cadView }: ModelViewState) => {
    kept = { ...(pmi && { pmi }), ...(cadView !== undefined && { cadView }) };
    return { missingParts: 0, measurementsLeftOut: 0 };
  }),
  fitAll: vi.fn(() => {
    camera = 2;
  }),
  getViewState: () => state(),
  isShowing: (shown: ModelViewState) =>
    shown.camera.size === camera && shown.pmi === kept.pmi && shown.cadView === kept.cadView,
  on: (event: string, listener: () => void) => {
    listeners[event] = listener;
    return () => undefined;
  },
};
const adopt = vi.fn();
let page: { pmi: ReturnType<typeof useModelPmi>; cadViews: ReturnType<typeof useCadViews> };
let pictures: boolean;

function Page({ shown = 'v2', compact = false }: { shown?: string; compact?: boolean }) {
  const { search } = useLocation();
  const versions = { shown, current: 'v2' };
  const shared = { viewer: viewer as unknown as ModelryxViewer, versions, adopt };
  const pmi = useModelPmi({ ...shared, revisionId: 'rev' });
  const views = useModelViews({
    ...shared,
    revisionId: 'rev',
    compact,
    missingCadView: pmi.missingView,
    adopt: (saved) => pmi.adopt(saved.pmi, saved.cadView),
  });
  const cadViews = useCadViews({
    ...shared,
    pmi,
    compact: compact ? () => views.setListOpen(false) : undefined,
  });
  page = { pmi, cadViews };
  return (
    <>
      <button onClick={() => views.setListOpen(true)}>Views</button>
      <button onClick={pmi.toggle}>PMI</button>
      <output data-testid="address">{search}</output>
      <ModelPmiPanel pmi={pmi} cadViews={cadViews} exploded={false} />
      <ModelViewsPanel views={views} cadViews={cadViews} />
    </>
  );
}
const start = (address = '/', props: Parameters<typeof Page>[0] = {}) => {
  render(
    <MemoryRouter initialEntries={[address]}>
      <Page {...props} />
    </MemoryRouter>
  );
  return userEvent.setup();
};
const address = () =>
  Object.fromEntries(new URLSearchParams(screen.getByTestId('address').textContent!));
const openBar = () => screen.findByRole('group', { name: 'Open view of the CAD file' });
const savedBar = () => screen.findByRole('group', { name: 'Open view' });
const drawn = () => viewer.showAnnotations.mock.lastCall;
const posted = () =>
  (vi.mocked(api).mock.calls.find(([, method]) => method === 'POST')?.[2] as { state: object })
    .state;
const saveAs = async (user: ReturnType<typeof userEvent.setup>, name: string) => {
  await press(user, 'Views');
  await press(user, 'Save this view');
  await user.type(screen.getByRole('textbox', { name: 'Name' }), name);
  await press(user, 'Save');
};
const rows = () =>
  within(screen.getByRole('region', { name: 'Dimensions and tolerances' }))
    .getAllByRole('listitem')
    .map((row) => row.textContent);
const press = (user: ReturnType<typeof userEvent.setup>, name: string | RegExp) =>
  user.click(screen.getByRole('button', { name }));

describe('views from the CAD file', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    camera = 1;
    kept = {};
    stored = state();
    pictures = true;
    redrawn = () => listeners.redrawn();
    vi.mocked(fetchPreviewBlob).mockResolvedValue(new Blob(['glb']));
    vi.mocked(api).mockImplementation(async (path, method) => {
      if (path.includes('/preview/pmi'))
        return { annotations, views: [holes, bore], pictures } as never;
      if (path.endsWith('/model-views') && method !== 'POST')
        return { views: [], can_share: true } as never;
      return {
        id: 'saved',
        revision_id: 'rev',
        snapshot_id: 'v2',
        name: 'Mine',
        state: stored,
      } as never;
    });
  });

  it('are listed first, and show their own annotations, also those that are hidden', async () => {
    const user = start();
    await press(user, 'Views');
    const list = await screen.findByRole('region', { name: '3D views' });
    expect(await within(list).findByText('From the CAD file')).toBeInTheDocument();
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((row) => row.textContent)
    ).toEqual(['Holes2 annotations', 'Bore & seat1 annotation · cut · 1 part hidden']);
    // There are views, although nobody saved one here.
    expect(within(list).queryByText(/No views yet/)).toBeNull();
    await press(user, /^Holes/);
    expect(address()).toEqual({ section: 'preview', cadView: 'Holes' });
    expect(await openBar()).toHaveTextContent('Holesfrom the CAD file');
    expect(viewer.showAnnotationView).toHaveBeenCalledExactlyOnceWith(holes);
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a', 'picture-b'], 'Holes']));
    // Once the pictures are there, everything fits into the window.
    expect(viewer.fitAll).toHaveBeenCalledOnce();
    expect(rows()).toEqual(['10 mm', '20 mm']);
    expect(screen.getByText(/2 of 3, in this view\./)).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'View' })).toHaveValue('Holes');
    // The controls follow the model, which now stands on its head.
    expect(adopt).toHaveBeenLastCalledWith(state());
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('says when the picture was changed, and returns to it', async () => {
    const user = start('/?cadView=Holes');
    await waitFor(() => expect(viewer.fitAll).toHaveBeenCalledOnce());
    act(redrawn);
    expect(await openBar()).not.toHaveTextContent('changed');
    camera = 5;
    act(redrawn);
    expect(await openBar()).toHaveTextContent('changed');
    await press(user, 'Reset');
    expect(viewer.showAnnotationView).toHaveBeenCalledTimes(2);
    expect(viewer.fitAll).toHaveBeenCalledTimes(2);
    act(redrawn);
    expect(await openBar()).not.toHaveTextContent('changed');
    // Other annotations are another picture, too.
    await press(user, 'PMI');
    expect(await openBar()).toHaveTextContent('changed');
  });

  it('can be chosen where the annotations are read', async () => {
    const user = start();
    await screen.findByTestId('address');
    await waitFor(() => expect(api).toHaveBeenCalled());
    await press(user, 'PMI');
    const choice = await screen.findByRole('combobox', { name: 'View' });
    expect(
      within(choice)
        .getAllByRole('option')
        .map((option) => option.textContent)
    ).toEqual(['All', 'Holes (2)', 'Bore & seat (1)']);
    // Without a view, those that the CAD system hides stay hidden.
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a'], undefined]));
    await user.selectOptions(choice, 'Bore & seat');
    expect(viewer.showAnnotationView).toHaveBeenLastCalledWith(bore);
    expect(address()).toEqual({ section: 'preview', cadView: 'Bore & seat' });
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-c'], 'Bore & seat']));
    expect(await openBar()).toHaveTextContent('from the CAD file · 1 part hidden');
    // What it hides does not take up room.
    expect(viewer.fitAll).toHaveBeenLastCalledWith(0, true);
    await user.selectOptions(choice, 'All');
    expect(address()).toEqual({ section: 'preview' });
    expect(screen.queryByRole('group', { name: 'Open view of the CAD file' })).toBeNull();
    expect(rows()).toHaveLength(3);
  });

  it('open from a link of their version, whose name can have any characters', async () => {
    const copy = vi.fn(() => Promise.resolve());
    const user = start('/?cadView=Bore+%26+seat', { shown: 'v1' });
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: copy } });
    await openBar();
    await press(user, 'Views');
    await screen.findByText('From the CAD file');
    await press(user, 'Copy link to Bore & seat');
    const field = await screen.findByRole('textbox', { name: 'Link' });
    const link = new URL((field as HTMLInputElement).value);
    expect(Object.fromEntries(link.searchParams)).toEqual({
      section: 'preview',
      version: 'v1',
      cadView: 'Bore & seat',
    });
  });

  it('says when this version has no such view', async () => {
    const user = start('/?cadView=Gone');
    expect(await screen.findByRole('alert')).toHaveTextContent('has no view “Gone”');
    expect(viewer.showAnnotationView).not.toHaveBeenCalled();
    await press(user, 'Close');
    expect(address()).toEqual({});
  });

  it('gives way to a saved view, and the other way round', async () => {
    const user = start('/?view=saved');
    await screen.findByRole('group', { name: 'Open view' });
    await press(user, 'Views');
    await screen.findByText('From the CAD file');
    await press(user, /^Holes/);
    await openBar();
    expect(address()).toEqual({ section: 'preview', cadView: 'Holes' });
    expect(screen.queryByRole('group', { name: 'Open view' })).toBeNull();
  });

  it('are remembered by a saved view, which shows the same annotations', async () => {
    const user = start('/?cadView=Holes');
    await waitFor(() => expect(viewer.fitAll).toHaveBeenCalledOnce());
    await saveAs(user, 'Mine');
    await savedBar();
    expect(posted()).toMatchObject({ pmi: 'shown', cadView: 'Holes' });
    expect(address()).toEqual({ section: 'preview', view: 'saved' });
  });

  it('are found again by a saved view, before their annotations are known', async () => {
    kept = { pmi: 'shown', cadView: 'Holes' };
    stored = state();
    kept = {};
    const user = start('/?view=saved');
    expect(await savedBar()).toHaveTextContent('Mine');
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a', 'picture-b'], 'Holes']));
    // The camera is that of the saved view.
    expect(viewer.fitAll).not.toHaveBeenCalled();
    expect(viewer.showAnnotationView).not.toHaveBeenCalled();
    expect(rows()).toEqual(['10 mm', '20 mm']);
    expect(screen.getByRole('combobox', { name: 'View' })).toHaveValue('Holes');
    act(redrawn);
    expect(await savedBar()).not.toHaveTextContent('changed');
    // Another choice of annotations is another picture.
    await user.selectOptions(screen.getByRole('combobox', { name: 'View' }), 'All');
    act(redrawn);
    expect(await savedBar()).toHaveTextContent('changed');
    expect(rows()).toHaveLength(3);
    await press(user, 'Reset');
    act(redrawn);
    expect(await savedBar()).not.toHaveTextContent('changed');
    expect(rows()).toEqual(['10 mm', '20 mm']);
  });

  it('are named by a saved view when this version does not have them', async () => {
    kept = { pmi: 'shown', cadView: 'Gone' };
    stored = state();
    kept = {};
    const user = start('/?view=saved');
    expect(await savedBar()).toHaveTextContent('has no view “Gone”');
    // The usual annotations are shown instead, and this is not a change by the user.
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a'], 'Gone']));
    expect(rows()).toHaveLength(3);
    act(redrawn);
    expect(await savedBar()).not.toHaveTextContent('changed');
    // A view that is saved from this has no reason to name it.
    await saveAs(user, 'New');
    await waitFor(() => expect(posted()).toMatchObject({ pmi: 'shown' }));
    expect(posted()).not.toHaveProperty('cadView');
  });

  it('do not come back when a saved view was opened before their pictures were there', async () => {
    let arrive: (blob: Blob) => void = () => undefined;
    vi.mocked(fetchPreviewBlob).mockReturnValue(new Promise((resolve) => (arrive = resolve)));
    kept = { pmi: 'shown', cadView: 'Bore & seat' };
    stored = state();
    kept = {};
    const user = start('/?cadView=Holes');
    await openBar();
    await saveAs(user, 'Mine');
    await savedBar();
    await act(async () => arrive(new Blob(['glb'])));
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-c'], 'Bore & seat']));
    await press(user, 'Show all');
    expect(viewer.fitAll).toHaveBeenCalledOnce();
    expect(screen.queryByRole('group', { name: 'Open view of the CAD file' })).toBeNull();
  });

  it('are shown for an answer, without the page address, also only in part', async () => {
    const user = start();
    await waitFor(() => expect(page.pmi.settled).toBe(true));
    act(() => void expect(page.cadViews.look('Gone')).toBe(false));
    act(() => void expect(page.cadViews.look('Holes')).toBe(true));
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a', 'picture-b'], 'Holes']));
    expect(address()).toEqual({});
    expect(adopt).toHaveBeenCalled();
    expect(screen.getByRole('combobox', { name: 'View' })).toHaveValue('Holes');
    // One of them, which the CAD system hides outside of this view.
    act(() => void page.pmi.ask(['b'], 'fit', 'Holes'));
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-b'], 'Holes']));
    expect(rows()).toEqual(['20 mm']);
    expect(screen.getByText(/1 of 3, as asked\./)).toBeInTheDocument();
    // The whole view can be chosen again.
    await user.selectOptions(screen.getByRole('combobox', { name: 'View' }), 'Holes');
    expect(rows()).toEqual(['10 mm', '20 mm']);
  });

  it('works without pictures, and closes the list where there is little room', async () => {
    pictures = false;
    const user = start('/', { compact: true });
    await press(user, 'Views');
    await screen.findByText('From the CAD file');
    await press(user, /^Holes/);
    await openBar();
    expect(screen.queryByRole('region', { name: '3D views' })).toBeNull();
    expect(viewer.fitAll).toHaveBeenCalledOnce();
    expect(fetchPreviewBlob).not.toHaveBeenCalled();
  });
});
