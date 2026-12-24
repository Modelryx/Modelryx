import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ClashMessage } from '../clash/clash.worker';
import type { ClashPlace } from '../clash/clashFinder';
import { clashComponents, clashRows, kindOfName, millimeters } from '../clash/clashParts';
import type { ModelryxBomItem, ModelryxViewer, ModelViewState } from '../viewer';
import { ClashPanel } from './ClashPanel';
import { useClashes } from './useClashes';
import type { NoteTarget } from './useModelNotes';

type FakeWorker = {
  sent?: unknown;
  stopped: boolean;
  onmessage?: (event: { data: ClashMessage }) => void;
  onerror?: () => void;
};
const { workers } = vi.hoisted(() => ({ workers: [] as FakeWorker[] }));
vi.mock('../clash/clash.worker?worker', () => ({
  default: class {
    stopped = false;
    sent: unknown;
    constructor() {
      workers.push(this);
    }
    postMessage(data: unknown) {
      this.sent = data;
    }
    terminate() {
      this.stopped = true;
    }
  },
}));

const place = (a: string, b: string, thickness: number): ClashPlace => ({
  components: [a, b],
  thickness,
  volume: 1,
  overlap: { positions: new Float32Array(9), indices: new Uint32Array([0, 1, 2]) },
});
const nameOf = (component: string) => {
  const kind = kindOfName(component);
  return { kind, kindName: kind, name: component };
};

describe('rows of overlaps', () => {
  it('puts equal pairs of parts into one row, the thickest first', () => {
    const rows = clashRows(
      [
        place('Bolt-1', 'Base', 0.2),
        place('Base', 'Bolt-2', 0.7),
        place('Lever', 'Pin', 0.3),
        place('Bolt-3', 'Base', 0.06),
      ],
      nameOf,
      0.1
    );
    expect(rows.map(({ names, places }) => [...names, places.length])).toEqual([
      // One base, but several bolts.
      ['Base', 'Bolt', 2],
      ['Lever', 'Pin', 1],
    ]);
    expect(rows[0].places.map(({ thickness }) => thickness)).toEqual([0.7, 0.2]);
    const [row] = clashRows([place('Bolt-2', 'Bolt-1', 1)], nameOf, 0);
    expect(row.names).toEqual(['Bolt-1', 'Bolt-2']);
  });

  it('names kinds and sizes', () => {
    expect(['Bolt-12', 'Pin003', 'M8', '12', 'Base'].map(kindOfName)).toEqual([
      'Bolt',
      'Pin',
      'M',
      '12',
      'Base',
    ]);
    expect([0.0949, 0.5, 3.94, 12.4].map(millimeters)).toEqual([
      '0.09 mm',
      '0.50 mm',
      '3.9 mm',
      '12 mm',
    ]);
  });

  it('knows which part a shape belongs to', () => {
    const item = (
      occurrenceId: string,
      nodeType?: ModelryxBomItem['nodeType'],
      parentOccurrenceId?: string
    ) => ({ occurrenceId, nodeType, parentOccurrenceId, partId: occurrenceId, name: occurrenceId });
    const componentOf = clashComponents([
      item('root', 'assembly'),
      item('part', 'part', 'root'),
      item('body', 'body', 'part'),
      item('hole', 'feature', 'body'),
      item('loose body', 'body', 'root'),
      item('joints', 'joint', 'root'),
      item('repeated', 'part', 'joints'),
    ]);
    expect(
      ['part', 'body', 'hole', 'part/solid', 'loose body', 'repeated', 'unknown'].map(componentOf)
    ).toEqual(['part', 'part', 'part', 'part', 'loose body', undefined, 'unknown']);
  });
});

describe('clash panel', () => {
  let picture: string;
  const adopt = vi.fn();
  const target = { occurrenceId: 'Bolt-1', name: 'Bolt-1', place: {} } as NoteTarget;
  const startWritingAt = vi.fn();
  const viewer = {
    canClash: () => true,
    getClashInput: vi.fn((selected?: string[]) => ({
      input: 'the shapes',
      parts: 26,
      hidden: 2,
      chosen: selected?.length ?? 0,
    })),
    getClashPlace: vi.fn(() => target),
    isOccurrenceVisible: (id: string) => (id === 'no shape' ? undefined : id !== 'hidden'),
    getViewState: () => ({ picture }) as unknown as ModelViewState,
    applyViewState: vi.fn((state: unknown) => {
      picture = (state as { picture: string }).picture;
    }),
    showClash: vi.fn((parts: string[]) => {
      picture = parts.join('+');
    }),
  };
  type Props = { model?: unknown; selected?: string[]; writing?: boolean; canWrite?: boolean };
  function Page({ model = viewer, selected = [], writing, canWrite = true }: Props) {
    const clashes = useClashes({ viewer: model as ModelryxViewer, adopt });
    return (
      <>
        <button onClick={clashes.toggle}>Clashes</button>
        <ClashPanel
          clashes={clashes}
          nameOf={nameOf}
          selected={selected}
          notes={{ canWrite, startWritingAt, draft: writing ? { target } : undefined }}
        />
      </>
    );
  }
  const worker = () => workers[workers.length - 1];
  const say = (data: ClashMessage) => act(() => worker().onmessage?.({ data }));
  const report = (places: ClashPlace[], open: string[] = [], failed = 0) =>
    say({ type: 'done', report: { places, open, failed } });
  const click = (name: string | RegExp) => userEvent.click(screen.getByRole('button', { name }));

  beforeEach(() => {
    vi.clearAllMocks();
    workers.length = 0;
    picture = 'start';
  });

  it('starts at once, shows how far it is and can be stopped', async () => {
    render(<Page />);
    expect(screen.queryByRole('region', { name: 'Clashes' })).not.toBeInTheDocument();
    await click('Clashes');
    expect(worker().sent).toBe('the shapes');
    expect(screen.getByRole('status')).toHaveTextContent('Preparing the check…');
    say({ type: 'progress', done: 700, total: 2800 });
    expect(screen.getByRole('status')).toHaveTextContent('Checking 2,800 pairs of parts…');
    expect(screen.getByRole('progressbar')).toHaveValue(700);
    const first = worker();
    await click('Stop');
    expect(first.stopped).toBe(true);
    expect(screen.getByRole('status')).toHaveTextContent('The check was stopped.');
    await click('Check again');
    // What the stopped one still says does not count.
    act(() => first.onmessage?.({ data: { type: 'failed', message: '' } }));
    report([]);
    expect(screen.getByRole('status')).toHaveTextContent(
      'No overlaps thicker than 0.05 mm found, 26 parts checked.'
    );
    expect(worker().stopped).toBe(true);
  });

  it('lists overlaps, and leaves out thin ones on request', async () => {
    render(<Page />);
    await click('Clashes');
    report([place('Bolt-1', 'Base', 0.7), place('Bolt-2', 'Base', 0.3), place('Pin', 'Arm', 0.1)]);
    expect(screen.getByText('3 overlaps found, 26 parts checked.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Base and Bolt/ })).toHaveTextContent(
      'Base and Bolt2 places, up to0.70 mm'
    );
    await click('List places of Base and Bolt');
    expect(screen.getByRole('button', { name: /Base and Bolt-2/ })).toHaveTextContent('0.30 mm');
    await userEvent.selectOptions(screen.getByLabelText('Smallest overlap to list'), '0.5');
    expect(screen.queryByRole('button', { name: /Arm/ })).not.toBeInTheDocument();
    expect(screen.getByText('1 overlap found, 26 parts checked.')).toBeInTheDocument();
  });

  it('shows a place, and goes back to the picture before the first one', async () => {
    render(<Page />);
    await click('Clashes');
    const [first, second] = [place('Bolt-1', 'Base', 0.7), place('Pin', 'Arm', 0.3)];
    report([first, second]);
    await click(/^Base and Bolt/);
    expect(viewer.showClash).toHaveBeenLastCalledWith(['Bolt-1', 'Base'], first.overlap);
    expect(adopt).toHaveBeenLastCalledWith({ picture: 'Bolt-1+Base' });
    await click(/Arm and Pin/);
    expect(screen.getByRole('button', { name: /Arm and Pin/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    await click('Back to the picture before');
    expect(picture).toBe('start');
    expect(adopt).toHaveBeenLastCalledWith({ picture: 'start' });
    // Closing returns to it as well.
    await click(/^Base and Bolt/);
    await click('Close clashes');
    expect(picture).toBe('start');
    expect(screen.queryByRole('region', { name: 'Clashes' })).not.toBeInTheDocument();
  });

  it('checks the whole picture again, not only the two parts on the screen', async () => {
    render(<Page />);
    await click('Clashes');
    report([place('Bolt-1', 'Base', 0.7)]);
    await click(/^Base and Bolt/);
    viewer.getClashInput.mockImplementationOnce(() => {
      expect(picture).toBe('start');
      return { input: 'again', parts: 26, hidden: 0, chosen: 0 };
    });
    await click('Check again');
    expect(worker().sent).toBe('again');
  });

  it('compares only the selected parts with the others', async () => {
    const { rerender } = render(<Page />);
    await click('Clashes');
    report([]);
    expect(viewer.getClashInput).toHaveBeenLastCalledWith(undefined);
    expect(screen.queryByRole('button', { name: /Check only/ })).not.toBeInTheDocument();
    rerender(<Page selected={['hidden', 'no shape']} />);
    expect(screen.queryByRole('button', { name: /Check only/ })).not.toBeInTheDocument();
    rerender(<Page selected={['Pin', 'hidden', 'Arm']} />);
    await click('Check only the selected parts');
    expect(viewer.getClashInput).toHaveBeenLastCalledWith(['Pin', 'Arm']);
    report([place('Pin', 'Base', 0.2)]);
    expect(screen.getByText('1 overlap found, only for 2 selected parts.')).toBeInTheDocument();
    // It must be clear how to get back to all of them.
    await click('Check all parts');
    expect(viewer.getClashInput).toHaveBeenLastCalledWith(undefined);
  });

  it('starts a note at the overlap, and keeps the picture while it is written', async () => {
    const { rerender } = render(<Page />);
    await click('Clashes');
    const clash = place('Bolt-1', 'Base', 0.7);
    report([clash, place('Pin', 'Arm', 0.3)]);
    await click(/^Base and Bolt/);
    await click('Write a note');
    expect(viewer.getClashPlace).toHaveBeenCalledWith(['Bolt-1', 'Base'], clash.overlap);
    expect(startWritingAt).toHaveBeenCalledWith(target, 'Base and Bolt-1 overlap by 0.70 mm.');
    rerender(<Page writing />);
    for (const name of [/^Base and Bolt/, /^Arm and Pin/, 'Close clashes'])
      expect(screen.getByRole('button', { name })).toBeDisabled();
    for (const name of ['Write a note', 'Back to the picture before', 'Check again'])
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument();
    rerender(<Page canWrite={false} />);
    expect(screen.queryByRole('button', { name: 'Write a note' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Back to the picture before' })).toBeEnabled();
  });

  it('says what was not checked', async () => {
    render(<Page />);
    await click('Clashes');
    report([], ['Hose', 'Hose', 'Cover', 'A', 'B', 'C', 'D', 'E'], 1);
    const panel = within(screen.getByRole('region', { name: 'Clashes' }));
    expect(panel.getByText(/Not checked, because they are not closed/)).toHaveTextContent(
      'in the 3D file: Hose, Cover, A, B, C and 2 more'
    );
    expect(panel.getByText('1 pair of parts could not be calculated.')).toBeInTheDocument();
    expect(panel.getByText('2 hidden parts left out.')).toBeInTheDocument();
    await click('Check again');
    act(() => worker().onerror?.());
    expect(panel.getByRole('alert')).toHaveTextContent('may be too large for this browser');
  });

  it('forgets everything when another model is opened', async () => {
    const { rerender } = render(<Page />);
    await click('Clashes');
    const first = worker();
    rerender(<Page model={{ ...viewer }} />);
    expect(first.stopped).toBe(true);
    expect(screen.queryByRole('region', { name: 'Clashes' })).not.toBeInTheDocument();
  });
});
