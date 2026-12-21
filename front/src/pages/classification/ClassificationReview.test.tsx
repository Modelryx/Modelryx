import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ClassificationReview, acceptBody } from './ClassificationReview';
import type { ClassificationSuggestion } from './types';

const path = [
  { id: 'c-fast', code: 'FAST', name: 'Fastener' },
  { id: 'c-screw', code: 'FAST.SCREW', name: 'Screw' },
];
const row = (
  id: string,
  extra: Partial<ClassificationSuggestion> = {}
): ClassificationSuggestion => ({
  item_id: id,
  item_number: `P-${id}`,
  name: `Item ${id}`,
  description: null,
  class_id: 'c-screw',
  class_path: path,
  confidence: 'high',
  values: [{ key: 'thread', label: 'Thread', value: 'M6', source: 'name' }],
  candidates: [],
  method: 'rules',
  model_status: 'not_configured',
  reason: '',
  ...extra,
});

afterEach(() => vi.unstubAllGlobals());

describe('Classify items queue', () => {
  it('builds the acceptance body from a suggestion', () => {
    expect(acceptBody(row('1'))).toEqual({
      class_id: 'c-screw',
      attribute_values: { thread: 'M6' },
      accepted_suggestion: 'rules',
    });
  });

  it('accepts the high-confidence suggestions and reloads', async () => {
    const puts: string[] = [];
    let items = [
      row('1'),
      row('2', { confidence: 'low' }),
      row('3', { class_id: null, class_path: [], confidence: null, values: [] }),
    ];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (init?.method === 'PUT') {
          puts.push(url);
          items = items.filter((entry) => !url.includes(`/items/${entry.item_id}/`));
          return new Response('{}', {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({ items, total: items.length }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      })
    );
    render(
      <MemoryRouter>
        <ClassificationReview />
      </MemoryRouter>
    );
    expect(await screen.findByText('3 unclassified item(s)')).toBeInTheDocument();
    expect(screen.getByText('No match')).toBeInTheDocument();
    expect(screen.getAllByText('Fastener › Screw')).toHaveLength(2);
    // Only rows with a class can be accepted.
    expect(screen.getAllByRole('button', { name: /Accept suggestion for/ })).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'Accept 1 high-confidence suggestion(s)' }));
    expect(await screen.findByText('1 item(s) classified.')).toBeInTheDocument();
    expect(puts).toEqual([expect.stringContaining('/items/1/classification')]);
    await waitFor(() => expect(screen.getByText('2 unclassified item(s)')).toBeInTheDocument());
  });
});
