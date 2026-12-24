import { useCallback, useEffect, useRef, useState } from 'react';
import type { ClashMessage } from '../clash/clash.worker';
import ClashWorker from '../clash/clash.worker?worker';
import type { ClashPlace, ClashReport } from '../clash/clashFinder';
import type { ModelryxViewer, ModelViewState } from '../viewer';

type Check =
  | { state: 'running'; done: number; total: number }
  | {
      state: 'done';
      report: ClashReport;
      parts: number;
      hidden: number;
      /** Of the parts, how many were compared with the others. Undefined for all. */
      chosen?: number;
    }
  | { state: 'stopped' }
  | { state: 'failed' };

/** Finds parts of the open model that overlap. The calculation runs beside the page. */
export function useClashes({
  viewer,
  adopt,
}: {
  /** The viewer once its model is ready. */
  viewer: ModelryxViewer | null;
  /** Brings the controls around the model in line with a picture that was just shown. */
  adopt: (state: ModelViewState) => void;
}) {
  const [open, setOpen] = useState(false);
  const [check, setCheck] = useState<Check>();
  const [shown, setShown] = useState<ClashPlace>();
  /** The picture before the first place was shown. */
  const [before, setBefore] = useState<ModelViewState>();
  const worker = useRef<Worker>(undefined);
  const latest = useRef(adopt);
  latest.current = adopt;

  const terminate = useCallback(() => {
    worker.current?.terminate();
    worker.current = undefined;
  }, []);
  useEffect(() => {
    // Another model has its own clashes.
    setOpen(false);
    setCheck(undefined);
    setShown(undefined);
    setBefore(undefined);
    return terminate;
  }, [viewer, terminate]);

  const back = () => {
    if (!viewer || !before) return;
    viewer.applyViewState(before);
    latest.current(before);
    setBefore(undefined);
    setShown(undefined);
  };
  /** With structure items, only their parts are compared with the others. */
  const start = (selected?: string[]) => {
    if (!viewer) return;
    terminate();
    back();
    // `back` has shown the parts again that a place had hidden.
    const { input, parts, hidden, chosen } = viewer.getClashInput(selected);
    setCheck({ state: 'running', done: 0, total: 0 });
    const current = new ClashWorker();
    worker.current = current;
    const finish = (result: Check) => {
      if (worker.current !== current) return;
      terminate();
      setCheck(result);
    };
    current.onmessage = ({ data }: MessageEvent<ClashMessage>) => {
      if (worker.current !== current) return;
      if (data.type === 'progress')
        setCheck({ state: 'running', done: data.done, total: data.total });
      else if (data.type === 'done')
        finish({
          state: 'done',
          report: data.report,
          parts,
          hidden,
          ...(selected && { chosen }),
        });
      else finish({ state: 'failed' });
    };
    current.onerror = () => finish({ state: 'failed' });
    current.postMessage(input);
  };

  return {
    open,
    check,
    shown,
    available: !!viewer?.canClash(),
    start,
    stop: () => {
      terminate();
      setCheck({ state: 'stopped' });
    },
    toggle: () => {
      if (open) {
        terminate();
        back();
        setCheck(undefined);
      } else start();
      setOpen(!open);
    },
    show: (place: ClashPlace) => {
      const now = viewer?.getViewState();
      if (!viewer || !now) return;
      setBefore((earlier) => earlier ?? now);
      viewer.showClash(place.components, place.overlap);
      setShown(place);
      const state = viewer.getViewState();
      if (state) latest.current(state);
    },
    back,
    /** Items without a shape, or with a hidden one, cannot be checked. */
    checkable: (ids: string[]) => ids.filter((id) => viewer?.isOccurrenceVisible(id)),
    /** The middle of the overlap, as a place for a note. */
    placeOf: ({ components, overlap }: ClashPlace) => viewer?.getClashPlace(components, overlap),
  };
}
export type Clashes = ReturnType<typeof useClashes>;
