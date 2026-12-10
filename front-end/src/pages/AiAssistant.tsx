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

type AssemblyScope = 'current' | 'released';

type ImpactRevision = Pick<Source, 'item_id' | 'revision_id' | 'item_number' | 'revision_code'>;

type ImpactMatch = ImpactRevision & {
  search_evidence_id: string;
  usage: {
    evidence_id: string;
    depth: number;
    partial: boolean;
    assembly_revision_count: number;
    assemblies: (ImpactRevision & { direct: boolean; total_quantity: number })[];
  } | null;
};

type Answer = {
  answer: string;
  sources: Source[];
  warnings?: string[];
  message_id: string | null;
  conversation_id: string | null;
  feedback_available: boolean;
  retained_until: string | null;
  assembly_scope?: AssemblyScope | null;
  assembly_impact_matches?: ImpactMatch[] | null;
};
type AiStatus = {
  gateway_configured: boolean;
  embeddings_configured: boolean;
  assembly_impact_available?: boolean;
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
  'Find parts with threads',
  'Find parts with pockets',
  'Which parts are made of stainless steel?',
  'Find aluminum housings',
  'Find bearings',
];
const assemblyQuestions = ['Find aluminum parts heavier than 2 kg', 'Find stainless steel parts'];

function RevisionLink({ revision }: { revision: ImpactRevision }) {
  return (
    <Link
      to={`/items/${encodeURIComponent(revision.item_id)}/revisions/${encodeURIComponent(revision.revision_id)}`}
    >
      {revision.item_number}, revision {revision.revision_code}
    </Link>
  );
}

function AssemblyImpactResults({ matches }: { matches: ImpactMatch[] }) {
  return (
    <ul className="ai-impact-matches" aria-label="Assembly usage by revision" role="list">
      {matches.map((match) => {
        const usage = match.usage;
        return (
          <li className="ai-impact-match" key={match.revision_id}>
            <h3>
              <RevisionLink revision={match} />
              <span>[{usage?.evidence_id ?? match.search_evidence_id}]</span>
            </h3>
            {!usage ? (
              <p>Assembly usage unchecked</p>
            ) : (
              <>
                <p>
                  {usage.assembly_revision_count > 0
                    ? `${usage.assembly_revision_count} assembly revision${usage.assembly_revision_count === 1 ? '' : 's'} found`
                    : usage.partial
                      ? 'No use confirmed'
                      : 'No recorded use found'}
                  {' · '}Checked through depth {usage.depth}
                  {usage.partial && ' · Partial coverage'}
                </p>
                {usage.assemblies.length < usage.assembly_revision_count && (
                  <p>
                    Showing {usage.assemblies.length} of {usage.assembly_revision_count} found
                  </p>
                )}
                {usage.assemblies.length > 0 && (
                  <ul className="ai-impact-assemblies" aria-label="Assembly revisions" role="list">
                    {usage.assemblies.map((assembly) => (
                      <li key={assembly.revision_id}>
                        <RevisionLink revision={assembly} />
                        <span>
                          {assembly.direct ? 'Includes direct use' : 'Indirect use'} · Recorded
                          quantity {assembly.total_quantity}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function AiAssistant() {
  const status = useResource<AiStatus>('/ai/status');
  const [question, setQuestion] = useState('');
  const [partNumber, setPartNumber] = useState('');
  const [result, setResult] = useState<Answer | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [retainForFeedback, setRetainForFeedback] = useState(false);
  const [assemblyScope, setAssemblyScope] = useState<AssemblyScope | null>(null);
  const [assemblyLookup, setAssemblyLookup] = useState<'description' | 'part_number'>(
    'description'
  );
  const questionRef = useRef<HTMLTextAreaElement>(null);
  const inFlight = useRef(false);
  const assemblyByNumber =
    Boolean(assemblyScope) &&
    (assemblyLookup === 'part_number' || !status.data?.assembly_impact_available);
  const prompt = (assemblyByNumber ? partNumber : question).trim();
  const retentionConfigured = Boolean(
    status.data &&
    status.data.assistant_retention_days >= 1 &&
    status.data.feedback_retention_days >= 1
  );

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    if (!prompt || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      setResult(
        await api<Answer>('/ai/query', 'POST', {
          question: prompt,
          retain_for_feedback: retainForFeedback && retentionConfigured,
          ...(assemblyScope ? { assembly_scope: assemblyScope } : {}),
          ...(assemblyByNumber ? { assembly_lookup: 'part_number' } : {}),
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
        <div className="ai-query-modes" role="group" aria-label="Search mode">
          <Button
            type="button"
            variant={assemblyScope ? 'secondary' : 'primary'}
            aria-pressed={!assemblyScope}
            disabled={busy}
            onClick={() => setAssemblyScope(null)}
          >
            Ask a question
          </Button>
          <Button
            type="button"
            variant={assemblyScope ? 'primary' : 'secondary'}
            aria-pressed={Boolean(assemblyScope)}
            disabled={busy}
            onClick={() => setAssemblyScope((scope) => scope ?? 'current')}
          >
            Check assembly impact
          </Button>
        </div>
        {assemblyScope && (
          <div className="ai-assembly-options">
            <label>
              Assemblies to check
              <select
                value={assemblyScope}
                disabled={busy}
                onChange={(event) =>
                  setAssemblyScope(event.target.value === 'released' ? 'released' : 'current')
                }
              >
                <option value="current">Current assemblies</option>
                <option value="released">Released assemblies</option>
              </select>
            </label>
            {status.data?.assembly_impact_available && (
              <label>
                Find by
                <select
                  value={assemblyLookup}
                  disabled={busy}
                  onChange={(event) =>
                    setAssemblyLookup(
                      event.target.value === 'part_number' ? 'part_number' : 'description'
                    )
                  }
                >
                  <option value="description">Description</option>
                  <option value="part_number">Exact part number</option>
                </select>
              </label>
            )}
          </div>
        )}
        {assemblyByNumber ? (
          <>
            <label htmlFor="ai-impact-part-number">Part number</label>
            <input
              id="ai-impact-part-number"
              type="text"
              value={partNumber}
              disabled={busy}
              onChange={(event) => setPartNumber(event.target.value)}
              placeholder="Enter the exact part number"
              maxLength={100}
              autoComplete="off"
              spellCheck={false}
            />
          </>
        ) : (
          <>
            <label htmlFor="ai-question">{assemblyScope ? 'Parts to find' : 'Question'}</label>
            <textarea
              id="ai-question"
              ref={questionRef}
              value={question}
              disabled={busy}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder={assemblyScope ? 'Describe the parts to find' : 'Find parts with holes'}
              rows={4}
              maxLength={4000}
            />
            <div className="ai-suggestions" role="group" aria-label="Suggested questions">
              {(assemblyScope ? assemblyQuestions : suggestedQuestions).map((suggestion) => (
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
          </>
        )}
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
        <Button disabled={busy || !prompt} type="submit">
          {busy ? 'Searching…' : assemblyScope ? 'Check usage' : 'Ask Modelryx'}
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
          <h2>
            {result.assembly_scope === 'released'
              ? 'Released assembly impact'
              : result.assembly_scope === 'current'
                ? 'Current assembly impact'
                : 'Answer'}
          </h2>
          {result.assembly_impact_matches?.length ? (
            <AssemblyImpactResults matches={result.assembly_impact_matches} />
          ) : (
            <p className="ai-answer">{result.answer}</p>
          )}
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
          {!result.assembly_impact_matches?.length && result.sources.length > 0 && (
            <>
              <h3>Evidence</h3>
              <ol className="ai-sources">
                {result.sources.map((source) => (
                  <li key={`${source.label}:${source.id}`}>
                    <div>
                      <strong>[{source.label}]</strong> <RevisionLink revision={source} /> —{' '}
                      {source.title}
                    </div>
                    {source.excerpt && <p>{source.excerpt}</p>}
                  </li>
                ))}
              </ol>
            </>
          )}
        </div>
      )}
    </section>
  );
}
