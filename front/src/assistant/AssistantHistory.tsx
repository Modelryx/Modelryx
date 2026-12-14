import { useCallback, useEffect, useState } from 'react';
import { api, type AssistantConversationSummary } from '../api';
import { useAssistant } from './AssistantProvider';

/** The signed-in user's recent conversations: reopen or delete one. */
export function AssistantHistory() {
  const { conversationId, busy, openConversation, deleteConversation } = useAssistant();
  const [rows, setRows] = useState<AssistantConversationSummary[]>();
  const [error, setError] = useState('');
  const load = useCallback(() => {
    let active = true;
    setError('');
    api<AssistantConversationSummary[]>('/ai/assistant/conversations?limit=50')
      .then((result) => {
        if (active) setRows(result);
      })
      .catch((reason: unknown) => {
        if (active)
          setError(reason instanceof Error ? reason.message : 'Unable to load conversations');
      });
    return () => {
      active = false;
    };
  }, []);
  useEffect(load, [load]);
  return (
    <div className="assistant-body" aria-label="Conversation history">
      <p className="assistant-history-retention">
        Conversations are private to you and expire after a period without new questions.
      </p>
      {!rows && !error && (
        <p role="status" className="assistant-progress">
          Loading conversations…
        </p>
      )}
      {error && (
        <p role="alert" className="assistant-error">
          {error}
        </p>
      )}
      {rows?.length === 0 && <p className="assistant-empty">No saved conversations yet.</p>}
      {rows && rows.length > 0 && (
        <ul className="assistant-history">
          {rows.map((row) => {
            const title = row.preview ?? 'Conversation with withheld sources';
            return (
              <li key={row.id} aria-current={row.id === conversationId ? 'true' : undefined}>
                <button
                  type="button"
                  className="assistant-history-open"
                  disabled={busy}
                  onClick={() => void openConversation(row.id)}
                >
                  <strong>{title}</strong>
                  <span>Last question {new Date(row.updated_at).toLocaleString()}</span>
                </button>
                <button
                  type="button"
                  className="assistant-history-delete"
                  aria-label={`Delete conversation: ${title}`}
                  disabled={busy}
                  onClick={() =>
                    void deleteConversation(row.id).then(() =>
                      setRows((current) => current?.filter((entry) => entry.id !== row.id))
                    )
                  }
                >
                  Delete
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
