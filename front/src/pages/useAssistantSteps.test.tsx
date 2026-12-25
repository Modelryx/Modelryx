import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssistantViewerCommand, AssistantViewerSection } from '../api';
import { ViewerSteps, ViewerStepsContext } from '../assistant/viewerSteps';
import { ViewerStepStatus } from '../assistant/ViewerStepStatus';
import type { ModelryxViewer, ModelViewState, SectionView } from '../viewer';
import { useAssistantSteps } from './useAssistantSteps';

/** A viewer whose picture is only a list of what was done to it. */
let picture: string[];
let selected: string[];
let explodes: boolean;
let section: SectionView | undefined;
const done = (what: string) => (ids?: string[]) => {
  picture = [...picture, ids ? `${what} ${ids.join('+')}` : what];
};
const viewer = {
  getViewState: () =>
    ({ version: 1, selected: picture, section, explosion: 0 }) as unknown as ModelViewState,
  getSection: () => section,
  moveSection: (toward: string, by: number) => {
    if (toward === 'up') return false;
    done(`move ${toward} ${by}`)();
    return true;
  },
  applyViewState: vi.fn((state: ModelViewState) => {
    picture = state.selected;
  }),
  occurrencesWithShape: () => new Set(['a', 'b', 'c']),
  getSelectedOccurrences: () => selected.map((occurrenceId) => ({ occurrenceId })),
  isOccurrenceVisible: (id: string) => id !== 'b',
  hideOccurrences: done('hide'),
  showAll: done('show all'),
  canExplode: () => explodes,
  setExplosion: (amount: number) => done(`explode ${amount}`)(),
  setView: (side: string) => done(`look from ${side}`)(),
  setSection: (value?: SectionView) => done(value ? `flipped ${value.flipped}` : 'no cut')(),
  cutThrough: (ids?: string[], axis?: string, position?: number) =>
    done(`cut ${axis ?? 'any'} ${ids?.join('+') ?? position ?? 'middle'}`)(),
  selectOccurrences: done('select'),
  isolateOccurrences: done('isolate'),
  showOccurrences: done('show'),
  fitVisible: done('fit visible'),
  fitSelection: done('fit selection'),
} as unknown as ModelryxViewer;
const adopt = vi.fn();
const refresh = vi.fn();
const adoptCut = vi.fn();
const color = vi.fn();
const clashes = {
  available: true,
  ask: vi.fn(),
  back: vi.fn(),
  forgetPlace: vi.fn(),
  closeList: vi.fn(),
};
const pmi = { open: false, ask: vi.fn(() => true), adopt: vi.fn(), restoreAsked: vi.fn() };

const cadViews = { look: vi.fn((name: string) => name === 'MBD_A') };

const nothing = {
  type: 'SET_VIEW',
  snapshot_id: 'v2',
  show_all: false,
  parts: [],
  section: null,
  explosion: null,
  color_by: null,
  look_from: null,
  fit: false,
} as const;
type Step = AssistantViewerCommand['parts'][number];
const cut = (change: Partial<AssistantViewerSection> = {}): AssistantViewerSection => ({
  axis: null,
  through: null,
  position: null,
  move: null,
  flip: false,
  ...change,
});
const step = (ids: string[], what: Step['do'] = 'select'): Step => ({
  ids,
  selected: false,
  do: what,
});
const command = (
  id: string,
  ids: string[],
  change: Partial<AssistantViewerCommand> & { do?: Step['do'] } = {}
): AssistantViewerCommand => {
  const { do: what, ...values } = change;
  return { ...nothing, id, parts: ids.length ? [step(ids, what)] : [], ...values };
};

function Model(props: Partial<Parameters<typeof useAssistantSteps>[0]>) {
  useAssistantSteps({
    viewer,
    revisionId: 'rev',
    shownVersion: 'v2',
    busy: false,
    adopt,
    adoptCut,
    color,
    clashes,
    pmi: { ...pmi, asked: undefined },
    cadViews,
    refresh,
    ...props,
  });
  return null;
}

let steps: ViewerSteps;
function show(model: React.ReactNode, answers = ['one', 'two', 'three']) {
  const page = (content: React.ReactNode) => (
    <ViewerStepsContext.Provider value={steps}>
      {content}
      {answers.map((id) => (
        <section aria-label={id} key={id}>
          <ViewerStepStatus id={id} />
        </section>
      ))}
    </ViewerStepsContext.Provider>
  );
  const { rerender } = render(page(model));
  return (next: React.ReactNode) => rerender(page(next));
}
const answer = (id: string) => screen.getByRole('region', { name: id, hidden: true });
const press = (id: string, name: string) =>
  userEvent.click(
    Array.from(answer(id).querySelectorAll('button')).find(
      (button) => button.textContent === name
    ) ?? document.body
  );
const add = (...values: Parameters<typeof command>) =>
  act(() => steps.add(command(...values), 'rev'));

beforeEach(() => {
  vi.clearAllMocks();
  picture = [];
  selected = [];
  explodes = true;
  section = undefined;
  steps = new ViewerSteps();
});

describe('answers that change the 3D view', () => {
  it('selects or isolates parts and brings them into the picture', () => {
    show(<Model />);
    add('one', ['a', 'b']);
    expect(picture).toEqual(['show a+b', 'select a+b', 'fit selection']);
    expect(answer('one')).toHaveTextContent('Shown in the 3D view.');
    expect(refresh).toHaveBeenCalledOnce();
    picture = [];
    add('two', ['c'], { do: 'isolate' });
    expect(picture).toEqual(['select ', 'isolate c', 'fit visible']);
    // Answers from the history change nothing and say nothing.
    expect(answer('three')).toBeEmptyDOMElement();
  });

  it('says which parts have no shape, and changes nothing without any', () => {
    show(<Model />);
    add('one', ['a', 'x', 'y']);
    expect(answer('one')).toHaveTextContent('2 of 3 parts have no shape there.');
    const before = picture;
    add('two', ['x']);
    expect(picture).toBe(before);
    expect(answer('two')).toHaveTextContent('Nothing was changed.');
    expect(answer('two').querySelector('button')).toBeNull();
  });

  it('hides parts, and shows them again', () => {
    show(<Model />);
    selected = ['a', 'b'];
    add('one', ['b'], { do: 'hide' });
    // The hidden part does not stay selected.
    expect(picture).toEqual(['hide b', 'select a']);
    expect(answer('one')).toHaveTextContent('The 3D view was changed.');
    picture = [];
    add('two', ['b'], { do: 'show' });
    expect(picture).toEqual(['show b']);
    picture = [];
    add('three', [], { show_all: true });
    expect(picture).toEqual(['show all']);
  });

  it('cuts, explodes, colors and turns the model in one step', async () => {
    show(<Model />);
    add('one', ['a'], {
      do: 'isolate',
      section: cut({ axis: 'x', through: { ids: ['a'], selected: false } }),
      explosion: 0.3,
      color_by: 'release',
      look_from: 'top',
    });
    expect(picture).toEqual([
      'select ',
      'isolate a',
      'explode 0.3',
      'look from top',
      'cut x a',
      'fit visible',
    ]);
    expect(color).toHaveBeenCalledWith('release');
    expect(adoptCut).toHaveBeenCalledOnce();
    await press('one', 'Undo');
    expect(picture).toEqual([]);
    picture = [];
    add('two', [], { section: 'off', explosion: 0, color_by: 'cad', fit: true });
    expect(picture).toEqual(['explode 0', 'no cut', 'fit visible']);
    expect(color).toHaveBeenLastCalledWith(undefined);
    picture = [];
    add('three', [], { section: cut() });
    expect(picture).toEqual(['cut any middle']);
    picture = [];
    add('four', [], { explosion: 1 });
    // Parts that moved apart would leave the picture.
    expect(picture).toEqual(['explode 1', 'fit visible']);
  });

  it('moves and turns around the cut that is there', () => {
    show(<Model />, ['one', 'two', 'three', 'four', 'five']);
    const left = cut({ move: { toward: 'left', by: 0.1 } });
    add('one', [], { section: left });
    expect(answer('one')).toHaveTextContent('There is no cut to move. Nothing was changed.');
    section = { axis: 'x', position: 0.5, flipped: false };
    add('two', [], { section: left });
    expect(picture).toEqual(['move left 0.1']);
    add('three', [], { section: cut({ move: { toward: 'up', by: 0.1 } }) });
    expect(answer('three')).toHaveTextContent('the cut does not move in that direction');
    picture = [];
    add('four', [], { section: cut({ flip: true }) });
    expect(picture).toEqual(['flipped true']);
    picture = [];
    add('five', [], { section: cut({ axis: 'y', position: 0.25, flip: true }) });
    expect(picture).toEqual(['cut y 0.25', 'flipped true']);
  });

  it('says what the view is set to', () => {
    const next = show(<Model viewer={null} />);
    expect(steps.view('rev')).toEqual({ open: false });
    next(<Model />);
    selected = Array.from({ length: 30 }, (_, i) => `p${i}`);
    section = { axis: 'x', position: 0.5, flipped: false };
    expect(steps.view('rev')).toEqual({
      open: true,
      selected: selected.slice(0, 20),
      selected_count: 30,
      section,
      explosion: 0,
      color_by: null,
      pmi: false,
    });
    expect(steps.view('other')).toEqual({ open: false });
  });

  it('knows what is selected', () => {
    show(<Model />);
    const hide = { parts: [{ ids: [], selected: true, do: 'hide' as const }] };
    add('one', [], hide);
    expect(answer('one')).toHaveTextContent('No part is selected in the 3D view. Nothing was');
    selected = ['c'];
    add('two', [], hide);
    expect(picture[0]).toBe('hide c');
    picture = [];
    // Selecting nothing clears the selection.
    add('three', [], { parts: [step([])] });
    expect(picture).toEqual(['select ']);
  });

  it('does what it can, and says what is left out', () => {
    show(<Model />);
    explodes = false;
    add('one', [], { explosion: 0.5 });
    expect(answer('one')).toHaveTextContent(
      'This model has no parts to take apart. Nothing was changed.'
    );
    add('two', [], { explosion: 0.5, look_from: 'top' });
    expect(picture).toEqual(['look from top']);
    expect(answer('two')).toHaveTextContent(
      'The 3D view was changed. This model has no parts to take apart.'
    );
    add('three', ['x'], { section: cut({ axis: 'y' }) });
    expect(picture).toEqual(['look from top', 'cut y middle']);
    expect(answer('three')).toHaveTextContent('These parts have no shape in the 3D model.');
  });

  it('undoes one step, or several back to an earlier one', async () => {
    show(<Model />);
    picture = ['start'];
    add('one', ['a']);
    const first = picture;
    add('two', ['b']);
    add('three', ['c']);
    await press('three', 'Undo');
    expect(answer('three')).toHaveTextContent('Undone.');
    expect(answer('two')).toHaveTextContent('Shown in the 3D view.');
    await press('three', 'Show again');
    expect(answer('three')).toHaveTextContent('Shown in the 3D view.');
    await press('two', 'Undo');
    expect(picture).toEqual(first);
    expect(adopt).toHaveBeenLastCalledWith(expect.objectContaining({ selected: first }));
    expect(answer('two')).toHaveTextContent('Undone.');
    expect(answer('three')).toHaveTextContent('Undone.');
    await press('one', 'Undo');
    expect(picture).toEqual(['start']);
  });

  it('waits for the model, and shows every step only once', () => {
    const next = show(<Model viewer={null} />);
    add('one', ['a']);
    expect(answer('one')).toHaveTextContent('Waiting for the 3D view…');
    next(<Model />);
    expect(answer('one')).toHaveTextContent('Shown in the 3D view.');
    const shown = picture;
    // The model was closed and opened again.
    next(<Model viewer={null} />);
    expect(answer('one')).toHaveTextContent('The 3D view was closed since.');
    next(<Model />);
    expect(picture).toBe(shown);
    add('one', ['a']);
    expect(picture).toBe(shown);
  });

  it('lets a user who is busy finish first', async () => {
    const next = show(<Model busy />);
    add('one', ['a']);
    expect(picture).toEqual([]);
    expect(steps.held()).toBe(true);
    next(<Model />);
    expect(picture).toEqual([]);
    await press('one', 'Show in 3D');
    expect(picture).toContain('select a');
    expect(answer('one')).toHaveTextContent('Shown in the 3D view.');
    expect(steps.held()).toBe(false);
  });

  it('leaves other revisions, older versions and newer content alone', () => {
    const next = show(<Model snapshotId="v1" />);
    add('one', ['a']);
    expect(answer('one')).toHaveTextContent('Waiting');
    next(<Model revisionId="other" />);
    expect(answer('one')).toHaveTextContent('Waiting');
    act(() => steps.close('rev'));
    next(<Model />);
    expect(answer('one')).toHaveTextContent('closed');
    add('two', ['a'], { snapshot_id: 'v3' });
    expect(answer('two')).toHaveTextContent('There is a newer version of this model.');
    expect(picture).toEqual([]);
  });

  it('starts the clash check, for all parts or for those that were named', async () => {
    show(<Model />);
    const parts = (...ids: string[]) => ({ ids, selected: false });
    // First the whole picture, which is also the one to return to.
    clashes.back.mockImplementationOnce(() => (picture = ['whole']));
    add('one', [], { clashes: { first: null, second: null } });
    expect(clashes.ask).toHaveBeenLastCalledWith('one', undefined, undefined);
    expect(picture).toEqual(['whole']);
    act(() => steps.report('one', 'No overlaps found.'));
    expect(answer('one').querySelector('p, span')).toHaveTextContent(/^No overlaps found\.$/);
    // Hidden parts would not be compared.
    add('two', [], { clashes: { first: parts('a', 'x'), second: parts('b') } });
    expect(clashes.ask).toHaveBeenLastCalledWith('two', ['a'], ['b']);
    expect(picture).toEqual(['whole', 'show a+b']);
    expect(answer('two')).toHaveTextContent('1 of 3 parts has no shape there.');
    // Other changes leave the list open.
    add('three', ['c']);
    await press('three', 'Undo');
    expect(clashes.closeList).not.toHaveBeenCalled();
    expect(clashes.forgetPlace).toHaveBeenCalledOnce();
    await press('one', 'Undo');
    expect(clashes.closeList).toHaveBeenCalledOnce();
    expect(picture).toEqual(['whole']);
    // It is too late for a result.
    act(() => steps.report('one', 'Late.'));
    expect(answer('one')).not.toHaveTextContent('Late.');
  });

  it('does not start a clash check that says nothing', () => {
    const next = show(<Model clashes={{ ...clashes, available: false }} />);
    add('one', [], { clashes: { first: null, second: null } });
    expect(answer('one')).toHaveTextContent('This model has only one part. Nothing was changed.');
    const parts = (id: string) => ({ ids: [id], selected: false });
    next(<Model />);
    // Without the second part it would be another question.
    add('two', [], { clashes: { first: parts('a'), second: parts('x') } });
    expect(answer('two')).toHaveTextContent('These parts have no shape in the 3D model.');
    expect(clashes.ask).not.toHaveBeenCalled();
  });

  it('shows dimensions and tolerances on the model', async () => {
    const asked = { ids: new Set(['flat']) };
    const next = show(<Model />);
    add('one', [], { pmi: { ids: ['place'] } });
    // Nothing else is asked for, so the model turns to it.
    expect(pmi.ask).toHaveBeenLastCalledWith(['place'], 'look');
    expect(answer('one').querySelector('span')).toHaveTextContent(/^Shown in the 3D view\.$/);
    next(<Model pmi={{ ...pmi, open: true, asked }} />);
    add('two', [], { pmi: { ids: [] }, look_from: 'top' });
    expect(pmi.ask).toHaveBeenLastCalledWith([], 'fit');
    add('three', ['a'], { do: 'isolate', pmi: { ids: ['place'] } });
    expect(pmi.ask).toHaveBeenLastCalledWith(['place'], undefined);
    expect(answer('three')).toHaveTextContent('Shown in the 3D view.');
  });

  it('returns to the dimensions and tolerances that were shown before', async () => {
    const asked = { ids: new Set(['flat']) };
    const state = { version: 1, selected: [], explosion: 0, pmi: 'shown' };
    const annotated = { ...viewer, getViewState: () => state } as unknown as ModelryxViewer;
    show(<Model viewer={annotated} pmi={{ ...pmi, open: true, asked }} />);
    expect(steps.view('rev').pmi).toBe(true);
    add('one', [], { pmi: 'off' });
    expect(pmi.adopt).toHaveBeenLastCalledWith(undefined);
    expect(answer('one')).toHaveTextContent('The 3D view was changed.');
    await press('one', 'Undo');
    expect(adopt).toHaveBeenLastCalledWith(state);
    expect(pmi.restoreAsked).toHaveBeenLastCalledWith(asked);
  });

  it('opens a view of the CAD file, before everything else', () => {
    const state = { version: 1, selected: [], explosion: 0, pmi: 'shown', cadView: 'MBD_A' };
    const opened = { ...viewer, getViewState: () => state } as unknown as ModelryxViewer;
    show(<Model viewer={opened} />);
    expect(steps.view('rev').cad_view).toBe('MBD_A');
    add('one', [], { cad_view: 'MBD_A' });
    expect(cadViews.look).toHaveBeenLastCalledWith('MBD_A');
    // The view shows its own annotations by itself.
    expect(pmi.ask).not.toHaveBeenCalled();
    expect(answer('one').querySelector('span')).toHaveTextContent(/^Shown in the 3D view\.$/);
    add('two', [], { cad_view: 'MBD_A', pmi: { ids: ['place'] }, color_by: 'material' });
    expect(pmi.ask).toHaveBeenLastCalledWith(['place'], 'fit', 'MBD_A');
    expect(cadViews.look.mock.invocationCallOrder[1]).toBeLessThan(
      color.mock.invocationCallOrder[0]
    );
    add('three', [], { cad_view: 'Gone', pmi: { ids: ['place'] } });
    expect(answer('three')).toHaveTextContent('has no view “Gone”. Nothing was changed.');
    expect(pmi.ask).toHaveBeenCalledOnce();
  });

  it('says why dimensions and tolerances cannot be seen', () => {
    const state = { version: 1, selected: [], explosion: 0.5 };
    const exploded = { ...viewer, getViewState: () => state } as unknown as ModelryxViewer;
    show(<Model viewer={exploded} />);
    add('one', [], { pmi: { ids: [] } });
    expect(answer('one')).toHaveTextContent('are not drawn while the model is exploded.');
    pmi.ask.mockReturnValueOnce(false);
    add('two', [], { pmi: { ids: ['gone'] } });
    expect(answer('two')).toHaveTextContent('are not on this model. Nothing was changed.');
    add('three', [], { pmi: 'off' });
    expect(answer('three')).toHaveTextContent('No dimensions or tolerances are shown.');
  });

  it('says when there is no model to show it in', () => {
    show(<Model viewer={null} />);
    add('one', ['a']);
    act(() => steps.fail('rev', 'There is no 3D model to show it in.'));
    expect(answer('one')).toHaveTextContent('There is no 3D model to show it in.');
  });
});
