import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ClassificationPanel } from './ClassificationPanel';
import type { PartClass } from '../classification/types';

const fastener: PartClass = {
  id: 'c-fast',
  code: 'FAST',
  name: 'Fastener',
  description: null,
  parent_id: null,
  path: [{ id: 'c-fast', code: 'FAST', name: 'Fastener' }],
  is_active: true,
  effectively_active: true,
  sort_order: 0,
  item_count: 2,
  attributes: [
    {
      id: 'a-thread',
      class_id: 'c-fast',
      key: 'thread',
      label: 'Thread',
      data_type: 'ENUM',
      unit: null,
      allowed_values: ['M5', 'M6'],
      required: true,
      sort_order: 0,
    },
  ],
  inherited_attributes: [],
};

afterEach(() => vi.unstubAllGlobals());

function serve() {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({
        method,
        url: String(input),
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      });
      return new Response(JSON.stringify(method === 'GET' ? [fastener] : {}), {
        status: method === 'GET' ? 200 : 201,
        headers: { 'Content-Type': 'application/json' },
      });
    })
  );
  return calls;
}

describe('Classification admin', () => {
  it('adds the ISO/DIN starter classes', async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'POST') calls.push(String(input));
        const body =
          init?.method === 'POST'
            ? { created_classes: ['FAST', 'FAST.SCREW'], created_attributes: 5 }
            : [fastener];
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      })
    );
    render(<ClassificationPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add ISO/DIN starter classes' }));
    expect(
      await screen.findByText(
        'Added 2 starter classes with 5 attributes. Existing classes were kept as they were.'
      )
    ).toBeInTheDocument();
    expect(calls).toEqual([expect.stringContaining('/classification/starter-tree')]);
  });

  it('adds a subclass under the selected class', async () => {
    const calls = serve();
    render(<ClassificationPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /Fastener/ }));
    const form = screen.getByRole('heading', { name: 'New class' }).closest('form') as HTMLElement;
    fireEvent.change(within(form).getByLabelText('Code'), { target: { value: 'FAST.SCREW' } });
    fireEvent.change(within(form).getByLabelText('Name'), { target: { value: 'Screw' } });
    expect(within(form).getByLabelText('Under Fastener')).toBeChecked();
    fireEvent.click(within(form).getByRole('button', { name: 'Add class' }));
    expect(await screen.findByText('Added Screw.')).toBeInTheDocument();
    expect(calls.find((call) => call.method === 'POST')?.body).toEqual({
      code: 'FAST.SCREW',
      name: 'Screw',
      parent_id: 'c-fast',
    });
  });

  it('adds a list attribute with a key from its label', async () => {
    const calls = serve();
    render(<ClassificationPanel />);
    fireEvent.click(await screen.findByRole('button', { name: /Fastener/ }));
    expect(screen.getByLabelText('Thread allowed values')).toHaveValue('M5, M6');
    const form = screen
      .getByRole('heading', { name: 'New attribute' })
      .closest('form') as HTMLElement;
    fireEvent.change(within(form).getByLabelText('Label'), {
      target: { value: 'Head type' },
    });
    fireEvent.change(within(form).getByLabelText('Type'), { target: { value: 'ENUM' } });
    fireEvent.change(within(form).getByLabelText(/Allowed values/), {
      target: { value: 'Socket, Hex ,Pan' },
    });
    fireEvent.click(within(form).getByRole('button', { name: 'Add attribute' }));
    await screen.findByText('Added Head type to Fastener.');
    expect(calls.find((call) => call.method === 'POST')).toMatchObject({
      url: expect.stringContaining('/classification/classes/c-fast/attributes'),
      body: {
        label: 'Head type',
        key: 'head_type',
        data_type: 'ENUM',
        allowed_values: ['Socket', 'Hex', 'Pan'],
        unit: null,
        required: false,
      },
    });
  });
});
