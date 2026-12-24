import { useEffect, useMemo, useRef } from 'react';
import { useViewerSteps } from '../assistant/viewerSteps';
import { THINNEST_MM } from '../clash/clashFinder';
import { clashRows, clashSummary, type PartName } from '../clash/clashParts';
import type { Clashes } from './useClashes';
import type { ClashMarks } from './useClashMarks';

const STOPPED = 'The clash check was stopped.';

/** Shows below an answer of Ask Modelryx what the check that it started has found. */
export function useClashAnswer(
  { askedBy, check }: Pick<Clashes, 'askedBy' | 'check'>,
  marks: Pick<ClashMarks, 'isIntended'>,
  nameOf: (component: string) => PartName
) {
  const steps = useViewerSteps();
  const report = askedBy && check?.state === 'done' ? check.report : undefined;
  const all = useMemo(
    () => (report ? clashRows(report.places, nameOf, THINNEST_MM) : []),
    [report, nameOf]
  );
  let result: string | undefined;
  if (check?.state === 'running') result = 'Checking for clashes…';
  else if (check?.state === 'stopped') result = STOPPED;
  else if (check?.state === 'failed') result = 'The clash check could not be finished.';
  else if (report) {
    const rows = all.filter((row) => !marks.isIntended(row));
    result = clashSummary(rows, all.length - rows.length, report, THINNEST_MM);
  }

  /** The answer whose check is not finished. */
  const waiting = useRef<string>(undefined);
  useEffect(() => {
    // The list was closed, or another check was started.
    if (waiting.current && (waiting.current !== askedBy || !check))
      steps.report(waiting.current, STOPPED);
    waiting.current = check?.state === 'running' ? askedBy : undefined;
    if (askedBy && result) steps.report(askedBy, result);
  }, [steps, askedBy, check, result]);
}
