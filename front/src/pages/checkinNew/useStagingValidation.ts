import { useCallback, useEffect, useState } from 'react';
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

  /** Forget everything about the previous staging session. */
  const resetValidation = useCallback(() => {
    setValidation(null);
    setValidationHistory([]);
    setAnalysis(null);
    setValidationError(null);
    setActionProposal(null);
    setActionExecution(null);
  }, []);

  const runValidation = async () => {
    if (!stagingId) return;
    setValidationBusy(true);
    setValidationError(null);
    setAnalysis(null);
    try {
      const report = await api<ValidationReport>(`/staging/${stagingId}/validate`, 'POST');
      setValidation(report);
      setValidationHistory(
        await api<ValidationReport[]>(`/staging/${stagingId}/validation/history?limit=20`)
      );
    } catch (error) {
      setValidationError((error as Error).message);
    } finally {
      setValidationBusy(false);
    }
  };

  const proposeValidation = async () => {
    if (!stagingId) return;
    setActionBusy(true);
    setValidationError(null);
    setActionExecution(null);
    try {
      setActionProposal(
        await api<AIActionProposal>('/ai/actions/proposals', 'POST', {
          tool_name: 'request_validation',
          arguments: { staging_id: stagingId },
        })
      );
    } catch (error) {
      setValidationError((error as Error).message);
    } finally {
      setActionBusy(false);
    }
  };

  const decideProposal = async (confirm: boolean) => {
    if (!actionProposal || !stagingId) return;
    setActionBusy(true);
    setValidationError(null);
    try {
      if (!confirm) {
        setActionProposal(
          await api<AIActionProposal>(`/ai/actions/proposals/${actionProposal.id}/cancel`, 'POST')
        );
        return;
      }
      const execution = await api<AIActionExecution>(
        `/ai/actions/proposals/${actionProposal.id}/confirm`,
        'POST',
        { confirmed: true, idempotency_key: randomUUID() }
      );
      setActionExecution(execution);
      setActionProposal(await api<AIActionProposal>(`/ai/actions/proposals/${actionProposal.id}`));
      if (execution.status === 'SUCCEEDED') {
        setValidation(await api<ValidationReport>(`/staging/${stagingId}/validation`));
        setValidationHistory(
          await api<ValidationReport[]>(`/staging/${stagingId}/validation/history?limit=20`)
        );
      }
    } catch (error) {
      setValidationError((error as Error).message);
    } finally {
      setActionBusy(false);
    }
  };

  const explainValidation = async () => {
    if (!stagingId || !validation) return;
    setValidationBusy(true);
    setValidationError(null);
    try {
      setAnalysis(await api<ValidationAnalysis>(`/staging/${stagingId}/validation/ai-analysis`));
    } catch (error) {
      setValidationError((error as Error).message);
    } finally {
      setValidationBusy(false);
    }
  };

  const acknowledgeWarning = async (findingId: string) => {
    if (!stagingId || !validation) return;
    setValidationBusy(true);
    setValidationError(null);
    try {
      await api(`/staging/${stagingId}/validation/findings/${findingId}/acknowledge`, 'POST', {});
      setValidation(await api<ValidationReport>(`/staging/${stagingId}/validation`));
    } catch (error) {
      setValidationError((error as Error).message);
    } finally {
      setValidationBusy(false);
    }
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
