import { api, type AssistantMessageResponse, type AssistantRequestContext } from '../api';
import { authorizedFetch, requireSignIn } from '../auth-session';
import { serverApiUrl } from '../workflow-api';

export type AssistantQuestion = {
  conversation_id: string | null;
  message: string;
  context: AssistantRequestContext;
};

export type StreamHandlers = {
  /** What the assistant is doing now, for example "Searching parts". */
  onStatus?: (message: string) => void;
  /** More draft answer text. The final answer replaces the draft. */
  onDelta?: (text: string) => void;
  /** Drop the draft: the model went on to look up more data. */
  onReset?: () => void;
};

/** Thrown when the stream ends without an answer (network drop, server restart). */
export const INTERRUPTED = 'The answer was interrupted. Ask the question again.';

type ServerEvent = { event: string; data: string };

/** Split a text/event-stream body into events. Comment lines (keep-alives) are skipped. */
export async function* readServerEvents(
  body: ReadableStream<Uint8Array>
): AsyncGenerator<ServerEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let event = '';
  let data: string[] = [];
  const flush = (line: string): ServerEvent | null => {
    if (line === '') {
      const complete = data.length ? { event: event || 'message', data: data.join('\n') } : null;
      event = '';
      data = [];
      return complete;
    }
    if (line.startsWith(':')) return null;
    const colon = line.indexOf(':');
    const field = colon < 0 ? line : line.slice(0, colon);
    const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '');
    if (field === 'event') event = value;
    else if (field === 'data') data.push(value);
    return null;
  };
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split(/\r\n|\r|\n/);
      buffer = done ? '' : (lines.pop() ?? '');
      for (const line of lines) {
        const complete = flush(line);
        if (complete) yield complete;
      }
      if (done) {
        const complete = flush('');
        if (complete) yield complete;
        return;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

/**
 * Ask Modelryx and follow the answer as it is worked out (S8). Falls back to the plain
 * endpoint on servers without streaming. Abort the signal to stop: the server then saves
 * nothing for this question.
 */
export async function askAssistant(
  question: AssistantQuestion,
  handlers: StreamHandlers = {},
  signal?: AbortSignal
): Promise<AssistantMessageResponse> {
  const response = await authorizedFetch(serverApiUrl('/ai/assistant/messages/stream'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(question),
    signal,
  });
  if (response.status === 404 || response.status === 405) {
    // An older server: same question, one response.
    return api<AssistantMessageResponse>('/ai/assistant/messages', 'POST', question);
  }
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) requireSignIn();
    throw new Error(
      typeof result.detail === 'string' ? result.detail : `Request failed (${response.status})`
    );
  }
  const type = response.headers.get('Content-Type') ?? '';
  if (!type.startsWith('text/event-stream') || !response.body) {
    return (await response.json()) as AssistantMessageResponse;
  }
  for await (const { event, data } of readServerEvents(response.body)) {
    const payload = JSON.parse(data) as Record<string, unknown>;
    if (event === 'status' && typeof payload.message === 'string') {
      handlers.onStatus?.(payload.message);
    } else if (event === 'delta' && typeof payload.text === 'string') {
      handlers.onDelta?.(payload.text);
    } else if (event === 'reset') {
      handlers.onReset?.();
    } else if (event === 'answer') {
      return payload as unknown as AssistantMessageResponse;
    } else if (event === 'error') {
      if (payload.status === 401) requireSignIn();
      throw new Error(
        typeof payload.detail === 'string' ? payload.detail : 'Unable to ask Modelryx'
      );
    }
  }
  throw new Error(INTERRUPTED);
}
