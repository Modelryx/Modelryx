import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { AssistantViewerCommand } from '../api';
import { AiAssistant } from '../pages/AiAssistant';
import { AssistantLauncher, AssistantPanel } from './AssistantPanel';
import { AssistantProvider, useAssistantPage, type AssistantPage } from './AssistantProvider';
import { itemAssistantPage, revisionAssistantPage } from './pages';

const answer = (overrides: Record<string, unknown> = {}) => ({
  conversation_id: 'c1',
  message_id: crypto.randomUUID(),
  answer: '',
  intent: 'ITEM_SUMMARY',
  references: [],
  actions: [],
  warnings: [],
  trace_id: 't',
  ...overrides,
});

type Route = { method?: string; path: RegExp; status?: number; body?: unknown };

/** A server-sent event stream with the given events. */
function eventStream(events: [string, unknown][]) {
  const text = events
    .map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
    .join('');
  return new Response(text, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
}

/**
 * Answer each request from the first route whose method and path match. A route for
 * POST .../assistant/messages also answers the streaming endpoint, as a status event and the
 * answer (or an error event), unless a route matches .../messages/stream itself.
 */
function routeFetch(routes: Route[]) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const find = (target: string) =>
      routes.find((entry) => (entry.method ?? 'GET') === method && entry.path.test(target));
    let route = find(url);
    if (!route && url.endsWith('/assistant/messages/stream')) {
      route = find(url.replace(/\/stream$/, ''));
      if (route) {
        const status = route.status ?? 200;
        return eventStream([
          ['status', { message: 'Reading the question' }],
          status < 400
            ? ['answer', route.body]
            : ['error', { status, detail: (route.body as { detail?: string })?.detail }],
        ]);
      }
    }
    if (!route) return new Response('{}', { status: 404 });
    return new Response(route.body === undefined ? null : JSON.stringify(route.body), {
      status: route.status ?? 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function sentBodies(fetchMock: ReturnType<typeof routeFetch>) {
  return fetchMock.mock.calls
    .filter(([, init]) => init?.method === 'POST')
    .map(([, init]) => JSON.parse(String(init?.body)));
}

function Page({ page }: { page: AssistantPage | null }) {
  useAssistantPage(page);
  return null;
}

function renderPanel(page: AssistantPage | null, path = '/library') {
  render(
    <MemoryRouter initialEntries={[path]}>
      <AssistantProvider>
        <Page page={page} />
        <AssistantLauncher />
        <AssistantPanel />
      </AssistantProvider>
    </MemoryRouter>
  );
  fireEvent.click(screen.getByRole('button', { name: /Ask Modelryx/ }));
}

const revisionPage = (overrides: Partial<Parameters<typeof revisionAssistantPage>[0]> = {}) =>
  revisionAssistantPage({
    itemId: 'i1',
    revisionId: 'r1',
    revisionCode: 'A',
    itemNumber: 'P-100',
    isAssembly: false,
    onViewerAction: vi.fn(),
    ...overrides,
  });

function ask(question: string) {
  fireEvent.change(screen.getByLabelText('Ask Modelryx a question'), {
    target: { value: question },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
}

describe('Ask Modelryx panel', () => {
  it('offers starter questions for the open revision', () => {
    routeFetch([]);
    renderPanel(revisionPage());
    expect(screen.getByText('P-100 · Revision A · Current content')).toBeInTheDocument();
    const starters = within(screen.getByLabelText('Suggested questions'));
    for (const question of [
      'Find similar parts',
      'Check the latest validation result',
      'Which released assemblies use this revision?',
    ]) {
      expect(starters.getByRole('button', { name: question })).toBeInTheDocument();
    }
  });

  it('saves a BOM when its button is clicked, and says why when it cannot', async () => {
    const button = {
      type: 'EXPORT_BOM',
      item_id: 'i1',
      revision_id: 'r1',
      item_number: 'ASM-1',
      revision_code: 'A',
      contents: 'structure',
      format: 'csv',
    };
    const fetchMock = routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({ answer: 'Ready to export.', intent: 'EXPORT_REQUEST', actions: [button] }),
      },
      { path: /bom\/export/, status: 403, body: { detail: 'Not authorized' } },
    ]);
    const exports = () => fetchMock.mock.calls.filter(([url]) => /bom\/export/.test(String(url)));
    localStorage.setItem('modelryx-server', 'https://api.example');
    renderPanel(revisionPage({ isAssembly: true }));
    ask('Export the structure as CSV');
    const save = await screen.findByRole('button', { name: 'Export structure (CSV)' });
    expect(exports()).toHaveLength(0);
    fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent('Not authorized');
    expect(String(exports()[0][0])).toBe(
      'https://api.example/api/v1/items/i1/revisions/r1/bom/export?contents=structure&format=csv'
    );
    expect(save).toBeEnabled();
  });

  it('works on pages with no item open and sends only the page name', async () => {
    const fetchMock = routeFetch([
      { method: 'POST', path: /assistant\/messages$/, status: 201, body: answer() },
    ]);
    renderPanel(null, '/library');
    expect(screen.getByText('All authorized Modelryx data')).toBeInTheDocument();
    const starters = within(screen.getByLabelText('Suggested questions'));
    fireEvent.click(starters.getByRole('button', { name: 'Find parts with holes' }));
    await waitFor(() => expect(sentBodies(fetchMock)).toHaveLength(1));
    expect(sentBodies(fetchMock)[0]).toEqual({
      conversation_id: null,
      message: 'Find parts with holes',
      context: { workspace: { page: 'library' } },
    });
  });

  it('shows guidance suggestions and asks one in the same conversation', async () => {
    const fetchMock = routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({
          intent: 'GUIDANCE',
          answer: "I can't answer that question yet in this workspace.",
          suggestions: ['Which current assemblies use this revision?', 'Show revision history'],
        }),
      },
    ]);
    renderPanel(revisionPage());
    ask('What are the parent assemblies?');
    const group = await screen.findByRole('group', { name: 'Try asking' });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    fireEvent.click(within(group).getByRole('button', { name: 'Show revision history' }));
    await waitFor(() => expect(sentBodies(fetchMock)).toHaveLength(2));
    const [first, second] = sentBodies(fetchMock);
    expect(first.context).toEqual({
      workspace: { page: 'item-revision' },
      item: { item_id: 'i1', revision_id: 'r1' },
      // The page has a 3D view, on another tab.
      view: { open: false },
    });
    expect(second.message).toBe('Show revision history');
    expect(second.conversation_id).toBe('c1');
  });

  it('answers on historical versions from current content, without viewer commands', async () => {
    const fetchMock = routeFetch([
      { method: 'POST', path: /assistant\/messages$/, status: 201, body: answer() },
    ]);
    renderPanel(
      revisionPage({ isAssembly: true, selectedOccurrenceId: 'o1', historicalVersion: 2 })
    );
    expect(screen.getByText(/You are viewing historical version 2/)).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Highlight modified components' })
    ).not.toBeInTheDocument();
    ask('How many holes are in this assembly?');
    await waitFor(() => expect(sentBodies(fetchMock)).toHaveLength(1));
    expect(sentBodies(fetchMock)[0].context).toEqual({
      workspace: { page: 'item-revision' },
      item: { item_id: 'i1', revision_id: 'r1' },
      assembly: { item_id: 'i1', revision_id: 'r1' },
    });
  });

  it('says how a follow-up was read and keeps it in the same conversation', async () => {
    const fetchMock = routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({
          intent: 'ITEM_METADATA',
          answer: 'Revision A of P-100 uses carbon steel.',
          follow_up: 'Follow-up: your previous question for P-100, revision A.',
        }),
      },
    ]);
    renderPanel(revisionPage());
    ask('What material is this part made of?');
    await screen.findAllByText('Revision A of P-100 uses carbon steel.');
    ask('What about rev A?');
    await waitFor(() => expect(sentBodies(fetchMock)).toHaveLength(2));
    expect(sentBodies(fetchMock)[1].conversation_id).toBe('c1');
    expect(
      screen.getAllByText('Follow-up: your previous question for P-100, revision A.')
    ).toHaveLength(2);
  });

  it('lists the knowledge passages an answer cites', async () => {
    routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({
          intent: 'TOOL_ASSISTED',
          answer: 'Torque M6 fasteners to 10 Nm [T1].',
          sources: [
            {
              evidence_id: 'T1',
              source_id: 's1',
              chunk_id: 'k1',
              source_type: 'PROCEDURE',
              title: 'Fastener torque procedure',
              section: 'Metric bolts',
              page: 2,
              lifecycle_state: 'DRAFT',
              item_id: null,
              revision_id: null,
            },
          ],
        }),
      },
    ]);
    renderPanel(null);
    ask('What torque do we use for M6 bolts?');
    const sources = await screen.findAllByRole('list', { name: 'Knowledge sources' });
    expect(sources[0]).toHaveTextContent('[T1] Fastener torque procedure, Metric bolts, page 2');
    expect(sources[0]).toHaveTextContent('Procedure (draft)');
  });

  it('hands viewer answers to the page and closes the panel', async () => {
    const onViewerAction = vi.fn<(command: AssistantViewerCommand) => void>();
    routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({
          message_id: 'm1',
          intent: 'VIEWER_HIGHLIGHT',
          actions: [
            {
              type: 'SET_VIEW',
              snapshot_id: 's1',
              parts: [{ ids: ['p1'], selected: false, do: 'select' }],
            },
          ],
        }),
      },
    ]);
    renderPanel(revisionPage({ isAssembly: true, onViewerAction }));
    ask('Highlight all bearings');
    await waitFor(() =>
      expect(onViewerAction).toHaveBeenCalledWith({
        type: 'SET_VIEW',
        snapshot_id: 's1',
        parts: [{ ids: ['p1'], selected: false, do: 'select' }],
        id: 'm1',
      })
    );
    expect(screen.queryByRole('complementary', { name: 'Ask Modelryx' })).not.toBeInTheDocument();
  });

  it('says why an answer cannot change a 3D view that is not open', async () => {
    const action = {
      type: 'SET_VIEW',
      snapshot_id: 's1',
      show_all: false,
      parts: [],
      section: null,
      explosion: null,
      color_by: null,
      look_from: 'top',
      fit: false,
    };
    routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({ intent: 'VIEWER_CHANGE', actions: [action] }),
      },
    ]);
    renderPanel(itemAssistantPage({ itemId: 'i1', itemNumber: 'P-100', isAssembly: false }));
    ask('Look from the top');
    expect(await screen.findByText('Open a revision to see this in its 3D view.')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument();
  });

  it('shows assembly usage grouped by searched revision', async () => {
    routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({
          intent: 'ASSEMBLY_IMPACT',
          answer: 'Checked 1 of 1 retrieved revisions in current assemblies.',
          assembly_impact: {
            scope: 'current',
            coverage: { retrieved_revisions: 1, checked_revisions: 1, status: 'complete' },
            matches: [
              {
                item_id: 'p1',
                revision_id: 'pr1',
                item_number: 'BRG-1',
                revision_code: 'A',
                search_evidence_id: 'T1',
                usage: {
                  evidence_id: 'T2',
                  depth: 5,
                  partial: false,
                  assembly_revision_count: 1,
                  assemblies: [
                    {
                      item_id: 'a1',
                      revision_id: 'ar1',
                      item_number: 'ASM-9',
                      revision_code: 'B',
                      direct: true,
                      total_quantity: 2,
                    },
                  ],
                },
              },
            ],
          },
        }),
      },
    ]);
    renderPanel(null);
    ask('Which assemblies use BRG-1?');
    const usage = await screen.findByRole('list', { name: 'Current assembly usage' });
    expect(within(usage).getByText('1 assembly revision found · Checked through depth 5'));
    expect(within(usage).getByRole('link', { name: 'ASM-9, revision B' })).toHaveAttribute(
      'href',
      '/items/a1/revisions/ar1'
    );
    expect(within(usage).getByText(/Recorded quantity 2/)).toBeInTheDocument();
  });

  it('lists, reopens and deletes saved conversations', async () => {
    const fetchMock = routeFetch([
      {
        path: /assistant\/conversations\?limit=50$/,
        body: [
          {
            id: 'c7',
            title: 'Modelryx Assistant',
            preview: 'Find parts with holes',
            created_at: '2026-12-10T10:00:00Z',
            updated_at: '2026-12-10T10:05:00Z',
          },
          {
            id: 'c8',
            title: 'Modelryx Assistant',
            preview: null,
            created_at: '2026-12-09T10:00:00Z',
            updated_at: '2026-12-09T10:05:00Z',
          },
        ],
      },
      {
        path: /assistant\/conversations\/c7$/,
        body: {
          id: 'c7',
          title: 'Modelryx Assistant',
          created_at: '2026-12-10T10:00:00Z',
          messages: [
            {
              id: 'u1',
              role: 'user',
              content: 'Find parts with holes',
              context: {},
              response: {},
              created_at: '2026-12-10T10:00:00Z',
            },
            {
              id: 'm1',
              role: 'assistant',
              content: 'Two parts have holes.',
              context: {},
              response: answer({ message_id: 'm1', conversation_id: 'c7' }),
              created_at: '2026-12-10T10:00:01Z',
            },
          ],
        },
      },
      { method: 'DELETE', path: /assistant\/conversations\/c8$/, status: 204 },
      { method: 'POST', path: /assistant\/messages$/, status: 201, body: answer() },
    ]);
    renderPanel(null);
    fireEvent.click(screen.getByRole('button', { name: 'History' }));
    expect(await screen.findByText('Find parts with holes')).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole('button', {
        name: 'Delete conversation: Conversation with withheld sources',
      })
    );
    await waitFor(() =>
      expect(screen.queryByText('Conversation with withheld sources')).not.toBeInTheDocument()
    );
    fireEvent.click(screen.getByRole('button', { name: /^Find parts with holes ?Last question/ }));
    expect(await screen.findByText('Two parts have holes.')).toBeInTheDocument();
    ask('Which of them are released?');
    await waitFor(() => expect(sentBodies(fetchMock)).toHaveLength(1));
    expect(sentBodies(fetchMock)[0].conversation_id).toBe('c7');
  });

  it('is replaced by the full page on /ai, which keeps the same conversation', async () => {
    routeFetch([
      { path: /ai\/status$/, body: { indexed_revisions: 3, assistant_retention_days: 30 } },
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({ answer: 'Engineering search complete.' }),
      },
    ]);
    render(
      <MemoryRouter initialEntries={['/ai']}>
        <AssistantProvider>
          <AiAssistant />
          <AssistantPanel hidden />
        </AssistantProvider>
      </MemoryRouter>
    );
    expect(screen.queryByRole('button', { name: /Ask Modelryx/ })).not.toBeInTheDocument();
    ask('Find bearings');
    expect(await screen.findByText('Engineering search complete.')).toBeInTheDocument();
    expect(await screen.findByText(/3 indexed revisions/)).toBeInTheDocument();
  });

  it('shows an answer on a plain HTTP address, where browsers offer no randomUUID', async () => {
    routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        body: answer({ answer: 'Both parts are ABS plastic.' }),
      },
    ]);
    const { getRandomValues } = crypto;
    vi.stubGlobal('crypto', { getRandomValues: getRandomValues.bind(crypto) });
    renderPanel(null);
    fireEvent.click(screen.getByRole('button', { name: 'Find bearings' }));
    expect(await screen.findByText('Both parts are ABS plastic.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ask' })).toBeInTheDocument();
  });

  it('keeps the page when an answer cannot be drawn', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    routeFetch([
      { method: 'POST', path: /assistant\/messages$/, body: answer({ references: null }) },
    ]);
    renderPanel(null);
    fireEvent.click(screen.getByRole('button', { name: 'Find bearings' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Something went wrong');
    expect(screen.getByRole('button', { name: /^Ask Modelryx/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'New' }));
    expect(await screen.findByLabelText('Suggested questions')).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it('lists what you can ask and asks a selected guide question', async () => {
    const fetchMock = routeFetch([
      {
        method: 'POST',
        path: /assistant\/messages$/,
        status: 201,
        body: answer({ intent: 'ENGINEERING_SEARCH', answer: 'Two parts have holes.' }),
      },
    ]);
    renderPanel(null);
    fireEvent.click(screen.getByRole('button', { name: 'Guide' }));
    const guide = screen.getByLabelText('What can I ask?');
    expect(
      within(guide).getByRole('heading', { name: 'With an assembly open' })
    ).toBeInTheDocument();
    // Questions that need a real part number are examples, not buttons.
    expect(within(guide).getByText(/Which released assemblies use PF-100\?/)).toBeInTheDocument();
    expect(
      within(guide).queryByRole('button', { name: 'Which released assemblies use PF-100?' })
    ).not.toBeInTheDocument();

    fireEvent.click(within(guide).getByRole('button', { name: 'Find parts with holes' }));

    expect(await screen.findByText('Two parts have holes.')).toBeInTheDocument();
    expect(sentBodies(fetchMock)[0].message).toBe('Find parts with holes');
    expect(screen.getByRole('button', { name: 'Guide' })).toBeInTheDocument();
  });
});
