import { useEffect, useRef } from 'react';
import type { AssistantViewerCommand, AssistantViewerParts } from '../api';
import { useViewerSteps } from '../assistant/viewerSteps';
import type { ModelryxViewer, ModelViewState } from '../viewer';
import type { ModelPmi } from './ModelPmi';
import type { ColorBy } from './partColors';
import type { CadViews } from './useCadViews';
import type { Clashes } from './useClashes';

/** Of so many selected parts, an AI model gets to know the names. */
const MOST_SELECTED = 20;

type Controls = {
  /** Brings the controls around the model in line with a picture that was just shown. */
  adopt: (state: ModelViewState) => void;
  /** The same for the section and the exploded view only. */
  adoptCut: (state: ModelViewState) => void;
  /** Colors the parts by data, or shows the colors of the CAD file. */
  color: (by: ColorBy | undefined) => void;
  /** The list of clashes. */
  clashes: Pick<Clashes, 'available' | 'ask' | 'back' | 'forgetPlace' | 'closeList'>;
  /** Dimensions and tolerances on the model. */
  pmi: Pick<ModelPmi, 'open' | 'ask' | 'adopt' | 'asked' | 'restoreAsked'>;
  /** The views that the CAD file has for its dimensions and tolerances. */
  cadViews: Pick<CadViews, 'look'>;
  /** Redraws the structure after parts were hidden or shown. */
  refresh: () => void;
};

/** Does what an answer asks. Says how many parts have no shape, and why something was left out. */
function change(viewer: ModelryxViewer, command: AssistantViewerCommand, controls: Controls) {
  const { parts, section, explosion, color_by: colorBy, look_from: side } = command;
  const shapes = viewer.occurrencesWithShape();
  const selected = viewer
    .getSelectedOccurrences()
    .map(({ occurrenceId }) => occurrenceId)
    .filter((id) => shapes.has(id));
  const wanted = new Set<string>();
  const problems = new Set<string>();
  let done = false;
  /** The parts with a shape, or nothing if there are none. */
  const shown = (choice: AssistantViewerParts) => {
    if (choice.selected) {
      if (!selected.length) problems.add('No part is selected in the 3D view.');
      return selected.length ? selected : undefined;
    }
    choice.ids.forEach((id) => wanted.add(id));
    const ids = choice.ids.filter((id) => shapes.has(id));
    if (!ids.length) problems.add('These parts have no shape in the 3D model.');
    return ids.length ? ids : undefined;
  };

  const cadView = command.cad_view;
  if (cadView) {
    // It sets the whole picture, and everything else builds on that.
    if (controls.cadViews.look(cadView)) done = true;
    else problems.add(`This model has no view “${cadView}”.`);
  }
  if (command.show_all) {
    viewer.showAll();
    done = true;
  }
  let frame: (() => void) | undefined;
  parts.forEach((step) => {
    if (step.do === 'select' && !step.ids.length && !step.selected) {
      viewer.selectOccurrences([]);
      done = true;
      return;
    }
    const ids = shown(step);
    if (!ids) return;
    done = true;
    if (step.do === 'isolate') {
      viewer.selectOccurrences([]);
      viewer.isolateOccurrences(ids);
      frame = () => viewer.fitVisible();
    } else if (step.do === 'hide') {
      viewer.hideOccurrences(ids);
      // What is hidden cannot stay selected without a trace.
      viewer.selectOccurrences(
        viewer
          .getSelectedOccurrences()
          .map(({ occurrenceId }) => occurrenceId)
          .filter((id) => viewer.isOccurrenceVisible(id))
      );
    } else {
      // Hidden parts would be selected without anything to see.
      viewer.showOccurrences(ids);
      if (step.do === 'select') {
        viewer.selectOccurrences(ids);
        frame = () => viewer.fitSelection();
      }
    }
  });
  if (explosion !== null) {
    if (explosion && !viewer.canExplode()) problems.add('This model has no parts to take apart.');
    else {
      viewer.setExplosion(explosion);
      frame ??= () => viewer.fitVisible();
      done = true;
    }
  }
  if (side) {
    viewer.setView(side);
    done = true;
  }
  if (section === 'off') {
    viewer.setSection(undefined);
    done = true;
  } else if (section) {
    const { axis, through, position, move, flip } = section;
    const cut = viewer.getSection();
    if (move) {
      if (!cut) problems.add('There is no cut to move.');
      else if (viewer.moveSection(move.toward, move.by)) done = true;
      else problems.add('Seen from here, the cut does not move in that direction.');
    } else if (!(flip && cut) || axis || through || position !== null) {
      const ids = through && shown(through);
      if (ids || !through) {
        viewer.cutThrough(ids ?? undefined, axis ?? undefined, position ?? undefined);
        done = true;
      }
    }
    const now = flip && viewer.getSection();
    if (now) {
      viewer.setSection({ ...now, flipped: !now.flipped });
      done = true;
    }
  }
  if (command.fit) {
    viewer.fitVisible();
    done = true;
  } else frame?.();
  if (colorBy) {
    controls.color(colorBy === 'cad' ? undefined : colorBy);
    done = true;
  }
  if (command.clashes) {
    const { first, second } = command.clashes;
    const [one, other] = [first && shown(first), second && shown(second)];
    if (!controls.clashes.available) problems.add('This model has only one part.');
    else if ((one || !first) && (other || !second)) {
      // Hidden parts are not checked, but these were asked for.
      const named = [...(one ?? []), ...(other ?? [])];
      if (named.length) viewer.showOccurrences(named);
      controls.clashes.ask(command.id, one ?? undefined, other ?? undefined);
      done = true;
    }
  }
  if (command.pmi === 'off') {
    if (controls.pmi.open) {
      controls.pmi.adopt(undefined);
      done = true;
    } else if (!done) problems.add('No dimensions or tolerances are shown.');
  } else if (command.pmi && cadView) {
    if (done && command.pmi.ids.length) controls.pmi.ask(command.pmi.ids, 'fit', cadView);
  } else if (command.pmi) {
    // Parts, a cut or the size of the window decide about the picture, if they were asked for.
    const camera =
      parts.length || section || command.fit ? undefined : side || explosion ? 'fit' : 'look';
    if (controls.pmi.ask(command.pmi.ids, camera)) {
      done = true;
      if (viewer.getViewState()?.explosion)
        problems.add('Dimensions and tolerances are not drawn while the model is exploded.');
    } else problems.add('These dimensions and tolerances are not on this model.');
  }
  if (section || explosion !== null) {
    const state = viewer.getViewState();
    if (state) controls.adoptCut(state);
  }
  return {
    done,
    missing: [...wanted].filter((id) => !shapes.has(id)).length,
    total: wanted.size,
    problems: [...problems],
  };
}

/** Lets the answers of Ask Modelryx change the picture of this model, and undo that. */
export function useAssistantSteps({
  viewer,
  revisionId,
  snapshotId,
  shownVersion,
  busy,
  ...controls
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
} & Controls) {
  const steps = useViewerSteps();
  const latest = useRef({ busy, controls, shownVersion });
  latest.current = { busy, controls, shownVersion };
  useEffect(() => {
    if (!viewer || snapshotId) return;
    // The pictures before each step, in the order in which the steps were shown.
    let history: {
      id: string;
      before: ModelViewState;
      asked: ModelPmi['asked'];
      checks: boolean;
    }[] = [];
    return steps.attach({
      revisionId,
      busy: () => latest.current.busy,
      state: () => {
        const state = viewer.getViewState();
        const selected = viewer.getSelectedOccurrences().map(({ occurrenceId }) => occurrenceId);
        return {
          open: true,
          selected: selected.slice(0, MOST_SELECTED),
          selected_count: selected.length,
          section: state?.section ?? null,
          explosion: state?.explosion ?? 0,
          color_by: (state?.colorBy as ColorBy | undefined) ?? null,
          pmi: !!state?.pmi,
          ...(state?.cadView && { cad_view: state.cadView }),
        };
      },
      show: (command: AssistantViewerCommand) => {
        const { id, snapshot_id } = command;
        const { shownVersion: shown, controls: around } = latest.current;
        if (snapshot_id && shown && snapshot_id !== shown)
          return { problem: 'There is a newer version of this model. Reload the page to see it.' };
        // The check starts from the whole picture, not from the two parts of an earlier clash.
        if (command.clashes) around.clashes.back();
        const before = viewer.getViewState();
        const { asked } = around.pmi;
        if (!before) return { problem: 'The 3D model is empty.' };
        const { done, missing, total, problems } = change(viewer, command, around);
        if (!done) return { problem: [...problems, 'Nothing was changed.'].join(' ') };
        history.push({ id, before, asked, checks: !!command.clashes });
        around.refresh();
        return { missing, total, notes: problems };
      },
      undo: (id) => {
        const index = history.findIndex((step) => step.id === id);
        if (index < 0) return [];
        const undone = history.slice(index);
        history = history.slice(0, index);
        viewer.applyViewState(undone[0].before);
        const { adopt, clashes, pmi } = latest.current.controls;
        adopt(undone[0].before);
        if (undone[0].before.pmi) pmi.restoreAsked(undone[0].asked);
        if (undone.some(({ checks }) => checks)) clashes.closeList();
        else clashes.forgetPlace();
        return undone.map((step) => step.id);
      },
    });
  }, [steps, viewer, revisionId, snapshotId]);
}
