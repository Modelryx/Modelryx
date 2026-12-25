import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api';
import type { ModelryxViewer, ModelViewState } from '../viewer';
import { ModelNotesPanel, ModelPins } from './ModelNotes';
import { useModelNotes, type NoteDetail } from './useModelNotes';

vi.mock('../api', async (original) => ({
  ...(await original<typeof import('../api')>()),
  api: vi.fn(),
}));

const picture = (name: string) => ({ version: 1, name }) as unknown as ModelViewState;
const place = { position: [0.5, 0, 1], size: [0.08, 0.04, 0.01] } as NoteDetail['place'];
const note = (number: number, changes: Partial<NoteDetail> = {}): NoteDetail => ({
  id: `n${number}`,
  revision_id: 'rev',
  snapshot_id: 'v2',
  version_number: 2,
  number,
  body: `Text ${number}`,
  author_name: 'Rita',
  occurrence_id: `part/${number}`,
  part_name: `Part ${number}`,
  place,
  closed: null,
  reply_count: 0,
  same_preview: true,
  can_edit: false,
  can_delete: false,
  can_close: true,
  can_reopen: false,
  created_at: '2026-12-23T10:00:00Z',
  edited_at: null,
  state: picture(`note ${number}`),
  can_reply: true,
  replies: [],
  ...changes,
});

let stored: NoteDetail[];
let canWrite: boolean;
let shown: ModelViewState;
const listeners = new Map<string, (event: never) => void>();
const emit = (event: string, value: unknown) => act(() => listeners.get(event)?.(value as never));
const viewer = {
  getViewState: vi.fn(() => shown),
  applyViewState: vi.fn((state: ModelViewState) => {
    shown = state;
    return { missingParts: 0, measurementsLeftOut: 0 };
  }),
  isShowing: vi.fn((state: ModelViewState) => state === shown),
  setPins: vi.fn(),
  startPlacing: vi.fn(),
  stopPlacing: vi.fn(),
  hasPart: vi.fn((id: string) => id !== 'part/9'),
  comparePlace: vi.fn(() => 'same'),
  uncoverPlace: vi.fn(),
  on: (event: string, listener: (value: never) => void) => {
    listeners.set(event, listener);
    return () => listeners.delete(event);
  },
};
const adopt = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  viewer.comparePlace.mockReturnValue('same');
  canWrite = true;
  shown = picture('mine');
  stored = [
    note(1),
    note(2, {
      closed: { at: '2026-12-23T12:00:00Z', by_name: 'Dana', version_number: 2 },
      can_close: false,
      can_reopen: true,
    }),
    note(3, { snapshot_id: 'v1', version_number: 1, same_preview: false }),
  ];
  vi.mocked(api).mockImplementation(async (path, method = 'GET', body) => {
    if (path === '/revisions/rev/model-notes') {
      if (method === 'GET')
        return {
          notes: stored,
          can_write: canWrite,
          other_revisions: [{ revision_id: 'old', revision_code: 'A', open_count: 2 }],
        } as never;
      const created = note(4, { ...(body as object), state: picture('new') });
      stored = [...stored, created];
      return created as never;
    }
    const found = stored.find(({ id }) => path.startsWith(`/model-notes/${id}`));
    if (!found) throw new Error('Note not found');
    if (method === 'DELETE') {
      stored = stored.filter((entry) => entry !== found);
      return undefined as never;
    }
    const { body: text } = (body ?? {}) as { body: string };
    const changes: Partial<NoteDetail> = path.endsWith('/close')
      ? {
          closed: { at: '2026-12-23T13:00:00Z', by_name: 'Dana', version_number: 2 },
          can_close: false,
          can_reopen: true,
        }
      : path.endsWith('/replies')
        ? {
            replies: [
              {
                id: 'r1',
                body: text,
                author_name: 'Dana',
                can_edit: true,
                can_delete: true,
                created_at: '2026-12-23T13:00:00Z',
                edited_at: null,
              },
            ],
            reply_count: 1,
          }
        : method === 'PATCH'
          ? { body: text, edited_at: '2026-12-23T13:00:00Z' }
          : {};
    const changed = { ...found, ...changes };
    stored = stored.map((entry) => (entry === found ? changed : entry));
    return changed as never;
  });
});

function Harness({
  version,
  compact,
  missingCadView,
}: {
  version: string;
  compact: boolean;
  missingCadView?: string;
}) {
  const { search } = useLocation();
  const notes = useModelNotes({
    viewer: viewer as unknown as ModelryxViewer,
    revisionId: 'rev',
    versions: { shown: version, current: 'v2' },
    compact,
    missingCadView,
    adopt,
  });
  return (
    <>
      <button onClick={() => notes.setListOpen(!notes.listOpen)}>Notes {notes.openCount}</button>
      <button
        onClick={() =>
          notes.startWritingAt({ occurrenceId: 'part/7', name: 'Bracket', place }, 'They overlap.')
        }
      >
        Note here
      </button>
      <output data-testid="address">{search}</output>
      <ModelPins notes={notes} />
      <ModelNotesPanel notes={notes} revisionPath="/items/i/revisions/rev" />
    </>
  );
}
const start = (
  address = '/',
  { version = 'v2', compact = false, ...more }: Partial<Parameters<typeof Harness>[0]> = {}
) => {
  render(
    <MemoryRouter initialEntries={[address]}>
      <Harness version={version} compact={compact} {...more} />
    </MemoryRouter>
  );
  return userEvent.setup();
};
const address = () =>
  Object.fromEntries(new URLSearchParams(screen.getByTestId('address').textContent!));
const panel = (name: string) => screen.findByRole('region', { name });
const pinned = () => viewer.setPins.mock.lastCall![0].map(({ id }: { id: string }) => id);
const sent = (method: string) =>
  vi
    .mocked(api)
    .mock.calls.filter((call) => call[1] === method)
    .map(([path, , body]) => [path, body]);
const openList = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(await screen.findByRole('button', { name: 'Notes 2' }));
  return panel('Notes');
};

describe('notes on the model', () => {
  it('lists open notes and shows their pins only while it is open', async () => {
    const user = start();
    await screen.findByRole('button', { name: 'Notes 2' });
    expect(pinned()).toEqual([]);
    const list = await openList(user);
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    expect(pinned()).toEqual(['n1', 'n3']);
    await user.click(within(list).getByRole('checkbox', { name: 'Show closed notes (1)' }));
    expect(within(list).getByText(/Part 2 · Rita · closed/)).toBeInTheDocument();
    expect(pinned()).toEqual(['n1', 'n2', 'n3']);
    expect(within(list).getByRole('link', { name: 'revision A' })).toHaveAttribute(
      'href',
      '/items/i/revisions/old?section=preview'
    );
    await user.click(within(list).getByRole('button', { name: 'Close notes' }));
    expect(pinned()).toEqual([]);
  });

  it('moves the pins to where the viewer says', async () => {
    const user = start();
    await openList(user);
    const pin = screen.getByRole('button', { name: 'Note 1 on Part 1' });
    emit('pinsMoved', [{ id: 'n1', x: 12, y: 34.56, state: 'covered' }]);
    expect(pin).toHaveStyle({ transform: 'translate(12.0px, 34.6px)' });
    expect(pin.dataset.state).toBe('covered');
  });

  it('writes a note on the place that was clicked', async () => {
    const user = start();
    const list = await openList(user);
    await user.click(within(list).getByRole('button', { name: 'Add note' }));
    expect(viewer.startPlacing).toHaveBeenCalledOnce();
    const card = await panel('New note');
    expect(card).toHaveTextContent('Click the place on the model');
    emit('placePicked', {});
    expect(card).toHaveTextContent('There is no part at that place');
    emit('placePicked', { target: { occurrenceId: 'part/7', name: 'Bracket', place } });
    expect(card).toHaveTextContent('Bracket');
    expect(pinned()).toEqual(['n1', 'n3', 'draft']);
    expect(within(card).getByRole('button', { name: 'Save note' })).toBeDisabled();
    // The picture is the one at the moment of saving.
    shown = picture('turned');
    await user.type(within(card).getByRole('textbox'), ' Too thin {Control>}{Enter}{/Control}');
    await panel('Notes');
    expect(sent('POST')).toEqual([
      [
        '/revisions/rev/model-notes',
        {
          body: 'Too thin',
          snapshot_id: 'v2',
          occurrence_id: 'part/7',
          part_name: 'Bracket',
          place,
          state: picture('turned'),
        },
      ],
    ]);
    await waitFor(() => expect(pinned()).toEqual(['n1', 'n3', 'n4']));
  });

  it('starts at a known place with a text, and shows the list when it is saved', async () => {
    const user = start();
    await screen.findByRole('button', { name: 'Notes 2' });
    await user.click(screen.getByRole('button', { name: 'Note here' }));
    const card = await panel('New note');
    expect(viewer.startPlacing).not.toHaveBeenCalled();
    expect(pinned()).toContain('draft');
    const text = within(card).getByRole('textbox');
    expect(text).toHaveValue('They overlap.');
    expect(text).toHaveFocus();
    expect((text as HTMLTextAreaElement).selectionStart).toBe('They overlap.'.length);
    await user.type(text, ' Shorten the bolt.');
    await user.click(within(card).getByRole('button', { name: 'Save note' }));
    expect(await panel('Notes')).toHaveTextContent('They overlap. Shorten the bolt.');
    expect(sent('POST')[0][1]).toMatchObject({ occurrence_id: 'part/7', place });
  });

  it('keeps the text when saving fails, and can be cancelled', async () => {
    const user = start();
    await user.click(within(await openList(user)).getByRole('button', { name: 'Add note' }));
    emit('placePicked', { target: { occurrenceId: 'part/7', name: 'Bracket', place } });
    const card = await panel('New note');
    await user.type(within(card).getByRole('textbox'), 'Too thin');
    vi.mocked(api).mockRejectedValueOnce(new Error('No connection'));
    await user.click(within(card).getByRole('button', { name: 'Save note' }));
    expect(await within(card).findByRole('alert')).toHaveTextContent('No connection');
    expect(within(card).getByRole('textbox')).toHaveValue('Too thin');
    await user.click(within(card).getByRole('button', { name: 'Cancel' }));
    expect(viewer.stopPlacing).toHaveBeenCalled();
    expect(await panel('Notes')).toBeInTheDocument();
  });

  it('opens notes with their pictures and returns to the one before', async () => {
    const user = start();
    await user.click(within(await openList(user)).getByRole('button', { name: /Text 1/ }));
    const first = await panel('Note 1');
    expect(address()).toEqual({ section: 'preview', note: 'n1' });
    expect(viewer.applyViewState).toHaveBeenLastCalledWith(picture('note 1'), {
      measurements: true,
    });
    expect(adopt).toHaveBeenLastCalledWith(picture('note 1'));
    expect(viewer.uncoverPlace).not.toHaveBeenCalled(); // there is no 3D view around it here
    await user.click(screen.getByRole('button', { name: 'Note 3 on Part 3' }));
    const second = await panel('Note 3');
    expect(first).not.toBeInTheDocument();
    // The picture of another version has measurements that do not fit.
    expect(viewer.applyViewState).toHaveBeenLastCalledWith(picture('note 3'), {
      measurements: false,
    });
    expect(second).toHaveTextContent('Written on version 1.');
    await user.click(within(second).getByRole('button', { name: 'Back to my view' }));
    expect(shown).toEqual(picture('mine'));
    expect(address()).toEqual({ section: 'preview' });
    expect(await panel('Notes')).toBeInTheDocument();
  });

  it('says when its view of the CAD file is not in this version, and does not pass it on', async () => {
    const user = start('/?section=preview&note=n3', { missingCadView: 'MBD_B' });
    expect(await panel('Note 3')).toHaveTextContent('has no view “MBD_B”');
    shown = { ...picture('mine'), pmi: 'shown', cadView: 'MBD_B' };
    await user.click(screen.getByRole('button', { name: 'Note here' }));
    await user.click(within(await panel('New note')).getByRole('button', { name: 'Save note' }));
    await waitFor(() => expect(sent('POST')).toHaveLength(1));
    expect(sent('POST')[0][1]).toMatchObject({ state: { ...picture('mine'), pmi: 'shown' } });
    expect((sent('POST')[0][1] as { state: object }).state).not.toHaveProperty('cadView');
  });

  it('opens a link and offers the version of the note', async () => {
    const user = start('/?section=preview&note=n3&view=old');
    const card = await panel('Note 3');
    await user.click(within(card).getByRole('button', { name: 'Show on version 1' }));
    expect(address()).toEqual({ section: 'preview', note: 'n3', version: 'v1' });
  });

  it.each([
    ['missing', 'This part is not in this version'],
    ['resized', 'has another size in this version'],
  ])('says when the part is not as it was (%s)', async (part, message) => {
    viewer.comparePlace.mockReturnValue(part);
    start('/?note=n3');
    expect(await panel('Note 3')).toHaveTextContent(message);
  });

  it('answers and closes a note', async () => {
    const user = start('/?note=n1');
    const card = await panel('Note 1');
    await user.type(within(card).getByRole('textbox', { name: 'Reply' }), 'Fixed');
    await user.click(within(card).getByRole('button', { name: 'Reply' }));
    expect(await within(card).findByRole('list', { name: 'Replies' })).toHaveTextContent('Fixed');
    expect(within(card).getByRole('textbox', { name: 'Reply' })).toHaveValue('');
    await user.click(within(card).getByRole('button', { name: 'Close note' }));
    expect(await within(card).findByText(/Closed by Dana/)).toHaveTextContent('version 2');
    expect(within(card).getByRole('button', { name: 'Reopen note' })).toBeInTheDocument();
    // The picture stays as the user has turned it.
    expect(viewer.applyViewState).toHaveBeenCalledOnce();
  });

  it('lets the writer change and delete a note', async () => {
    stored[0] = note(1, { can_edit: true, can_delete: true });
    const user = start('/?note=n1');
    const card = await panel('Note 1');
    await user.click(within(card).getByRole('button', { name: 'Edit note' }));
    const text = within(card).getByRole('textbox', { name: 'Note' });
    await user.clear(text);
    await user.type(text, 'Wall is 1 mm');
    await user.click(within(card).getByRole('button', { name: 'Save' }));
    expect(await within(card).findByText('Wall is 1 mm')).toBeInTheDocument();
    expect(card).toHaveTextContent('edited');
    await user.click(within(card).getByRole('button', { name: 'Delete note' }));
    const dialog = await screen.findByRole('dialog', { name: 'Delete note' });
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(address()).toEqual({}));
    expect(sent('DELETE')).toEqual([['/model-notes/n1', undefined]]);
  });

  it('is read-only for readers', async () => {
    canWrite = false;
    stored = [note(1, { can_close: false, can_reply: false })];
    const user = start();
    await user.click(await screen.findByRole('button', { name: 'Notes 1' }));
    const list = await panel('Notes');
    expect(within(list).queryByRole('button', { name: 'Add note' })).toBeNull();
    await user.click(within(list).getByRole('button', { name: /Text 1/ }));
    const card = await panel('Note 1');
    expect(within(card).queryByRole('textbox')).toBeNull();
    expect(within(card).queryByRole('button', { name: 'Close note' })).toBeNull();
  });

  it('explains a link that cannot be opened', async () => {
    const user = start('/?section=preview&note=gone');
    expect(await screen.findByRole('alert')).toHaveTextContent('Note not found');
    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(address()).toEqual({ section: 'preview' });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('gives the list away when a note is opened with little room', async () => {
    const user = start('/', { compact: true });
    await user.click(within(await openList(user)).getByRole('button', { name: /Text 1/ }));
    const card = await panel('Note 1');
    await user.click(within(card).getByRole('button', { name: 'Close notes' }));
    await waitFor(() => expect(screen.queryByRole('region')).toBeNull());
  });
});
