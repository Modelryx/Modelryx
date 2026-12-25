import { createContext, useContext, useSyncExternalStore } from 'react';
import type { AssistantViewContext, AssistantViewerCommand } from '../api';

/** A change of the 3D view that an answer asked for. The answer shows what became of it. */
export type ViewerStep = {
  /** The answer that it belongs to. */
  id: string;
  /** The revision whose model it is for. */
  revisionId: string;
  command: AssistantViewerCommand;
  state:
    | 'waiting' // for the model
    | 'held' // because the user is in the middle of something
    | 'shown'
    | 'undone'
    | 'failed'
    | 'closed';
  /** Why it failed. */
  problem?: string;
  /** Of `total` parts, how many have no shape in the model. */
  missing?: number;
  total?: number;
  /** What could not be done, while the rest was. */
  notes?: string[];
  /** What the clash check found, or that it is still running. */
  result?: string;
};

/** What the 3D view that is open can do with a step. */
export type StepViewer = {
  revisionId: string;
  /** What the view is set to, for questions about it. */
  state: () => AssistantViewContext;
  /** The user is writing a note or measuring, and is not to be disturbed. */
  busy: () => boolean;
  show: (
    command: AssistantViewerCommand
  ) => { missing: number; total: number; notes: string[] } | { problem: string };
  /** Returns to the picture before this step. Answers with it and the steps after it. */
  undo: (id: string) => string[];
};

/** Hands the steps to the 3D view, whenever that opens, and remembers what became of them. */
export class ViewerSteps {
  private steps: ViewerStep[] = [];
  private viewer?: StepViewer;
  private readonly listeners = new Set<() => void>();

  readonly subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };
  readonly all = () => this.steps;

  /** For an answer on a page without a 3D view. */
  refuse(command: AssistantViewerCommand, problem: string) {
    if (this.steps.some((step) => step.id === command.id)) return;
    const step = { id: command.id, revisionId: '', command, state: 'failed', problem } as const;
    this.steps = [...this.steps, step];
    this.notify();
  }

  add(command: AssistantViewerCommand, revisionId: string) {
    const { id } = command;
    if (this.steps.some((step) => step.id === id)) return;
    this.steps = [...this.steps, { id, revisionId, command, state: 'waiting' }];
    this.notify();
    this.start(id);
  }

  /** What the 3D view of this revision is set to. It can be on another tab, and not open yet. */
  view(revisionId?: string | null): AssistantViewContext {
    return this.viewer && this.viewer.revisionId === revisionId
      ? this.viewer.state()
      : { open: false };
  }

  /** Called when a model is ready. The result is to be called when it is gone. */
  attach(viewer: StepViewer): () => void {
    this.viewer = viewer;
    this.steps
      .filter((step) => step.state === 'waiting' && step.revisionId === viewer.revisionId)
      .forEach((step) => this.start(step.id));
    return () => {
      if (this.viewer !== viewer) return;
      this.viewer = undefined;
      // Without the picture there is nothing left to undo.
      this.change((step) => step.state !== 'waiting', { state: 'closed' });
    };
  }

  /** The user asked for it, whatever else is going on. */
  show(id: string) {
    const step = this.steps.find((entry) => entry.id === id);
    if (!step || this.viewer?.revisionId !== step.revisionId) return;
    const result = this.viewer.show(step.command);
    this.change(
      (entry) => entry.id === id,
      'problem' in result
        ? { state: 'failed', problem: result.problem }
        : { state: 'shown', ...result }
    );
  }

  undo(id: string) {
    const undone = this.viewer?.undo(id) ?? [];
    this.change((step) => undone.includes(step.id), { state: 'undone' });
  }

  report(id: string, result: string) {
    const known = this.steps.find((step) => step.id === id);
    if (known?.state === 'shown' && known.result !== result)
      this.change((step) => step.id === id, { result });
  }

  /** There will be no 3D view for the steps that wait for one. */
  fail(revisionId: string, problem: string) {
    this.change((step) => step.state === 'waiting' && step.revisionId === revisionId, {
      state: 'failed',
      problem,
    });
  }

  /** The user left the page that the steps were for. */
  close(revisionId: string) {
    this.change((step) => step.revisionId === revisionId, { state: 'closed' });
  }

  /** Whether the last step still needs the user. */
  held() {
    return this.steps.at(-1)?.state === 'held';
  }

  private start(id: string) {
    const step = this.steps.find((entry) => entry.id === id);
    if (!step || this.viewer?.revisionId !== step.revisionId) return;
    if (this.viewer.busy()) this.change((entry) => entry === step, { state: 'held' });
    else this.show(id);
  }

  private change(which: (step: ViewerStep) => boolean, values: Partial<ViewerStep>) {
    let changed = false;
    this.steps = this.steps.map((step) => {
      // What failed or was closed stays that way.
      if (!which(step) || step.state === 'failed' || step.state === 'closed') return step;
      changed = true;
      return { ...step, ...values };
    });
    if (changed) this.notify();
  }

  private notify() {
    this.listeners.forEach((listener) => listener());
  }
}

export const ViewerStepsContext = createContext(new ViewerSteps());

export const useViewerSteps = () => useContext(ViewerStepsContext);

/** The step of an answer. Undefined for answers from the history, which change nothing. */
export function useViewerStep(id: string): ViewerStep | undefined {
  const steps = useViewerSteps();
  return useSyncExternalStore(steps.subscribe, steps.all).find((step) => step.id === id);
}

/** Whether an answer waits for the model of this revision. */
export function useStepWaiting(revisionId: string): boolean {
  const steps = useViewerSteps();
  return useSyncExternalStore(steps.subscribe, steps.all).some(
    (step) => step.state === 'waiting' && step.revisionId === revisionId
  );
}
