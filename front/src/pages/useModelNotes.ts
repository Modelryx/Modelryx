import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../api';
import { useResource } from '../components/ResourceState';
import type {
  ModelPin,
  ModelryxViewer,
  ModelViewState,
  PartPlace,
  PlacePickedEvent,
  ViewStateResult,
} from '../viewer';
import type { PreviewVersions } from './useModelViews';

export interface Note {
  id: string;
  revision_id: string;
  snapshot_id: string;
  version_number: number;
  number: number;
  body: string;
  author_name: string;
  occurrence_id: string;
  part_name: string;
  place: PartPlace;
  closed: { at: string; by_name: string; version_number: number | null } | null;
  reply_count: number;
  same_preview: boolean;
  can_edit: boolean;
  can_delete: boolean;
  can_close: boolean;
  can_reopen: boolean;
  created_at: string;
  edited_at: string | null;
}
export interface NoteReply {
  id: string;
  body: string;
  author_name: string;
  can_edit: boolean;
  can_delete: boolean;
  created_at: string;
  edited_at: string | null;
}
export type NoteDetail = Note & {
  state: ModelViewState;
  can_reply: boolean;
  replies: NoteReply[];
};
type NoteList = {
  notes: Note[];
  can_write: boolean;
  other_revisions: { revision_id: string; revision_code: string; open_count: number }[];
};
export type NoteTarget = NonNullable<PlacePickedEvent['target']>;
/**
 * A note that is being written: first a place is chosen, then the text. It can start with a place
 * and a text, for example from an overlap.
 */
type Draft = { target?: NoteTarget; missed?: boolean; text?: string };
type OpenNote = {
  note: NoteDetail;
  result: ViewStateResult;
  /** Another number each time the picture of the note is shown. */
  shown: number;
};

export const DRAFT_PIN = 'draft';
const messageOf = (reason: unknown) =>
  reason instanceof Error ? reason.message : 'Something went wrong. Try again.';

/**
 * Notes on the open revision. The open note is in the page address (`note`), so that links,
 * reloading and the back button work.
 */
export function useModelNotes({
  viewer,
  revisionId,
  versions,
  compact,
  missingCadView,
  adopt,
}: {
  /** The viewer once its model is ready. */
  viewer: ModelryxViewer | null;
  revisionId: string;
  versions?: PreviewVersions;
  /** There is little room, so the list closes when a note is opened. */
  compact?: boolean;
  /** The picture names a view of the CAD file that this version does not have. */
  missingCadView?: string;
  /** Brings the controls around the model in line with a picture that was just shown. */
  adopt: (state: ModelViewState) => void;
}) {
  const [params, setParams] = useSearchParams();
  const [listOpen, setListOpen] = useState(false);
  const [showClosed, setShowClosed] = useState(false);
  const [open, setOpen] = useState<OpenNote>();
  const [draft, setDraft] = useState<Draft>();
  const [error, setError] = useState('');
  /** The picture before the first note was opened. */
  const [before, setBefore] = useState<ModelViewState>();
  const noteId = versions ? params.get('note') : null;
  const listPath = `/revisions/${encodeURIComponent(revisionId)}/model-notes`;
  const list = useResource<NoteList>(versions && viewer ? listPath : null);
  const latest = useRef({ adopt, viewer, open });
  latest.current = { adopt, viewer, open };
  /** What the last note looked like here, to notice that the user has moved on since. */
  const lastShown = useRef<ModelViewState>(undefined);
  const shownVersion = versions?.shown;
  const all = useMemo(() => list.data?.notes ?? [], [list.data]);

  const show = useCallback(
    (note: NoteDetail) => {
      const { viewer: target, adopt: follow, open: previous } = latest.current;
      if (!target) return;
      const now = target.getViewState();
      // Going from note to note keeps the picture from before the first one.
      const following = !!previous || (!!lastShown.current && target.isShowing(lastShown.current));
      setBefore((earlier) => (following && earlier ? earlier : now));
      const result = target.applyViewState(note.state, {
        // Points were picked on one exact surface.
        measurements: note.snapshot_id === shownVersion && note.same_preview,
      });
      follow(note.state);
      setOpen((current) => ({ note, result, shown: (current?.shown ?? 0) + 1 }));
    },
    [shownVersion]
  );

  // Another model has its own pictures.
  useEffect(() => {
    setBefore(undefined);
    setDraft(undefined);
  }, [viewer]);

  useEffect(() => {
    setError('');
    if (!viewer || !noteId) {
      setOpen(undefined);
      return;
    }
    let active = true;
    api<NoteDetail>(`/model-notes/${encodeURIComponent(noteId)}`)
      .then((note) => {
        if (!active) return;
        if (note.revision_id !== revisionId)
          throw new Error('This note belongs to another revision.');
        show(note);
      })
      .catch((reason) => {
        if (!active) return;
        setOpen(undefined);
        setError(`The note could not be opened. ${messageOf(reason)}`);
      });
    return () => {
      active = false;
    };
  }, [viewer, noteId, revisionId, show]);

  useEffect(() => {
    if (!viewer) return;
    return viewer.on('placePicked', ({ target }) => {
      if (target) setListOpen(true);
      setDraft((current) => current && { target: target ?? current.target, missed: !target });
    });
  }, [viewer]);

  const openNote = open?.note;
  const pins = useMemo<ModelPin[]>(() => {
    if (!listOpen && !openNote && !draft) return [];
    const shown = all.filter((note) => !note.closed || showClosed || note.id === openNote?.id);
    return [
      ...shown.map(({ id, occurrence_id, place }) => ({ id, occurrenceId: occurrence_id, place })),
      ...(draft?.target
        ? [{ id: DRAFT_PIN, occurrenceId: draft.target.occurrenceId, place: draft.target.place }]
        : []),
    ];
  }, [all, draft, listOpen, openNote, showClosed]);
  useEffect(() => viewer?.setPins(pins), [viewer, pins]);

  /** Moves the open note's place out from under its panel. */
  const uncover = useCallback((panel: DOMRect, picture: DOMRect) => {
    const { viewer: target, open: current } = latest.current;
    if (!target || !current) return;
    const { occurrence_id: occurrenceId, place } = current.note;
    target.uncoverPlace(
      { occurrenceId, place },
      { right: panel.right - picture.left, bottom: panel.bottom - picture.top }
    );
    lastShown.current = target.getViewState();
  }, []);

  const setAddress = (change: (next: URLSearchParams) => void) =>
    setParams((current) => {
      const next = new URLSearchParams(current);
      change(next);
      return next;
    });
  const close = () => setAddress((next) => next.delete('note'));
  const go = (id: string, version?: string) => {
    if (compact) setListOpen(false);
    stopWriting();
    setAddress((next) => {
      next.set('section', 'preview');
      // A saved view and a note both decide what the picture looks like.
      next.delete('view');
      next.delete('cadView');
      next.set('note', id);
      // Without a version the page shows the current one, and no banner about versions.
      if (version === versions?.current) next.delete('version');
      else if (version) next.set('version', version);
    });
  };
  function stopWriting() {
    viewer?.stopPlacing();
    setDraft(undefined);
  }
  /** Every change answers with the whole note. */
  const change = async (path: string, method: string, body?: object) => {
    const note = await api<NoteDetail>(path, method, body);
    setOpen((current) => (current?.note.id === note.id ? { ...current, note } : current));
    list.retry();
  };
  const pathOf = (note: Note, action = '') =>
    `/model-notes/${encodeURIComponent(note.id)}${action}`;

  return {
    available: !!versions,
    viewer,
    versions,
    list,
    all,
    pins,
    openCount: all.filter((note) => !note.closed).length,
    canWrite: !!list.data?.can_write,
    otherRevisions: list.data?.other_revisions ?? [],
    listOpen,
    setListOpen: (value: boolean) => {
      setListOpen(value);
      // Someone else may have written in the meantime.
      if (value) list.retry();
      else stopWriting();
    },
    showClosed,
    setShowClosed,
    open,
    missingCadView,
    error,
    uncover,
    dismissError: () => {
      setError('');
      close();
    },
    select: (note: Note) => {
      if (open?.note.id === note.id) show(open.note);
      else go(note.id);
    },
    showOn: (version: string) => open && go(open.note.id, version),
    close,
    canGoBack: !!before,
    /** Returns to the picture from before the notes, and closes the open one. */
    goBack: () => {
      if (!before || !viewer) return;
      viewer.applyViewState(before);
      adopt(before);
      setBefore(undefined);
      close();
    },
    draft,
    startWriting: () => {
      setDraft({});
      viewer?.startPlacing();
    },
    /** Starts a note at a place that is known already. */
    startWritingAt: (target: NoteTarget, text: string) => {
      viewer?.stopPlacing();
      setDraft({ target, text });
    },
    stopWriting,
    write: async (body: string) => {
      const state = viewer?.getViewState();
      if (!state || !versions || !draft?.target) throw new Error('The model is not ready.');
      if (missingCadView !== undefined) delete state.cadView;
      const { occurrenceId, name, place } = draft.target;
      await api<NoteDetail>(listPath, 'POST', {
        body,
        snapshot_id: versions.shown,
        occurrence_id: occurrenceId,
        part_name: name.slice(0, 500),
        place,
        state,
      });
      setDraft(undefined);
      // The list shows that it was saved, also when the note did not start there.
      setListOpen(true);
      list.retry();
    },
    edit: (note: Note, body: string) => change(pathOf(note), 'PATCH', { body }),
    setClosed: (note: Note, closed: boolean) =>
      change(pathOf(note, closed ? '/close' : '/reopen'), 'POST'),
    reply: (note: Note, body: string) => change(pathOf(note, '/replies'), 'POST', { body }),
    editReply: (reply: NoteReply, body: string) =>
      change(`/model-note-replies/${encodeURIComponent(reply.id)}`, 'PATCH', { body }),
    removeReply: (reply: NoteReply) =>
      change(`/model-note-replies/${encodeURIComponent(reply.id)}`, 'DELETE'),
    remove: async (note: Note) => {
      await api(pathOf(note), 'DELETE');
      list.retry();
      close();
    },
    linkTo: (note: Note) => {
      const url = new URL(window.location.href);
      url.hash = '';
      url.search = new URLSearchParams({ section: 'preview', note: note.id }).toString();
      return url.toString();
    },
  };
}
export type ModelNotes = ReturnType<typeof useModelNotes>;
