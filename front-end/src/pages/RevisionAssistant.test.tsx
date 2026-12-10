import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { mockFetch } from '../test/fetch';
import { RevisionAssistant } from './RevisionAssistant';

const answer = (overrides: Record<string, unknown>) => ({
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

function renderAssistant() {
  render(
    <MemoryRouter>
      <RevisionAssistant
        itemId="i1"
        revisionId="r1"
        revisionCode="A"
        itemNumber="P-100"
        isAssembly={false}
        historical={false}
        onViewerAction={vi.fn()}
      />
    </MemoryRouter>
  );
  fireEvent.click(screen.getByRole('button', { name: /Ask Modelryx/ }));
}

describe('RevisionAssistant', () => {
  it('offers starter questions beyond summaries and features', () => {
    mockFetch(200, {});
    renderAssistant();
    const starters = within(screen.getByLabelText('Suggested questions'));
    for (const question of [
      'Find similar parts',
      'Check the latest validation result',
      'Which released assemblies use this revision?',
    ]) {
      expect(starters.getByRole('button', { name: question })).toBeInTheDocument();
    }
  });

  it('shows guidance suggestions and asks one when clicked', async () => {
    const fetchMock = mockFetch(
      201,
      answer({
        intent: 'GUIDANCE',
        answer:
          "I can't answer that question yet in this workspace. Try one of these questions instead:",
        suggestions: ['Which current assemblies use this revision?', 'Show revision history'],
      })
    );
    renderAssistant();
    fireEvent.change(screen.getByLabelText('Ask about this revision'), {
      target: { value: 'What are the parent assemblies?' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
    const group = await screen.findByRole('group', { name: 'Try asking' });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    fireEvent.click(within(group).getByRole('button', { name: 'Show revision history' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const body = JSON.parse(String(fetchMock.mock.calls[1][1]?.body));
    expect(body.message).toBe('Show revision history');
    expect(body.conversation_id).toBe('c1');
  });
});
