import { useCallback, useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { ModelryxViewer, ModelViewState } from '../viewer';
import type { ModelPmi } from './ModelPmi';
import type { PmiView } from './pmiText';
import type { PreviewVersions } from './useModelViews';

/**
 * The views that the CAD system saved with its dimensions and tolerances. They come with the
 * version of the file, and cannot be changed here. The open one is in the page address (`cadView`),
 * by its name, which other versions can have too. See docs/architecture/model-cad-views.md.
 */
export function useCadViews({
  viewer,
  versions,
  pmi,
  compact,
  adopt,
}: {
  /** The viewer once its model is ready. */
  viewer: ModelryxViewer | null;
  /** Missing where a view cannot be linked to. */
  versions?: PreviewVersions;
  pmi: Pick<ModelPmi, 'views' | 'known' | 'view' | 'showView' | 'showAll'>;
  /** Called when a view is chosen where there is little room. */
  compact?: () => void;
  /** Brings the controls around the model in line with a view that was just shown. */
  adopt: (state: ModelViewState) => void;
}) {
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<{ view: PmiView; shown?: ModelViewState }>();
  const [turned, setTurned] = useState(false);
  const name = params.get('cadView');
  const { views, known } = pmi;
  const wanted = views.find((view) => view.name === name);
  const latest = useRef({ showView: pmi.showView, adopt });
  latest.current = { showView: pmi.showView, adopt };

  const show = useCallback(
    (view: PmiView) => {
      if (!viewer) return;
      setOpen({ view });
      setTurned(false);
      latest.current.showView(view, () => {
        // Only now it has its size, because the pictures were loaded first.
        const shown = viewer.getViewState();
        if (shown) latest.current.adopt(shown);
        setOpen({ view, shown });
      });
      const state = viewer.getViewState();
      if (state) latest.current.adopt(state);
    },
    [viewer]
  );

  useEffect(() => {
    if (viewer && wanted) show(wanted);
    else setOpen(undefined);
  }, [viewer, wanted, show]);

  const shown = open?.shown;
  useEffect(() => {
    if (!viewer || !shown) return;
    return viewer.on('redrawn', () => setTurned(!viewer.isShowing(shown)));
  }, [viewer, shown]);

  const setAddress = (view?: string) =>
    setParams((current) => {
      const next = new URLSearchParams(current);
      if (view === undefined) next.delete('cadView');
      else {
        next.set('section', 'preview');
        next.set('cadView', view);
        // These also decide what the picture looks like.
        next.delete('view');
        next.delete('note');
      }
      return next;
    });

  return {
    list: views,
    /**
     * Shows a view without opening it in the page address, for an answer of Ask Modelryx, which can
     * be undone. Answers with false if there is none of this name.
     */
    look: (wantedName: string) => {
      const view = views.find((entry) => entry.name === wantedName);
      if (!view || !viewer) return false;
      const follow = () => {
        const state = viewer.getViewState();
        if (state) adopt(state);
      };
      pmi.showView(view, follow);
      follow();
      return true;
    },
    open: open?.view,
    changed: !!open && (turned || pmi.view !== open.view.name),
    /** The address names a view that this version does not have. */
    missing: viewer && known && name !== null && !wanted ? name : undefined,
    select: (view: PmiView) => {
      compact?.();
      if (open?.view.name === view.name) show(view);
      else setAddress(view.name);
    },
    reset: () => open && show(open.view),
    close: () => setAddress(),
    /** Closes the view and shows all annotations, from where the user is looking now. */
    showAll: () => {
      if (name !== null) setAddress();
      pmi.showAll();
    },
    linkTo: versions
      ? (view: PmiView) => {
          const url = new URL(window.location.href);
          url.hash = '';
          url.search = new URLSearchParams({
            section: 'preview',
            version: versions.shown,
            cadView: view.name,
          }).toString();
          return url.toString();
        }
      : undefined,
  };
}
export type CadViews = ReturnType<typeof useCadViews>;
