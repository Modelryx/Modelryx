import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useLocation } from 'react-router-dom';
import {
  api,
  type AssistantConversation,
  type AssistantMessageResponse,
  type AssistantRequestContext,
  type AssistantViewerAction,
  type AssistantViewerCommand,
} from '../api';
import { askAssistant } from './stream';
import { ViewerSteps, ViewerStepsContext } from './viewerSteps';

/** What the current page tells Ask Modelryx about itself. Identifiers only. */
export type AssistantPage = {
  /** Shown under the panel title, for example "P-100 · Revision A · Current content". */
  label: string;
  context: AssistantRequestContext;
  /** Starter questions that fit this page. */
  starters: string[];
  /** Shown above the conversation, for example when a historical version is open. */
  notice?: string;
  /** Receives answers that change the 3D view; only pages with a 3D viewer pass one. */
  onViewerAction?: (command: AssistantViewerCommand) => void;
};

export type AssistantExchange = {
  id: string;
  question: string;
  response: AssistantMessageResponse;
};

type PublishedPage = AssistantPage & { token: symbol };

/** The question being answered now, with what the assistant is doing and its draft answer. */
export type AssistantDraft = {
  question: string;
  status: string;
  /** Draft text from the model; replaced by the checked answer when it arrives. */
  text: string;
};

/** What the panel shows: the conversation, the history list or the "What can I ask?" guide. */
export type AssistantView = 'chat' | 'history' | 'guide';

type AssistantState = {
  page: AssistantPage | null;
  open: boolean;
  view: AssistantView;
  conversationId?: string;
  exchanges: AssistantExchange[];
  busy: boolean;
  error: string;
  /** Set while a question is being answered. */
  draft: AssistantDraft | null;
  setOpen: (open: boolean) => void;
  setView: (view: AssistantView) => void;
  /** Resolves true when the answer arrived. */
  send: (message: string) => Promise<boolean>;
  /** Stop the answer being worked out; nothing is saved for that question. */
  stop: () => void;
  newConversation: () => void;
  openConversation: (id: string) => Promise<void>;
  deleteConversation: (id: string) => Promise<void>;
  setPage: (update: (current: PublishedPage | null) => PublishedPage | null) => void;
};

/** Starter questions for pages that publish no item: library-wide questions. */
export const GLOBAL_STARTERS = [
  'Find parts with holes',
  'Find parts with threads',
  'Which parts are made of stainless steel?',
  'Find aluminum parts heavier than 2 kg',
  'Find bearings',
];

/** Shown after the person stops an answer. The question stays in the box to ask again. */
export const STOPPED = 'Stopped. Nothing was saved for this question.';

/** Intent given to replayed answers whose sources can no longer be verified. */
export const WITHHELD_INTENT = 'WITHHELD';

const AssistantContext = createContext<AssistantState | null>(null);

function emptyResponse(id: string, answer: string): AssistantMessageResponse {
  return {
    conversation_id: '',
    message_id: id,
    answer,
    intent: WITHHELD_INTENT,
    references: [],
    actions: [],
    warnings: [],
    trace_id: '',
  };
}

/** Pair stored questions with their answers for replay. Withheld answers keep their notice. */
export function exchangesFromHistory(conversation: AssistantConversation): AssistantExchange[] {
  const exchanges: AssistantExchange[] = [];
  let question: string | null = null;
  for (const message of conversation.messages) {
    if (message.role === 'user') {
      question = message.content;
      continue;
    }
    exchanges.push({
      id: message.id,
      question: question ?? '',
      response: {
        ...emptyResponse(message.id, message.content),
        ...message.response,
        conversation_id: conversation.id,
        message_id: message.id,
        answer: message.content,
      },
    });
    question = null;
  }
  return exchanges;
}

function pageName(pathname: string): string {
  const first = pathname.split('/').filter(Boolean)[0];
  return first ? first.slice(0, 100) : 'home';
}

const OPEN_KEY = 'modelryx-assistant-open';
const DOCKED_QUERY = '(min-width: 1100px)';

function readOpen(): boolean {
  try {
    return localStorage.getItem(OPEN_KEY) === 'true' && isDocked();
  } catch {
    return false;
  }
}

function isDocked(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia(DOCKED_QUERY).matches;
}

export function AssistantProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const [viewerSteps] = useState(() => new ViewerSteps());
  const [published, setPublished] = useState<PublishedPage | null>(null);
  const [open, setOpenState] = useState(() => readOpen());
  const setOpen = useCallback((next: boolean) => {
    setOpenState(next);
    try {
      localStorage.setItem(OPEN_KEY, next ? 'true' : 'false');
    } catch {
      // Storage can be unavailable (private mode); the pane still opens for this visit.
    }
  }, []);
  const [view, setView] = useState<AssistantView>('chat');
  const [conversationId, setConversationId] = useState<string>();
  const [exchanges, setExchanges] = useState<AssistantExchange[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [draft, setDraft] = useState<AssistantDraft | null>(null);
  const inFlight = useRef(false);
  const answering = useRef<AbortController | null>(null);
  // The page and conversation read at send time, so navigation and selection changes made
  // while a question is typed take precedence over earlier context.
  const pageRef = useRef(published);
  pageRef.current = published;
  const pathRef = useRef(location.pathname);
  pathRef.current = location.pathname;
  const conversationRef = useRef(conversationId);
  conversationRef.current = conversationId;
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
      answering.current?.abort();
    };
  }, []);

  const run = useCallback(async (work: () => Promise<void>, failure: string) => {
    if (inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      await work();
      return true;
    } catch (reason) {
      if (active.current) setError(reason instanceof Error ? reason.message : failure);
      return false;
    } finally {
      inFlight.current = false;
      if (active.current) setBusy(false);
    }
  }, []);

  const send = useCallback(
    async (message: string) => {
      const trimmed = message.trim();
      if (!trimmed) return false;
      return run(async () => {
        const page = pageRef.current;
        const controller = new AbortController();
        answering.current = controller;
        const update = (change: (current: AssistantDraft) => AssistantDraft) => {
          if (active.current && answering.current === controller)
            setDraft((current) => (current ? change(current) : current));
        };
        setDraft({ question: trimmed, status: 'Sending the question', text: '' });
        let response: AssistantMessageResponse;
        try {
          response = await askAssistant(
            {
              conversation_id: conversationRef.current ?? null,
              message: trimmed,
              context: {
                workspace: { page: pageName(pathRef.current) },
                ...(page?.context ?? {}),
                ...(page?.onViewerAction
                  ? { view: viewerSteps.view(page.context.item?.revision_id) }
                  : {}),
              },
            },
            {
              onStatus: (status) => update((current) => ({ ...current, status })),
              onDelta: (text) => update((current) => ({ ...current, text: current.text + text })),
              onReset: () => update((current) => ({ ...current, text: '' })),
            },
            controller.signal
          );
        } catch (reason) {
          if (controller.signal.aborted) throw new Error(STOPPED);
          throw reason;
        } finally {
          if (answering.current === controller) answering.current = null;
          if (active.current) setDraft(null);
        }
        if (!active.current) return;
        setConversationId(response.conversation_id);
        setExchanges((current) => [
          ...current,
          { id: response.message_id, question: trimmed, response },
        ]);
        const viewerAction = response.actions.find(
          (action): action is AssistantViewerAction => action.type === 'SET_VIEW'
        );
        if (viewerAction && !page?.onViewerAction)
          viewerSteps.refuse(
            { ...viewerAction, id: response.message_id },
            page?.notice
              ? 'An older version is open, so the 3D view was not changed.'
              : 'Open a revision to see this in its 3D view.'
          );
        else if (viewerAction && page?.onViewerAction) {
          page.onViewerAction({ ...viewerAction, id: response.message_id });
          // A docked pane sits beside the viewer; one that covers the page gets out of the way,
          // unless the user has to press a button first.
          if (!isDocked() && !viewerSteps.held()) setOpen(false);
        }
      }, 'Unable to ask Modelryx');
    },
    [run, setOpen, viewerSteps]
  );

  const stop = useCallback(() => answering.current?.abort(), []);

  const newConversation = useCallback(() => {
    if (inFlight.current) return;
    setConversationId(undefined);
    setExchanges([]);
    setError('');
    setView('chat');
  }, []);

  const openConversation = useCallback(
    async (id: string) => {
      await run(async () => {
        const conversation = await api<AssistantConversation>(
          `/ai/assistant/conversations/${encodeURIComponent(id)}`
        );
        if (!active.current) return;
        setConversationId(conversation.id);
        setExchanges(exchangesFromHistory(conversation));
        setView('chat');
      }, 'Unable to open the conversation');
    },
    [run]
  );

  const deleteConversation = useCallback(
    async (id: string) => {
      await run(async () => {
        await api(`/ai/assistant/conversations/${encodeURIComponent(id)}`, 'DELETE');
        if (!active.current) return;
        if (conversationRef.current === id) {
          setConversationId(undefined);
          setExchanges([]);
        }
      }, 'Unable to delete the conversation');
    },
    [run]
  );

  const value = useMemo<AssistantState>(
    () => ({
      page: published,
      open,
      view,
      conversationId,
      exchanges,
      busy,
      error,
      draft,
      setOpen,
      setView,
      send,
      stop,
      newConversation,
      openConversation,
      deleteConversation,
      setPage: setPublished,
    }),
    [
      published,
      open,
      view,
      conversationId,
      exchanges,
      busy,
      error,
      draft,
      setOpen,
      send,
      stop,
      newConversation,
      openConversation,
      deleteConversation,
    ]
  );
  return (
    <AssistantContext.Provider value={value}>
      <ViewerStepsContext.Provider value={viewerSteps}>{children}</ViewerStepsContext.Provider>
    </AssistantContext.Provider>
  );
}

export function useAssistant(): AssistantState {
  const value = useContext(AssistantContext);
  if (!value) throw new Error('useAssistant must be used inside AssistantProvider');
  return value;
}

/**
 * Tell Ask Modelryx what this page shows. Pass null when the page has nothing to share yet.
 * The page is cleared when the component unmounts.
 */
export function useAssistantPage(page: AssistantPage | null) {
  const { setPage } = useAssistant();
  const handler = useRef(page?.onViewerAction);
  handler.current = page?.onViewerAction;
  const serialized = page
    ? JSON.stringify({
        label: page.label,
        context: page.context,
        starters: page.starters,
        notice: page.notice ?? null,
        viewer: Boolean(page.onViewerAction),
      })
    : '';
  useEffect(() => {
    if (!serialized) return;
    const parsed = JSON.parse(serialized) as Omit<AssistantPage, 'onViewerAction' | 'notice'> & {
      notice: string | null;
      viewer: boolean;
    };
    const token = Symbol('assistant-page');
    setPage(() => ({
      label: parsed.label,
      context: parsed.context,
      starters: parsed.starters,
      ...(parsed.notice ? { notice: parsed.notice } : {}),
      ...(parsed.viewer
        ? { onViewerAction: (command: AssistantViewerCommand) => handler.current?.(command) }
        : {}),
      token,
    }));
    return () => setPage((current) => (current?.token === token ? null : current));
  }, [serialized, setPage]);
}
