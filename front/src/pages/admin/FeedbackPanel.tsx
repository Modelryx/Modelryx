import { AdminHeading } from './AdminHeading';
import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../../api';
import type { FeedbackCandidate } from '../../components/SearchFeedbackForm';
import '../../components/Feedback.css';

function CandidateReview({
  candidate,
  onReviewed,
}: {
  candidate: FeedbackCandidate;
  onReviewed: () => void;
}) {
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function review(decision: 'APPROVED_FOR_EVALUATION' | 'REJECTED') {
    setBusy(true);
    setError('');
    try {
      await api(`/ai/feedback/${candidate.id}/review`, 'POST', {
        expected_version: candidate.version,
        decision,
        note,
      });
      onReviewed();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to review feedback');
    } finally {
      setBusy(false);
    }
  }
  return (
    <article className="admin-section feedback-review">
      <h3>
        {(candidate.origin === 'assistant' ? candidate.kind : candidate.category).replaceAll(
          '_',
          ' '
        )}
      </h3>
      <p>
        Submitted {new Date(candidate.created_at).toLocaleString()} · expires{' '}
        {new Date(candidate.expires_at).toLocaleDateString()}
      </p>
      {candidate.evidence_available ? (
        <>
          <p>{candidate.comment}</p>
          <p>Proposed correction: {candidate.proposed_correction || 'None supplied'}</p>
          {candidate.assistant && (
            <>
              <details>
                <summary>Original assistant exchange</summary>
                <p>
                  {candidate.assistant.surface === 'global_query'
                    ? 'Global AI query'
                    : 'Revision assistant'}
                </p>
                <p>Question: {candidate.assistant.question}</p>
                <p>Answer: {candidate.assistant.answer}</p>
                {candidate.assistant.answer_truncated && (
                  <p>Answer truncated to 16,000 characters for review.</p>
                )}
                <p>Intent: {candidate.assistant.intent}</p>
                <ol>
                  {(candidate.assistant.references ?? []).map((reference, index) => (
                    <li key={index}>
                      <Link
                        to={
                          reference.revision_id
                            ? `/items/${encodeURIComponent(reference.item_id)}/revisions/${encodeURIComponent(reference.revision_id)}`
                            : `/items/${encodeURIComponent(reference.item_id)}`
                        }
                      >
                        {reference.label}
                      </Link>
                    </li>
                  ))}
                </ol>
                <ul>
                  {candidate.assistant.tools.map((tool, index) => (
                    <li key={index}>
                      {tool.name}: {tool.status}
                    </li>
                  ))}
                </ul>
              </details>
              <details>
                <summary>Expected tool</summary>
                <pre>{JSON.stringify(candidate.expected_tool, null, 2)}</pre>
              </details>
            </>
          )}
          {candidate.origin === 'search' && (
            <>
              <details>
                <summary>Original interpretation</summary>
                <pre>{JSON.stringify(candidate.interpretation, null, 2)}</pre>
              </details>
              <details>
                <summary>Corrected interpretation</summary>
                <pre>{JSON.stringify(candidate.corrected_request, null, 2)}</pre>
              </details>
            </>
          )}
          <details>
            <summary>
              Source versions ({candidate.source_count ?? candidate.source_versions.length})
            </summary>
            {candidate.sources_truncated && (
              <p>
                Showing the first {candidate.source_versions.length} source versions. All{' '}
                {candidate.source_count} sources are checked for access and changes before review.
              </p>
            )}
            <pre>{JSON.stringify(candidate.source_versions, null, 2)}</pre>
          </details>
          <details>
            <summary>Correction source versions ({candidate.correction_versions.length})</summary>
            <pre>{JSON.stringify(candidate.correction_versions, null, 2)}</pre>
          </details>
          {candidate.review && <p>Review: {candidate.review.note}</p>}
        </>
      ) : (
        <p>Candidate content is withheld because source access or freshness cannot be verified.</p>
      )}
      {candidate.state === 'PENDING' && (
        <>
          <label>
            Review note
            <textarea
              maxLength={1000}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          <button
            className="button button--secondary"
            type="button"
            disabled={
              busy ||
              !note.trim() ||
              !candidate.evidence_available ||
              (candidate.origin === 'search'
                ? !candidate.corrected_request
                : candidate.kind === 'tool_choice'
                  ? !candidate.expected_tool
                  : ![...candidate.source_versions, ...candidate.correction_versions].some(
                      (source) => source.revision_id
                    )) ||
              !candidate.proposed_correction?.trim()
            }
            onClick={() => review('APPROVED_FOR_EVALUATION')}
          >
            Approve for evaluation
          </button>
          <button
            className="button button--secondary"
            type="button"
            disabled={busy || !note.trim()}
            onClick={() => review('REJECTED')}
          >
            Reject
          </button>
          <p>
            An independent administrator must review each candidate. Approval does not activate a
            correction.
          </p>
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </article>
  );
}

export function FeedbackPanel() {
  const [state, setState] = useState('PENDING');
  const [offset, setOffset] = useState(0);
  const [candidates, setCandidates] = useState<FeedbackCandidate[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = useCallback(async () => {
    setBusy(true);
    setError('');
    setCandidates([]);
    try {
      setCandidates(
        await api<FeedbackCandidate[]>(
          `/ai/feedback/review-queue?state=${state}&offset=${offset}&limit=25`
        )
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load feedback');
    } finally {
      setBusy(false);
    }
  }, [state, offset]);
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <section className="admin-stack">
      <AdminHeading
        title="AI feedback review"
        description="Only shared corrections appear here. Approval allows evaluation without changing engineering evidence or active AI behavior."
        loading={busy}
        refresh={load}
      />
      <div className="admin-actions">
        <label className="admin-actions">
          Review status
          <select
            value={state}
            disabled={busy}
            onChange={(event) => {
              setState(event.target.value);
              setOffset(0);
            }}
          >
            <option value="PENDING">Pending</option>
            <option value="APPROVED_FOR_EVALUATION">Approved for evaluation</option>
            <option value="REJECTED">Rejected</option>
          </select>
        </label>
      </div>
      {busy && <p role="status">Loading feedback…</p>}
      {!busy && !error && candidates.length === 0 && <p>No candidates on this page.</p>}
      {candidates.map((candidate) => (
        <CandidateReview
          key={`${candidate.id}:${candidate.version}`}
          candidate={candidate}
          onReviewed={() => void load()}
        />
      ))}
      <div className="admin-actions">
        <button
          className="button button--secondary"
          type="button"
          disabled={busy || offset === 0}
          onClick={() => setOffset(offset - 25)}
        >
          Previous
        </button>
        <button
          className="button button--secondary"
          type="button"
          disabled={busy || candidates.length < 25}
          onClick={() => setOffset(offset + 25)}
        >
          Next
        </button>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
