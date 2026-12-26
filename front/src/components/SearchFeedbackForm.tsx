import { useRef, useState, type FormEvent } from 'react';
import { api, type EngineeringSearchRequest } from '../workflow-api';
import { randomUUID } from '../uuid';
import './Feedback.css';

export type FeedbackCandidate = {
  id: string;
  category: string;
  origin: 'search' | 'assistant';
  kind: 'interpretation' | 'answer' | 'tool_choice' | 'missing_evidence';
  created_at: string;
  expires_at: string;
  version: number;
  state: string;
  share_for_review: boolean;
  evidence_available: boolean;
  comment: string | null;
  proposed_correction: string | null;
  interpretation: EngineeringSearchRequest | null;
  corrected_request: EngineeringSearchRequest | null;
  source_versions: {
    item_id: string;
    revision_id: string | null;
    snapshot_id: string | null;
    fingerprint: string;
  }[];
  source_count: number;
  sources_truncated: boolean;
  correction_versions: FeedbackCandidate['source_versions'];
  correction_sources: { item_id: string; revision_id: string }[];
  expected_tool: { name: string; arguments: Record<string, unknown> } | null;
  assistant: {
    message_id: string;
    conversation_id: string;
    question: string;
    answer: string;
    answer_truncated: boolean;
    intent: string;
    surface: string;
    references: { item_id: string; revision_id: string | null; label: string }[];
    tools: { name: string; status: string }[];
  } | null;
  review: { note: string; reviewed_at: string } | null;
};

type SearchFeedbackProps = {
  sessionId: string;
  eventId: string;
  interpretation: EngineeringSearchRequest;
};
type FeedbackOrigin =
  ({ type: 'search' } & SearchFeedbackProps) | { type: 'assistant'; messageId: string };

export function SearchFeedbackForm(props: SearchFeedbackProps) {
  return <FeedbackForm origin={{ type: 'search', ...props }} />;
}

export function AssistantFeedbackForm({ messageId }: { messageId: string }) {
  return <FeedbackForm origin={{ type: 'assistant', messageId }} />;
}

function FeedbackForm({ origin }: { origin: FeedbackOrigin }) {
  const isAssistant = origin.type === 'assistant';
  const [candidate, setCandidate] = useState<FeedbackCandidate | null>(null);
  const [category, setCategory] = useState('incorrect_interpretation');
  const [kind, setKind] = useState('answer');
  const [comment, setComment] = useState('');
  const [correction, setCorrection] = useState('');
  const [correctedJson, setCorrectedJson] = useState(
    origin.type === 'search' ? JSON.stringify(origin.interpretation, null, 2) : ''
  );
  const [expectedToolJson, setExpectedToolJson] = useState('');
  const [sourcesJson, setSourcesJson] = useState('[]');
  const [shared, setShared] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const submissionId = useRef(randomUUID());

  function restore(saved: FeedbackCandidate) {
    setCandidate(saved);
    setComment(saved.comment ?? '');
    setCorrection(saved.proposed_correction ?? '');
    setCorrectedJson(
      saved.corrected_request ? JSON.stringify(saved.corrected_request, null, 2) : ''
    );
    setShared(saved.share_for_review);
    setKind(saved.kind);
    setExpectedToolJson(saved.expected_tool ? JSON.stringify(saved.expected_tool, null, 2) : '');
    setSourcesJson(JSON.stringify(saved.correction_sources, null, 2));
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const payload = {
        comment: comment || null,
        proposed_correction: correction || null,
        ...(isAssistant
          ? {
              expected_tool:
                kind === 'tool_choice' && expectedToolJson.trim()
                  ? JSON.parse(expectedToolJson)
                  : null,
              correction_sources: JSON.parse(sourcesJson),
            }
          : { corrected_request: correctedJson.trim() ? JSON.parse(correctedJson) : null }),
        share_for_review: shared,
      };
      if (candidate) {
        setCandidate(
          await api<FeedbackCandidate>(`/ai/feedback/${candidate.id}`, 'PUT', {
            ...payload,
            expected_version: candidate.version,
          })
        );
      } else {
        const created = await api<{ id: string }>(
          origin.type === 'assistant'
            ? `/ai/assistant/messages/${origin.messageId}/feedback`
            : `/ai/search/sessions/${origin.sessionId}/feedback`,
          'POST',
          {
            ...payload,
            ...(origin.type === 'assistant'
              ? { kind }
              : { category, search_event_id: origin.eventId }),
            client_feedback_id: submissionId.current,
          }
        );
        setCandidate(await api<FeedbackCandidate>(`/ai/feedback/${created.id}`));
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to save feedback');
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="search-feedback">
      <summary>
        {isAssistant ? 'Report or correct this answer' : 'Report or correct this interpretation'}
      </summary>
      <p>
        Feedback is private unless you share it with administrators for review. Corrections do not
        change search behavior or engineering records.
      </p>
      <form onSubmit={save}>
        <label>
          Issue
          <select
            value={isAssistant ? kind : category}
            disabled={!!candidate || busy}
            onChange={(event) =>
              isAssistant ? setKind(event.target.value) : setCategory(event.target.value)
            }
          >
            {isAssistant ? (
              <>
                <option value="answer">Incorrect answer</option>
                <option value="tool_choice">Wrong tool choice</option>
                <option value="missing_evidence">Missing evidence</option>
              </>
            ) : (
              <>
                <option value="incorrect_interpretation">Misunderstood filters</option>
                <option value="missing_result">Missing result or evidence</option>
                <option value="irrelevant_result">Irrelevant result</option>
                <option value="other">Other</option>
              </>
            )}
          </select>
        </label>
        <label>
          Comment
          <textarea
            maxLength={1000}
            value={comment}
            onChange={(event) => setComment(event.target.value)}
          />
        </label>
        <label>
          Proposed correction
          <textarea
            maxLength={2000}
            value={correction}
            onChange={(event) => setCorrection(event.target.value)}
          />
        </label>
        {!isAssistant && (
          <details>
            <summary>Corrected search filters (JSON)</summary>
            <p>
              Edit the interpretation for evaluation. These filters will not be executed by saving
              feedback.
            </p>
            <textarea
              aria-label="Corrected search filters"
              rows={12}
              maxLength={16384}
              value={correctedJson}
              onChange={(event) => setCorrectedJson(event.target.value)}
            />
          </details>
        )}
        {isAssistant && kind === 'tool_choice' && (
          <details>
            <summary>Expected tool and arguments (JSON)</summary>
            <p>
              Choose search_items or get_item_revision using the read-only tool schema. Saving
              feedback validates these arguments without executing the tool.
            </p>
            <textarea
              aria-label="Expected tool and arguments"
              placeholder={'{"name":"search_items","arguments":{"request":{"limit":20}}}'}
              rows={10}
              maxLength={16384}
              value={expectedToolJson}
              onChange={(event) => setExpectedToolJson(event.target.value)}
            />
          </details>
        )}
        {isAssistant && (
          <details>
            <summary>Supporting revision references (JSON)</summary>
            <p>
              Optionally supply up to 20 additional references as an array of objects with item_id
              and revision_id. Answer corrections need current revision evidence before approval.
            </p>
            <textarea
              aria-label="Supporting revision references"
              rows={5}
              maxLength={4096}
              value={sourcesJson}
              onChange={(event) => setSourcesJson(event.target.value)}
            />
          </details>
        )}
        <label className="feedback-sharing">
          <input
            type="checkbox"
            checked={shared}
            onChange={(event) => setShared(event.target.checked)}
          />
          {isAssistant
            ? 'Share the original question, answer, tool names/statuses, comment, correction and source references with administrators for review'
            : 'Share this comment, correction, interpretation and source references with administrators for review'}
        </label>
        <button type="submit" className="button secondary" disabled={busy}>
          {busy ? 'Saving…' : candidate ? 'Save correction' : 'Save feedback'}
        </button>
        {candidate && (
          <>
            <p role="status">
              Saved: {candidate.state.replaceAll('_', ' ')}. Expires{' '}
              {new Date(candidate.expires_at).toLocaleDateString()}. Editing resets the review.
            </p>
            {!candidate.evidence_available && (
              <p className="search-warning">
                Evidence changed or is unavailable.{' '}
                {isAssistant ? 'Ask the question again' : 'Run the search again'} to submit a
                current candidate.
              </p>
            )}
            {candidate.review && <p>Review: {candidate.review.note}</p>}
            {candidate.share_for_review && (
              <button
                type="button"
                className="button secondary"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError('');
                  try {
                    restore(
                      await api<FeedbackCandidate>(`/ai/feedback/${candidate.id}/unshare`, 'POST')
                    );
                  } catch (reason) {
                    setError(
                      reason instanceof Error ? reason.message : 'Unable to withdraw sharing'
                    );
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Make private
              </button>
            )}
            <button
              type="button"
              className="button secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setError('');
                try {
                  const saved = await api<FeedbackCandidate>(`/ai/feedback/${candidate.id}`);
                  restore(saved);
                } catch (reason) {
                  setError(reason instanceof Error ? reason.message : 'Unable to reload feedback');
                } finally {
                  setBusy(false);
                }
              }}
            >
              Reload saved feedback
            </button>
            <button
              type="button"
              className="button secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setError('');
                try {
                  await api(`/ai/feedback/${candidate.id}`, 'DELETE');
                  setCandidate(null);
                  submissionId.current = randomUUID();
                } catch (reason) {
                  setError(reason instanceof Error ? reason.message : 'Unable to delete feedback');
                } finally {
                  setBusy(false);
                }
              }}
            >
              Delete feedback
            </button>
          </>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </form>
    </details>
  );
}
