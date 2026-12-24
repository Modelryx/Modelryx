import { useEffect, useRef } from 'react';
import type { AssistantViewerCommand } from '../api';
import { useViewerSteps } from '../assistant/viewerSteps';
import type { ModelryxViewer, ModelViewState } from '../viewer';

/** Lets the answers of Ask Modelryx change the picture of this model, and undo that. */
export function useAssistantSteps({
  viewer,
  revisionId,
  snapshotId,
  shownVersion,
  busy,
  adopt,
  refresh,
}: {
  /** The viewer once its model is ready. */
  viewer: ModelryxViewer | null;
  revisionId: string;
  /** Set for an older version, which answers leave alone. */
  snapshotId?: string;
  /** The content that the model on the screen was made from. */
  shownVersion?: string;
  /** The user is in the middle of something that a new picture would disturb. */
  busy: boolean;
  /** Brings the controls around the model in line with a picture that was just shown. */
  adopt: (state: ModelViewState) => void;
  /** Redraws the structure after parts were hidden or shown. */
  refresh: () => void;
}) {
  const steps = useViewerSteps();
  const latest = useRef({ busy, adopt, refresh, shownVersion });
  latest.current = { busy, adopt, refresh, shownVersion };
  useEffect(() => {
    if (!viewer || snapshotId) return;
    // The pictures before each step, in the order in which the steps were shown.
    let history: { id: string; before: ModelViewState }[] = [];
    return steps.attach({
      revisionId,
      busy: () => latest.current.busy,
      show: ({ id, snapshot_id, parts }: AssistantViewerCommand) => {
        const { shownVersion: shown, refresh: redraw } = latest.current;
        if (snapshot_id && shown && snapshot_id !== shown)
          return { problem: 'There is a newer version of this model. Reload the page to see it.' };
        const before = viewer.getViewState();
        const shapes = viewer.occurrencesWithShape();
        const ids = parts.ids.filter((part) => shapes.has(part));
        if (!before || !ids.length)
          return { problem: 'These parts have no shape in the 3D model. Nothing was changed.' };
        if (parts.do === 'isolate') {
          viewer.selectOccurrences([]);
          viewer.isolateOccurrences(ids);
          viewer.fitVisible();
        } else {
          // Hidden parts would be selected without anything to see.
          viewer.showOccurrences(ids);
          viewer.selectOccurrences(ids);
          viewer.fitSelection();
        }
        history.push({ id, before });
        redraw();
        return { missing: parts.ids.length - ids.length };
      },
      undo: (id) => {
        const index = history.findIndex((step) => step.id === id);
        if (index < 0) return [];
        const undone = history.slice(index);
        history = history.slice(0, index);
        viewer.applyViewState(undone[0].before);
        latest.current.adopt(undone[0].before);
        return undone.map((step) => step.id);
      },
    });
  }, [steps, viewer, revisionId, snapshotId]);
}
