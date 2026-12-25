import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api } from '../api';
import { useResource } from '../components/ResourceState';
import type { ModelryxViewer, ModelViewState, ViewStateResult } from '../viewer';

export interface SavedView {
  id: string;
  revision_id: string;
  snapshot_id: string;
  version_number: number;
  name: string;
  description: string | null;
  /** REVIEW is the copy that an approval request keeps; nobody can change it. */
  scope: 'PERSONAL' | 'SHARED' | 'REVIEW';
  owner_name: string;
  can_edit: boolean;
  can_delete: boolean;
  same_preview: boolean;
  updated_at: string;
}
type SavedViewDetail = SavedView & { state: ModelViewState };
export interface ViewDetails {
  name: string;
  description: string;
  shared: boolean;
}
type OpenView = { view: SavedViewDetail; result: ViewStateResult; shown: ModelViewState };

const messageOf = (reason: unknown) =>
  reason instanceof Error ? reason.message : 'Something went wrong. Try again.';

/** The versions around the model: the one on the screen and the newest one of the revision. */
export interface PreviewVersions {
  shown: string;
  current: string;
}

/**
 * Saved views of the open revision. The open view is in the page address (`view`), together with
 * the version it is shown on, so that links, reloading and the back button work.
 */
export function useModelViews({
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
  /** There is little room, so the list closes when a view is opened. */
  compact?: boolean;
  /** The picture names a view of the CAD file that this version does not have. */
  missingCadView?: string;
  /** Brings the controls around the model in line with a view that was just shown. */
  adopt: (state: ModelViewState) => void;
}) {
  const [params, setParams] = useSearchParams();
  const [listOpen, setListOpen] = useState(false);
  const [open, setOpen] = useState<OpenView>();
  const [changed, setChanged] = useState(false);
  const [error, setError] = useState('');
  const viewId = versions ? params.get('view') : null;
  const listPath = `/revisions/${encodeURIComponent(revisionId)}/model-views`;
  const list = useResource<{ views: SavedView[]; can_share: boolean }>(
    versions && listOpen ? listPath : null
  );
  const latest = useRef({ adopt, viewer });
  latest.current = { adopt, viewer };
  const shownVersion = versions?.shown;

  const show = useCallback(
    (view: SavedViewDetail) => {
      const { viewer: target, adopt: follow } = latest.current;
      if (!target) return;
      const result = target.applyViewState(view.state, {
        // Points were picked on one exact surface.
        measurements: view.snapshot_id === shownVersion && view.same_preview,
      });
      follow(view.state);
      // Compare with what this model could show, not with what was saved.
      setOpen({ view, result, shown: target.getViewState() ?? view.state });
      setChanged(false);
    },
    [shownVersion]
  );

  useEffect(() => {
    setError('');
    if (!viewer || !viewId) {
      setOpen(undefined);
      return;
    }
    let active = true;
    api<SavedViewDetail>(`/model-views/${encodeURIComponent(viewId)}`)
      .then((view) => {
        if (!active) return;
        if (view.revision_id !== revisionId)
          throw new Error('This view belongs to another revision.');
        show(view);
      })
      .catch((reason) => {
        if (!active) return;
        setOpen(undefined);
        setError(`The view could not be opened. ${messageOf(reason)}`);
      });
    return () => {
      active = false;
    };
  }, [viewer, viewId, revisionId, show]);

  const shown = open?.shown;
  useEffect(() => {
    if (!viewer || !shown) return;
    return viewer.on('redrawn', () => setChanged(!viewer.isShowing(shown)));
  }, [viewer, shown]);

  const go = (version: string, view: string) => {
    if (compact) setListOpen(false);
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.set('section', 'preview');
      // Without a version the page shows the current one, and no banner about versions.
      if (version === versions?.current) next.delete('version');
      else next.set('version', version);
      next.set('view', view);
      // These also decide what the picture looks like.
      next.delete('note');
      next.delete('cadView');
      return next;
    });
  };

  const patch = async (view: SavedView, body: object): Promise<SavedViewDetail> => {
    const saved = await api<SavedViewDetail>(
      `/model-views/${encodeURIComponent(view.id)}`,
      'PATCH',
      body
    );
    setOpen((current) => (current?.view.id === saved.id ? { ...current, view: saved } : current));
    list.retry();
    return saved;
  };

  return {
    available: !!versions,
    versions,
    listOpen,
    setListOpen,
    list,
    canShare: !!list.data?.can_share,
    open,
    changed,
    missingCadView,
    error,
    dismissError: () => {
      setError('');
      close();
    },
    select: (view: SavedView) => {
      if (open?.view.id === view.id && view.snapshot_id === versions?.shown) show(open.view);
      else go(view.snapshot_id, view.id);
    },
    reset: () => open && show(open.view),
    showOn: (version: string) => open && go(version, open.view.id),
    close,
    save: async ({ name, description, shared }: ViewDetails) => {
      const state = viewer?.getViewState();
      if (!state || !versions) throw new Error('The model is not ready.');
      if (missingCadView !== undefined) delete state.cadView;
      const saved = await api<SavedViewDetail>(listPath, 'POST', {
        name,
        description: description.trim() || null,
        scope: shared ? 'SHARED' : 'PERSONAL',
        snapshot_id: versions.shown,
        state,
      });
      list.retry();
      go(saved.snapshot_id, saved.id);
    },
    /** Replaces the picture of the open view with what is on the screen. */
    update: async () => {
      const state = viewer?.getViewState();
      if (!open || !state) return;
      await patch(open.view, { state, snapshot_id: open.view.snapshot_id });
      setOpen((current) => current && { ...current, shown: state });
      setChanged(false);
    },
    edit: (view: SavedView, { name, description, shared }: ViewDetails) =>
      patch(view, {
        name,
        description: description.trim() || null,
        ...(shared !== (view.scope === 'SHARED') && { scope: shared ? 'SHARED' : 'PERSONAL' }),
      }),
    remove: async (view: SavedView) => {
      await api(`/model-views/${encodeURIComponent(view.id)}`, 'DELETE');
      list.retry();
      if (viewId === view.id) close();
    },
    linkTo: (view: SavedView) => {
      const url = new URL(window.location.href);
      url.hash = '';
      url.search = new URLSearchParams({
        section: 'preview',
        version: view.snapshot_id,
        view: view.id,
      }).toString();
      return url.toString();
    },
  };

  function close() {
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.delete('view');
      return next;
    });
  }
}
export type ModelViews = ReturnType<typeof useModelViews>;
