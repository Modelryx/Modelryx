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
  annotations: ['c'],
};

let camera: number;
let redrawn: () => void;
const listeners: Record<string, () => void> = {};
const state = () =>
  ({ version: 1, explosion: 0, camera: { up: '-y', size: camera } }) as unknown as ModelViewState;
const viewer = {
  loadAnnotations: vi.fn(() => Promise.resolve()),
  showAnnotations: vi.fn(),
  selectAnnotation: vi.fn(),
  lookAtAnnotation: vi.fn(),
  showAnnotationView: vi.fn(),
  applyViewState: vi.fn(() => ({ missingParts: 0, measurementsLeftOut: 0 })),
  fitAll: vi.fn(() => {
    camera = 2;
  }),
  getViewState: () => state(),
  isShowing: (shown: ModelViewState) => shown.camera.size === camera,
  on: (event: string, listener: () => void) => {
    listeners[event] = listener;
    return () => undefined;
  },
};
const adopt = vi.fn();
let pictures: boolean;

function Page({ shown = 'v2', compact = false }: { shown?: string; compact?: boolean }) {
  const { search } = useLocation();
  const versions = { shown, current: 'v2' };
  const shared = { viewer: viewer as unknown as ModelryxViewer, versions, adopt };
  const pmi = useModelPmi({ ...shared, revisionId: 'rev' });
  const views = useModelViews({ ...shared, revisionId: 'rev', compact });
  const cadViews = useCadViews({
    ...shared,
    pmi,
    compact: compact ? () => views.setListOpen(false) : undefined,
  });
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
const drawn = () => viewer.showAnnotations.mock.lastCall;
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
    pictures = true;
    redrawn = () => listeners.redrawn();
    vi.mocked(fetchPreviewBlob).mockResolvedValue(new Blob(['glb']));
    vi.mocked(api).mockImplementation(async (path) => {
      if (path.includes('/preview/pmi'))
        return { annotations, views: [holes, bore], pictures } as never;
      if (path.endsWith('/model-views')) return { views: [], can_share: true } as never;
      return { id: 'saved', revision_id: 'rev', snapshot_id: 'v2', name: 'Mine', state } as never;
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
    ).toEqual(['Holes2 annotations', 'Bore & seat1 annotation · cut']);
    // There are views, although nobody saved one here.
    expect(within(list).queryByText(/No views yet/)).toBeNull();
    await press(user, /^Holes/);
    expect(address()).toEqual({ section: 'preview', cadView: 'Holes' });
    expect(await openBar()).toHaveTextContent('Holesfrom the CAD file');
    expect(viewer.showAnnotationView).toHaveBeenCalledExactlyOnceWith(holes);
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a', 'picture-b']]));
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
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-a']]));
    await user.selectOptions(choice, 'Bore & seat');
    expect(viewer.showAnnotationView).toHaveBeenLastCalledWith(bore);
    expect(address()).toEqual({ section: 'preview', cadView: 'Bore & seat' });
    await waitFor(() => expect(drawn()).toEqual(['shown', ['picture-c']]));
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
