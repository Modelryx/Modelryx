import { useViewerStep, useViewerSteps, type ViewerStep } from './viewerSteps';

function textOf(step: ViewerStep): string {
  const total = step.command.parts.ids.length;
  switch (step.state) {
    case 'waiting':
      return 'Waiting for the 3D view…';
    case 'held':
      return 'Not shown yet, because you are writing a note or measuring.';
    case 'shown':
      return step.missing
        ? `Shown in the 3D view. ${step.missing} of ${total} parts ${step.missing === 1 ? 'has' : 'have'} no shape there.`
        : 'Shown in the 3D view.';
    case 'undone':
      return 'Undone.';
    case 'failed':
      return step.problem ?? 'The 3D view could not be changed.';
    case 'closed':
      return 'The 3D view was closed since.';
  }
}

/** What became of the change that an answer made in the 3D view, and the way back. */
export function ViewerStepStatus({ id }: { id: string }) {
  const steps = useViewerSteps();
  const step = useViewerStep(id);
  if (!step) return null;
  return (
    <div className="assistant-viewer-step">
      <span role="status">{textOf(step)}</span>
      {step.state === 'shown' && (
        <button type="button" onClick={() => steps.undo(id)}>
          Undo
        </button>
      )}
      {(step.state === 'held' || step.state === 'undone') && (
        <button type="button" onClick={() => steps.show(id)}>
          {step.state === 'held' ? 'Show in 3D' : 'Show again'}
        </button>
      )}
    </div>
  );
}
