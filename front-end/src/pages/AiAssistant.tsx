import { useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { Button } from '../components/Button';
import { useResource } from '../components/ResourceState';
import { AssistantFeedbackForm } from '../components/SearchFeedbackForm';
import './AiAssistant.css';

type Source = {
  id: string;
  item_id: string;
  revision_id: string;
  label: string;
  item_number: string;
  revision_code: string;
  title: string;
  excerpt: string;
};

type Answer = {
  answer: string;
  sources: Source[];
  warnings?: string[];
  message_id: string | null;
  conversation_id: string | null;
  feedback_available: boolean;
  retained_until: string | null;
};
type AiStatus = {
  gateway_configured: boolean;
  embeddings_configured: boolean;
  chat_status?: 'available' | 'not_configured' | 'blocked';
  embedding_status?: 'available' | 'not_configured' | 'blocked';
  indexed_revisions: number;
  pending_refresh_jobs: number;
  failed_refresh_jobs: number;
  assistant_retention_days: number;
  feedback_retention_days: number;
};

const suggestedQuestions = [
  'Find parts with holes',
  'Find parts with pockets',
  'Find parts with threads',
];

export function AiAssistant() {
  const status = useResource<AiStatus>('/ai/status');
  const [question, setQuestion] = useState('');
  const [result, setResult] = useState<Answer | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [retainForFeedback, setRetainForFeedback] = useState(false);
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const inFlight = useRef(false);
  const retentionConfigured = Boolean(
    status.data &&
    status.data.assistant_retention_days >= 1 &&
    status.data.feedback_retention_days >= 1
  );

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    if (!question.trim() || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      setResult(
        await api<Answer>('/ai/query', 'POST', {
          question: question.trim(),
          retain_for_feedback: retainForFeedback && retentionConfigured,
        })
      );
    } catch (reason) {
      setResult(null);
      setError(reason instanceof Error ? reason.message : 'Unable to answer the question');
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const deleteRetained = async () => {
    const conversationId = result?.conversation_id;
    if (!conversationId || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      await api(`/ai/assistant/conversations/${conversationId}`, 'DELETE');
      setResult((current) =>
        current?.conversation_id === conversationId
          ? {
              ...current,
              conversation_id: null,
              message_id: null,
              feedback_available: false,
              retained_until: null,
            }
          : current
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to delete the saved exchange');
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  return (
    <section className="ai-assistant">
      <h1>Ask Modelryx</h1>
      <p className="ai-intro">
        Search across revisions and open the evidence behind your answer. Use Ask Modelryx in a
        revision workspace for questions about that revision.
      </p>
      {status.data && (
        <p className="ai-index-status" role="status">
          {status.data.indexed_revisions} indexed revisions ·{' '}
          {status.data.gateway_configured
            ? 'AI explanation available'
            : status.data.chat_status === 'blocked'
              ? 'AI explanation disabled by deployment policy'
              : 'Deterministic results available'}
          {status.data.embedding_status === 'blocked' && ' · Semantic retrieval disabled'}
        </p>
      )}
      {status.error && (
        <p className="ai-index-status" role="status">
          Index status unavailable. You can still try a question.
        </p>
      )}
      {status.data &&
        (status.data.pending_refresh_jobs > 0 || status.data.failed_refresh_jobs > 0) && (
          <p role="status">
            Search coverage may be incomplete: {status.data.pending_refresh_jobs} updates pending
            and {status.data.failed_refresh_jobs} updates need attention.
          </p>
        )}
      <form className="ai-question-form" onSubmit={ask}>
        <label htmlFor="ai-question">Question</label>
        <textarea
          id="ai-question"
          ref={questionRef}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="Find parts with holes"
          rows={4}
          maxLength={4000}
        />
        <div className="ai-suggestions" role="group" aria-label="Suggested questions">
          {suggestedQuestions.map((suggestion) => (
            <Button
              key={suggestion}
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => {
                setQuestion(suggestion);
                questionRef.current?.focus();
              }}
            >
              {suggestion}
            </Button>
          ))}
        </div>
        {retentionConfigured && status.data && (
          <div>
            <label className="ai-retain-choice">
              <input
                type="checkbox"
                checked={retainForFeedback}
                disabled={busy}
                onChange={(event) => setRetainForFeedback(event.target.checked)}
              />
              Save privately so I can submit feedback
            </label>
            <p className="ai-retention-policy">
              The question, answer, and evidence references expire after{' '}
              {status.data.assistant_retention_days} days of inactivity. Feedback expires after{' '}
              {status.data.feedback_retention_days} days.
            </p>
          </div>
        )}
        <Button disabled={busy || !question.trim()} type="submit">
          {busy ? 'Searching…' : 'Ask Modelryx'}
        </Button>
      </form>
      {busy && <p role="status">Working with Modelryx data…</p>}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <div className="ai-result">
          <h2>Answer</h2>
          <p className="ai-answer">{result.answer}</p>
          {result.warnings?.map((warning) => (
            <p key={warning} role="status">
              {warning}
            </p>
          ))}
          {result.feedback_available && result.message_id && (
            <AssistantFeedbackForm key={result.message_id} messageId={result.message_id} />
          )}
          {result.conversation_id && (
            <div>
              {result.retained_until && (
                <p>
                  Saved privately. Current expiry:{' '}
                  {new Date(result.retained_until).toLocaleString()}.
                </p>
              )}
              <Button type="button" disabled={busy} onClick={() => void deleteRetained()}>
                Delete saved exchange and feedback
              </Button>
            </div>
          )}
          <h3>Evidence</h3>
          <ol className="ai-sources">
            {result.sources.map((source) => (
              <li key={source.id}>
                <div>
                  <strong>[{source.label}]</strong>{' '}
                  <Link
                    to={`/items/${encodeURIComponent(source.item_id)}/revisions/${encodeURIComponent(source.revision_id)}`}
                  >
                    {source.item_number}, revision {source.revision_code}
                  </Link>{' '}
                  — {source.title}
                </div>
                <p>{source.excerpt}</p>
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  );
}
