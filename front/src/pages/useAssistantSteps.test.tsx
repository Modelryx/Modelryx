import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssistantViewerCommand } from '../api';
import { ViewerSteps, ViewerStepsContext } from '../assistant/viewerSteps';
import { ViewerStepStatus } from '../assistant/ViewerStepStatus';
import type { ModelryxViewer, ModelViewState } from '../viewer';
import { useAssistantSteps } from './useAssistantSteps';

/** A viewer whose picture is only a list of what was done to it. */
let picture: string[];
const done = (what: string) => (ids?: string[]) => {
  picture = [...picture, ids ? `${what} ${ids.join('+')}` : what];
};
const viewer = {
  getViewState: () => ({ version: 1, selected: picture }) as unknown as ModelViewState,
  applyViewState: vi.fn((state: ModelViewState) => {
    picture = state.selected;
  }),
  occurrencesWithShape: () => new Set(['a', 'b', 'c']),
  selectOccurrences: done('select'),
  isolateOccurrences: done('isolate'),
  showOccurrences: done('show'),
  fitVisible: done('fit visible'),
  fitSelection: done('fit selection'),
} as unknown as ModelryxViewer;
const adopt = vi.fn();
const refresh = vi.fn();

const command = (
  id: string,
  ids: string[],
  change: Partial<AssistantViewerCommand> & { do?: 'select' | 'isolate' } = {}
): AssistantViewerCommand => ({
  id,
  type: 'SET_VIEW',
  snapshot_id: change.snapshot_id ?? 'v2',
  parts: { ids, do: change.do ?? 'select' },
});

function Model(props: Partial<Parameters<typeof useAssistantSteps>[0]>) {
  useAssistantSteps({
    viewer,
    revisionId: 'rev',
    shownVersion: 'v2',
    busy: false,
    adopt,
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

  it('says when there is no model to show it in', () => {
    show(<Model viewer={null} />);
    add('one', ['a']);
    act(() => steps.fail('rev', 'There is no 3D model to show it in.'));
    expect(answer('one')).toHaveTextContent('There is no 3D model to show it in.');
  });
});
