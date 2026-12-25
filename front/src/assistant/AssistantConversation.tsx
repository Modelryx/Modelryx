import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { Download } from 'lucide-react';
import type {
  AssemblyImpactRevision,
  AssistantAction,
  AssistantAssemblyImpact,
  AssistantExportAction,
  AssistantMessageResponse,
  AssistantReference,
  AssistantSource,
} from '../api';
import { Button } from '../components/Button';
import { useRequest } from '../components/useRequest';
import { CONTENTS, downloadBom } from '../pages/bomExport';
import { ActionProposalCard } from './ActionProposalCard';
import { AssistantFeedbackForm } from '../components/SearchFeedbackForm';
import {
  GLOBAL_STARTERS,
  WITHHELD_INTENT,
  useAssistant,
  type AssistantExchange,
} from './AssistantProvider';
import { ViewerStepStatus } from './ViewerStepStatus';

function revisionPath(itemId: string, revisionId: string) {
  return `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(revisionId)}`;
}

function referencePath(
  response: AssistantMessageResponse,
  reference: AssistantReference
): string | null {
  const exact = response.actions.find(
    (action): action is Extract<AssistantAction, { type: 'OPEN_REVISION' }> =>
      action.type === 'OPEN_REVISION' &&
      action.item_id === reference.item_id &&
      action.revision_id === reference.revision_id
  );
  if (exact?.revision_id) return revisionPath(exact.item_id, exact.revision_id);
  const item = response.actions.find(
    (action): action is Extract<AssistantAction, { type: 'OPEN_ITEM' }> =>
      action.type === 'OPEN_ITEM' && action.item_id === reference.item_id
  );
  return item ? `/items/${encodeURIComponent(item.item_id)}` : null;
}

function RevisionLink({ revision }: { revision: AssemblyImpactRevision }) {
  return (
    <Link to={revisionPath(revision.item_id, revision.revision_id)}>
      {revision.item_number}, revision {revision.revision_code}
    </Link>
  );
}

/** Usage per searched revision, for "Which assemblies use ...?" asked with no part open. */
export function AssemblyImpactResults({ impact }: { impact: AssistantAssemblyImpact }) {
  return (
    <ul
      className="assistant-impact-matches"
      aria-label={`${impact.scope === 'released' ? 'Released' : 'Current'} assembly usage`}
      role="list"
    >
      {impact.matches.map((match) => {
        const usage = match.usage;
        return (
          <li className="assistant-impact-match" key={match.revision_id}>
            <h4>
              <RevisionLink revision={match} />
              <span>[{usage?.evidence_id ?? match.search_evidence_id}]</span>
            </h4>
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
                  <ul
                    className="assistant-impact-assemblies"
                    aria-label="Assembly revisions"
                    role="list"
                  >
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

const SOURCE_TYPE_LABELS: Record<string, string> = {
  PROCEDURE: 'Procedure',
  STANDARD: 'Standard',
  KNOWN_ISSUE: 'Known issue',
  BEST_PRACTICE: 'Best practice',
  CHANGE_REQUEST: 'Change request',
  CHANGE_NOTICE: 'Change notice',
  ENGINEERING_DOCUMENT: 'Engineering document',
  SPECIFICATION: 'Specification',
  ITEM_REVISION: 'Revision record',
  ASSEMBLY: 'Assembly record',
};

export function sourceTypeLabel(type: string): string {
  return (
    SOURCE_TYPE_LABELS[type] ?? type.charAt(0) + type.slice(1).toLowerCase().replaceAll('_', ' ')
  );
}

/** Knowledge passages behind an answer, with the evidence ID the answer cites them by. */
function KnowledgeSources({ sources }: { sources: AssistantSource[] }) {
  return (
    <ul className="assistant-sources" aria-label="Knowledge sources">
      {sources.map((source) => (
        <li key={source.chunk_id} className="assistant-reference is-static">
          <div>
            {source.evidence_id ? `[${source.evidence_id}] ` : ''}
            {source.title}
            {source.section ? `, ${source.section}` : ''}
            {source.page ? `, page ${source.page}` : ''}
          </div>
          <span>
            {sourceTypeLabel(source.source_type)}
            {source.lifecycle_state?.toUpperCase() === 'DRAFT' ? ' (draft)' : ''}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Saves the file that the user asked for. */
function ExportButton({ action }: { action: AssistantExportAction }) {
  const { busy, error, run } = useRequest();
  const contents = CONTENTS.find((choice) => choice.value === action.contents)!.label.toLowerCase();
  return (
    <div className="assistant-export">
      <Button
        variant="secondary"
        className="button-link"
        disabled={busy}
        onClick={() =>
          void run(() =>
            downloadBom({
              path: revisionPath(action.item_id, action.revision_id),
              itemNumber: action.item_number,
              revisionCode: action.revision_code,
              contents: action.contents,
              format: action.format,
            })
          )
        }
      >
        <Download size={15} />
        {busy ? 'Exporting…' : `Export ${contents} (${action.format === 'csv' ? 'CSV' : 'Excel'})`}
      </Button>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </div>
  );
}

function Answer({
  exchange,
  busy,
  onAsk,
}: {
  exchange: AssistantExchange;
  busy: boolean;
  onAsk: (question: string) => void;
}) {
  const { response } = exchange;
  const impact = response.assembly_impact;
  const showImpact = Boolean(impact && impact.matches.length > 0);
  return (
    <article className="assistant-answer">
      <span>Modelryx</span>
      {response.follow_up && <p className="assistant-follow-up">{response.follow_up}</p>}
      <p>{response.answer}</p>
      <ViewerStepStatus id={response.message_id} />
      {response.actions
        .filter((action): action is AssistantExportAction => action.type === 'EXPORT_BOM')
        .map((action) => (
          <ExportButton key={`${action.revision_id}-${action.contents}`} action={action} />
        ))}
      {showImpact && impact && <AssemblyImpactResults impact={impact} />}
      {!showImpact &&
        response.references.map((reference, index) => {
          const path = referencePath(response, reference);
          return path ? (
            <Link key={`${exchange.id}-${index}`} className="assistant-reference" to={path}>
              {reference.label}
              <span>Open →</span>
            </Link>
          ) : (
            <div key={`${exchange.id}-${index}`} className="assistant-reference is-static">
              {reference.label}
            </div>
          );
        })}
      {(response.sources?.length ?? 0) > 0 && <KnowledgeSources sources={response.sources ?? []} />}
      {response.proposals?.map((proposal) => (
        <ActionProposalCard key={proposal.id} proposal={proposal} />
      ))}
      {response.actions
        .filter(
          (action): action is Extract<AssistantAction, { type: 'OPEN_COMPARISON' }> =>
            action.type === 'OPEN_COMPARISON'
        )
        .map((action) => (
          <Link
            key={action.comparison_id}
            className="assistant-reference"
            to={`/items/${encodeURIComponent(action.item_id)}/compare?${new URLSearchParams({ comparison: action.comparison_id })}`}
          >
            Open saved revision comparison<span>Open →</span>
          </Link>
        ))}
      {(response.suggestions?.length ?? 0) > 0 && (
        <div className="assistant-suggestions is-inline" role="group" aria-label="Try asking">
          {response.suggestions?.map((suggestion) => (
            <button
              type="button"
              key={suggestion}
              disabled={busy}
              onClick={() => onAsk(suggestion)}
            >
              {suggestion}
            </button>
          ))}
        </div>
      )}
      {response.warnings.map((warning, index) => (
        <p className="assistant-warning" key={`${exchange.id}-warning-${index}`}>
          {warning}
        </p>
      ))}
      {response.intent !== WITHHELD_INTENT && (
        <AssistantFeedbackForm messageId={response.message_id} />
      )}
    </article>
  );
}

/** The conversation itself: answers, starter questions and the question box. */
export function AssistantConversation({ autoFocus = false }: { autoFocus?: boolean }) {
  const { page, exchanges, busy, error, draft, send, stop } = useAssistant();
  const [question, setQuestion] = useState('');
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (autoFocus) inputRef.current?.focus();
  }, [autoFocus]);
  useEffect(() => {
    const body = bodyRef.current;
    if (body) body.scrollTop = body.scrollHeight;
  }, [exchanges, busy, error, draft]);
  const starters = page?.starters ?? GLOBAL_STARTERS;
  const ask = (message: string) => {
    void send(message).then((sent) => {
      if (sent) setQuestion((current) => (current === message ? '' : current));
    });
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    ask(question);
  };
  return (
    <>
      <div className="assistant-body" ref={bodyRef} role="log" aria-label="Questions and answers">
        {page?.notice && <p className="assistant-notice">{page.notice}</p>}
        {exchanges.length === 0 && (
          <p className="assistant-empty">
            {page
              ? 'Ask about what is open here, or about anything else in Modelryx. Answers use authorized Modelryx data.'
              : 'Search parts, check where a part number is used, or ask about indexed revisions. Open an item to ask about it. Answers use authorized Modelryx data.'}
          </p>
        )}
        {exchanges.map((exchange) => (
          <div className="assistant-exchange" key={exchange.id}>
            {exchange.question && (
              <div className="assistant-question">
                <span>You</span>
                <p>{exchange.question}</p>
              </div>
            )}
            <Answer exchange={exchange} busy={busy} onAsk={ask} />
          </div>
        ))}
        {draft ? (
          <div className="assistant-exchange">
            <div className="assistant-question">
              <span>You</span>
              <p>{draft.question}</p>
            </div>
            <article className="assistant-answer is-draft" aria-busy="true">
              <span>Modelryx</span>
              <p role="status" className="assistant-progress">
                {draft.status}…
              </p>
              {draft.text && <p className="assistant-draft">{draft.text}</p>}
            </article>
          </div>
        ) : (
          busy && (
            <p role="status" className="assistant-progress">
              Checking Modelryx data…
            </p>
          )
        )}
        {error && (
          <p role="alert" className="assistant-error">
            {error}
          </p>
        )}
      </div>
      {exchanges.length === 0 && !question.trim() && (
        <div className="assistant-suggestions" aria-label="Suggested questions">
          {starters.map((starter) => (
            <button type="button" key={starter} disabled={busy} onClick={() => ask(starter)}>
              {starter}
            </button>
          ))}
        </div>
      )}
      <form className="assistant-form" onSubmit={submit}>
        <label htmlFor="assistant-question">Ask Modelryx a question</label>
        <textarea
          id="assistant-question"
          ref={inputRef}
          value={question}
          rows={3}
          maxLength={4000}
          disabled={busy}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder={page ? 'What changed from the previous revision?' : 'Find parts with holes'}
        />
        <div>
          <small>Read-only answers · Check linked evidence before engineering decisions.</small>
          {draft ? (
            <Button type="button" variant="secondary" onClick={stop}>
              Stop
            </Button>
          ) : (
            <Button type="submit" disabled={busy || !question.trim()}>
              {busy ? 'Working…' : 'Ask'}
            </Button>
          )}
        </div>
      </form>
    </>
  );
}
