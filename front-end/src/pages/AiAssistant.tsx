import { AssistantConversation } from '../assistant/AssistantConversation';
import { AssistantHistory } from '../assistant/AssistantHistory';
import { AssistantToolbar } from '../assistant/AssistantPanel';
import { useAssistant } from '../assistant/AssistantProvider';
import { useResource } from '../components/ResourceState';
import '../assistant/Assistant.css';
import './AiAssistant.css';

type AiStatus = {
  gateway_configured: boolean;
  chat_status?: 'available' | 'not_configured' | 'blocked';
  embedding_status?: 'available' | 'not_configured' | 'blocked';
  indexed_revisions: number;
  pending_refresh_jobs: number;
  failed_refresh_jobs: number;
  assistant_retention_days: number;
};

/**
 * Full-size Ask Modelryx. It is the same conversation as the drawer on every other page, so a
 * question asked here continues there and the other way round.
 */
export function AiAssistant() {
  const status = useResource<AiStatus>('/ai/status');
  const { view } = useAssistant();
  return (
    <section className="ai-assistant">
      <h1>Ask Modelryx</h1>
      <p className="ai-intro">
        Search parts, check which assemblies use a part number, and ask about indexed revisions. The
        same assistant is on every page through the Ask Modelryx button, where it also knows the
        item you have open.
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
          {' · '}Conversations expire after {status.data.assistant_retention_days} days without a
          new question
        </p>
      )}
      {status.data &&
        (status.data.pending_refresh_jobs > 0 || status.data.failed_refresh_jobs > 0) && (
          <p role="status">
            Search coverage may be incomplete: {status.data.pending_refresh_jobs} updates pending
            and {status.data.failed_refresh_jobs} updates need attention.
          </p>
        )}
      <div className="assistant-page">
        <header className="assistant-header">
          <div>
            <strong>Conversation</strong>
            <span>All authorized Modelryx data</span>
          </div>
          <AssistantToolbar />
        </header>
        {view === 'history' ? <AssistantHistory /> : <AssistantConversation autoFocus />}
      </div>
    </section>
  );
}
