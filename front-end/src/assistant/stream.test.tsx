import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { AssistantLauncher, AssistantPanel } from './AssistantPanel';
import { AssistantProvider, STOPPED } from './AssistantProvider';
import { INTERRUPTED, readServerEvents } from './stream';

const answer = {
  conversation_id: 'c1',
  message_id: 'm1',
  answer: 'Two parts have holes. [T1]',
  intent: 'TOOL_ASSISTED',
  references: [],
  actions: [],
  warnings: [],
  trace_id: 't',
};

const frame = (event: string, data: unknown) =>
  `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

/** A streamed body the test feeds piece by piece; aborting the request errors it. */
function controlledStream(signal?: AbortSignal | null) {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(value) {
      controller = value;
    },
  });
  signal?.addEventListener('abort', () =>
    controller.error(new DOMException('The operation was aborted.', 'AbortError'))
  );
  const encoder = new TextEncoder();
  return {
    response: new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }),
    push: (text: string) => controller.enqueue(encoder.encode(text)),
    close: () => controller.close(),
  };
}

/** Serve the panel's release status (Preview label) apart from the fetch under test. */
function stubFetch(handler: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>) {
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) =>
    String(input).endsWith('/ai/status')
      ? Promise.resolve(new Response('{"release_stage":"preview"}', { status: 200 }))
      : handler(input, init)
  );
}

function renderPanel() {
  render(
    <MemoryRouter initialEntries={['/library']}>
      <AssistantProvider>
        <AssistantLauncher />
        <AssistantPanel />
      </AssistantProvider>
    </MemoryRouter>
  );
  fireEvent.click(screen.getByRole('button', { name: /Ask Modelryx/ }));
}

function ask(question: string) {
  fireEvent.change(screen.getByLabelText('Ask Modelryx a question'), {
    target: { value: question },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
}

describe('streamed answers (S8)', () => {
  it('reads events split across chunks and skips keep-alives', async () => {
    const encoder = new TextEncoder();
    const pieces = [': keep-alive\n\nevent: sta', 'tus\ndata: {"message":"Sea', 'rching"}\r\n\r\n'];
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const piece of pieces) controller.enqueue(encoder.encode(piece));
        controller.enqueue(encoder.encode('event: delta\ndata: {"text":"a"}'));
        controller.close();
      },
    });
    const events = [];
    for await (const event of readServerEvents(body)) events.push(event);
    expect(events).toEqual([
      { event: 'status', data: '{"message":"Searching"}' },
      { event: 'delta', data: '{"text":"a"}' },
    ]);
  });

  it('shows progress and the draft, then replaces it with the checked answer', async () => {
    let stream!: ReturnType<typeof controlledStream>;
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      stream = controlledStream(init?.signal);
      return stream.response;
    });
    stubFetch(fetchMock);
    renderPanel();
    ask('Find parts with holes');

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(String(fetchMock.mock.calls[0][0])).toMatch(
      /\/api\/v1\/ai\/assistant\/messages\/stream$/
    );
    stream.push(frame('status', { message: 'Searching parts' }));
    expect(await screen.findByText('Searching parts…')).toBeInTheDocument();
    expect(screen.getByText('Find parts with holes', { selector: 'p' })).toBeInTheDocument();

    stream.push(frame('delta', { text: 'Let me check.' }));
    expect(await screen.findByText('Let me check.')).toBeInTheDocument();
    stream.push(frame('reset', {}));
    await waitFor(() => expect(screen.queryByText('Let me check.')).not.toBeInTheDocument());

    stream.push(frame('status', { message: 'Writing the answer' }));
    stream.push(frame('delta', { text: 'Two parts ' }));
    stream.push(frame('delta', { text: 'have holes.' }));
    expect(await screen.findByText('Two parts have holes.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument();

    stream.push(frame('answer', answer));
    stream.close();
    expect(await screen.findByText('Two parts have holes. [T1]')).toBeInTheDocument();
    expect(screen.queryByText('Two parts have holes.')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop' })).not.toBeInTheDocument();
    expect(screen.getByLabelText('Ask Modelryx a question')).toHaveValue('');
  });

  it('stops an answer and keeps the question to ask again', async () => {
    let signal: AbortSignal | null | undefined;
    stubFetch(
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        signal = init?.signal;
        const stream = controlledStream(init?.signal);
        stream.push(frame('status', { message: 'Searching parts' }));
        return stream.response;
      })
    );
    renderPanel();
    ask('Find parts with holes');

    fireEvent.click(await screen.findByRole('button', { name: 'Stop' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(STOPPED);
    expect(signal?.aborted).toBe(true);
    expect(screen.queryByText('Searching parts…')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Ask Modelryx a question')).toHaveValue('Find parts with holes');
    expect(screen.getByRole('button', { name: 'Ask' })).toBeEnabled();
  });

  it('shows an error event and an interrupted stream as errors', async () => {
    const bodies = [
      frame('status', { message: 'Reading the question' }) +
        frame('error', { status: 404, detail: 'Assistant conversation not found' }),
      frame('status', { message: 'Reading the question' }),
    ];
    stubFetch(
      vi.fn(
        async () =>
          new Response(bodies.shift(), { headers: { 'Content-Type': 'text/event-stream' } })
      )
    );
    renderPanel();
    ask('Find parts with holes');
    expect(await screen.findByRole('alert')).toHaveTextContent('Assistant conversation not found');
    ask('Find parts with holes');
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(INTERRUPTED));
  });

  it('falls back to the plain endpoint on servers without streaming', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) =>
      String(input).endsWith('/stream')
        ? new Response('{"detail":"Not Found"}', { status: 404 })
        : new Response(JSON.stringify(answer), {
            status: 201,
            headers: { 'Content-Type': 'application/json' },
          })
    );
    stubFetch(fetchMock);
    renderPanel();
    ask('Find parts with holes');

    expect(await screen.findByText('Two parts have holes. [T1]')).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[1][0])).toMatch(/\/ai\/assistant\/messages$/);
  });
});
