import { useViewerStep, useViewerSteps, type ViewerStep } from './viewerSteps';

/** Everything that is asked is about parts or dimensions that come into the picture. */
const onlyShows = ({ command }: ViewerStep) =>
  (command.parts.length > 0 || !!command.pmi || !!command.cad_view) &&
  command.pmi !== 'off' &&
  command.parts.every((step) => step.do !== 'hide') &&
  !command.section &&
  command.explosion === null &&
  !command.color_by &&
  !command.look_from;

/** Nothing else than the clash check. */
const onlyChecks = ({ command }: ViewerStep) =>
  !!command.clashes &&
  !command.pmi &&
  !command.cad_view &&
  !command.show_all &&
  !command.parts.length &&
  !command.section &&
  command.explosion === null &&
  !command.color_by &&
  !command.look_from &&
  !command.fit;

function textOf(step: ViewerStep): string {
  switch (step.state) {
    case 'waiting':
      return 'Waiting for the 3D view…';
    case 'held':
      return 'Not shown yet, because you are writing a note or measuring.';
    case 'shown':
      return [
        ...(onlyChecks(step)
          ? []
          : [onlyShows(step) ? 'Shown in the 3D view.' : 'The 3D view was changed.']),
        ...(step.result ? [step.result] : []),
        ...(step.notes ?? []),
        ...(step.missing && step.missing < (step.total ?? 0)
          ? [
              `${step.missing} of ${step.total} parts ${step.missing === 1 ? 'has' : 'have'} no shape there.`,
            ]
          : []),
      ].join(' ');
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
