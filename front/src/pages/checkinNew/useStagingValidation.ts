import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  api,
  type AIActionExecution,
  type AIActionProposal,
  type ValidationAnalysis,
  type ValidationReport,
} from '../../workflow-api';
import { randomUUID } from '../../uuid';
import type { CommitProcessingJob } from './model';

/**
 * Validation for one staging session: run it, keep its history, ask AI to explain it,
 * acknowledge warnings, and confirm or cancel an AI-proposed validation run.
 */
export function useStagingValidation(stagingId: string | null) {
  const [validation, setValidation] = useState<ValidationReport | null>(null);
  const [validationHistory, setValidationHistory] = useState<ValidationReport[]>([]);
  const [analysis, setAnalysis] = useState<ValidationAnalysis | null>(null);
  const [validationBusy, setValidationBusy] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [actionProposal, setActionProposal] = useState<AIActionProposal | null>(null);
  const [actionExecution, setActionExecution] = useState<AIActionExecution | null>(null);
  const [actionBusy, setActionBusy] = useState(false);

  const generation = useRef({});

  /** Forget everything about the previous staging session. */
  const resetValidation = useCallback(() => {
    generation.current = {};
    setValidationBusy(false);
    setActionBusy(false);
    setValidation(null);
    setValidationHistory([]);
    setAnalysis(null);
    setValidationError(null);
    setActionProposal(null);
    setActionExecution(null);
  }, []);

  useLayoutEffect(() => {
    resetValidation();
    return () => {
      generation.current = {};
    };
  }, [stagingId, resetValidation]);

  // A stage can be replaced while a validation, acknowledgement or AI action is in flight.
  async function run(
    setBusy: (busy: boolean) => void,
    work: (current: () => boolean) => Promise<void>
  ) {
    const started = generation.current;
    const current = () => started === generation.current;
    setBusy(true);
    setValidationError(null);
    try {
      await work(current);
    } catch (error) {
      if (current()) setValidationError((error as Error).message);
    } finally {
      if (current()) setBusy(false);
    }
  }

  async function loadHistory(current: () => boolean) {
    const history = await api<ValidationReport[]>(
      `/staging/${stagingId}/validation/history?limit=20`
    );
    if (current()) setValidationHistory(history);
  }

  const runValidation = async () => {
    if (!stagingId) return;
    setAnalysis(null);
    await run(setValidationBusy, async (current) => {
      const report = await api<ValidationReport>(`/staging/${stagingId}/validate`, 'POST');
      if (!current()) return;
      setValidation(report);
      await loadHistory(current);
    });
  };

  const proposeValidation = async () => {
    if (!stagingId) return;
    setActionExecution(null);
    await run(setActionBusy, async (current) => {
      const proposal = await api<AIActionProposal>('/ai/actions/proposals', 'POST', {
        tool_name: 'request_validation',
        arguments: { staging_id: stagingId },
      });
      if (current()) setActionProposal(proposal);
    });
  };

  const decideProposal = async (confirm: boolean) => {
    if (!actionProposal || !stagingId) return;
    const path = `/ai/actions/proposals/${actionProposal.id}`;
    await run(setActionBusy, async (current) => {
      if (!confirm) {
        const cancelled = await api<AIActionProposal>(path + '/cancel', 'POST');
        if (current()) setActionProposal(cancelled);
        return;
      }
      const execution = await api<AIActionExecution>(path + '/confirm', 'POST', {
        confirmed: true,
        idempotency_key: randomUUID(),
      });
      if (!current()) return;
      setActionExecution(execution);
      const latest = await api<AIActionProposal>(path);
      if (!current()) return;
      setActionProposal(latest);
      if (execution.status === 'SUCCEEDED') {
        const report = await api<ValidationReport>(`/staging/${stagingId}/validation`);
        if (!current()) return;
        setValidation(report);
        await loadHistory(current);
      }
    });
  };

  const explainValidation = async () => {
    if (!stagingId || !validation) return;
    await run(setValidationBusy, async (current) => {
      const analysis = await api<ValidationAnalysis>(
        `/staging/${stagingId}/validation/ai-analysis`
      );
      if (current()) setAnalysis(analysis);
    });
  };

  const acknowledgeWarning = async (findingId: string) => {
    if (!stagingId || !validation) return;
    await run(setValidationBusy, async (current) => {
      await api(`/staging/${stagingId}/validation/findings/${findingId}/acknowledge`, 'POST', {});
      if (!current()) return;
      const report = await api<ValidationReport>(`/staging/${stagingId}/validation`);
      if (current()) setValidation(report);
    });
  };

  return {
    validation,
    validationHistory,
    analysis,
    validationBusy,
    validationError,
    actionProposal,
    actionExecution,
    actionBusy,
    setValidation,
    resetValidation,
    runValidation,
    proposeValidation,
    decideProposal,
    explainValidation,
    acknowledgeWarning,
  };
}

/** Poll the processing jobs of a just-committed revision until they finish. */
export function useCommitProcessing(committedRevisionId: string | null) {
  const [commitProcessingJobs, setCommitProcessingJobs] = useState<CommitProcessingJob[]>([]);
  const [commitProcessingLoaded, setCommitProcessingLoaded] = useState(false);
  const [commitProcessingError, setCommitProcessingError] = useState('');
  const [commitProcessingRefresh, setCommitProcessingRefresh] = useState(0);

  useEffect(() => {
    if (!committedRevisionId) return;
    let cancelled = false;
    let timer: number | undefined;

    const loadProcessing = async () => {
      try {
        const jobs = await api<CommitProcessingJob[]>(
          `/revisions/${committedRevisionId}/processing-jobs`
        );
        if (cancelled) return;
        setCommitProcessingJobs(jobs);
        setCommitProcessingLoaded(true);
        setCommitProcessingError('');
        const finished =
          jobs.length > 0 && jobs.every((job) => ['SUCCEEDED', 'FAILED'].includes(job.state));
        if (!finished) timer = window.setTimeout(() => void loadProcessing(), 2000);
      } catch (reason) {
        if (cancelled) return;
        setCommitProcessingLoaded(true);
        setCommitProcessingError(
          reason instanceof Error ? reason.message : 'Unable to load processing status.'
        );
        timer = window.setTimeout(() => void loadProcessing(), 5000);
      }
    };

    void loadProcessing();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [committedRevisionId, commitProcessingRefresh]);

  const retryCommitProcessing = async (jobId: string) => {
    setCommitProcessingError('');
    try {
      await api(`/processing-jobs/${jobId}/retry`, 'POST');
      setCommitProcessingLoaded(false);
      setCommitProcessingRefresh((value) => value + 1);
    } catch (reason) {
      setCommitProcessingError(
        reason instanceof Error ? reason.message : 'Unable to retry processing.'
      );
    }
  };

  /** Clear the status before a new commit starts polling. */
  const resetCommitProcessing = useCallback(() => {
    setCommitProcessingJobs([]);
    setCommitProcessingLoaded(false);
  }, []);

  return {
    commitProcessingJobs,
    commitProcessingLoaded,
    commitProcessingError,
    retryCommitProcessing,
    resetCommitProcessing,
  };
}
