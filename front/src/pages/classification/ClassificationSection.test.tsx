import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ClassificationSection, toPayloadValue } from './ClassificationSection';
import type {
  ClassAttribute,
  ClassificationSuggestion,
  ItemClassification,
  PartClass,
} from './types';

const attribute = (key: string, extra: Partial<ClassAttribute> = {}): ClassAttribute => ({
  id: `a-${key}`,
  class_id: 'c-screw',
  key,
  label: key[0].toUpperCase() + key.slice(1),
  data_type: 'TEXT',
  unit: null,
  allowed_values: [],
  required: false,
  sort_order: 0,
  ...extra,
});
const material = attribute('material', { class_id: 'c-fast', required: true });
const thread = attribute('thread', {
  data_type: 'ENUM',
  allowed_values: ['M5', 'M6'],
  required: true,
});
const length = attribute('length', { data_type: 'NUMBER', unit: 'mm' });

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
  item_count: 0,
  attributes: [material],
  inherited_attributes: [],
};
const screw: PartClass = {
  ...fastener,
  id: 'c-screw',
  code: 'FAST.SCREW',
  name: 'Screw',
  parent_id: 'c-fast',
  path: [...fastener.path, { id: 'c-screw', code: 'FAST.SCREW', name: 'Screw' }],
  attributes: [thread, length],
  inherited_attributes: [material],
};

const empty: ItemClassification = {
  item_id: 'i1',
  class_id: null,
  class_path: [],
  attributes: [],
  attribute_values: {},
  missing_required: [],
  standard_status: null,
  updated_at: null,
  can_edit: true,
  can_set_status: false,
};

function serve(initial: ItemClassification) {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    let result: unknown = initial;
    if (url.endsWith('/classification/classes')) result = [fastener, screw];
    if (method === 'PUT') {
      result = {
        ...initial,
        class_id: 'c-screw',
        class_path: screw.path,
        attributes: [material, thread, length],
        attribute_values: { thread: 'M6', length: 20 },
        missing_required: ['material'],
        standard_status: 'PREFERRED',
      };
    }
    return new Response(JSON.stringify(result), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe('Item classification', () => {
  it('classifies an item with inherited and own attributes', async () => {
    const calls = serve(empty);
    render(<ClassificationSection itemId="i1" />);
    expect(await screen.findByText('This item has no class yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Classify item' }));
    fireEvent.change(screen.getByLabelText('Class'), { target: { value: 'c-screw' } });
    // Inherited attribute first, then the class's own.
    const labels = screen.getAllByRole('combobox').map((element) => element.closest('label'));
    expect(labels.map((label) => label?.textContent?.split('\n')[0])).toEqual([
      expect.stringContaining('Class'),
      expect.stringContaining('Thread'),
    ]);
    expect(screen.queryByLabelText('Standard status')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Thread/), { target: { value: 'M6' } });
    fireEvent.change(screen.getByLabelText(/Length \(mm\)/), { target: { value: '20' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Classification saved.')).toBeInTheDocument();
    const put = calls.find((call) => call.method === 'PUT');
    expect(put?.body).toEqual({
      class_id: 'c-screw',
      attribute_values: { material: null, thread: 'M6', length: 20 },
    });
    expect(screen.getByText('Fastener › Screw')).toBeInTheDocument();
    expect(screen.getByText('20 mm')).toBeInTheDocument();
    expect(screen.getByText('Preferred')).toBeInTheDocument();
    expect(screen.getByText('Missing required: Material')).toBeInTheDocument();
  });

  it('lets a reviewer set only the standard status', async () => {
    const classified: ItemClassification = {
      ...empty,
      class_id: 'c-screw',
      class_path: screw.path,
      attributes: [material, thread, length],
      attribute_values: { material: 'Steel', thread: 'M5' },
      can_edit: false,
      can_set_status: true,
    };
    const calls = serve(classified);
    render(<ClassificationSection itemId="i1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit classification' }));
    expect(screen.getByLabelText('Class')).toBeDisabled();
    expect(screen.getByLabelText(/Material/)).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Remove classification' })).toBeNull();
    fireEvent.change(screen.getByLabelText('Standard status'), {
      target: { value: 'PREFERRED' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Classification saved.');
    expect(calls.find((call) => call.method === 'PUT')?.body).toMatchObject({
      attribute_values: { material: 'Steel', thread: 'M5', length: null },
      standard_status: 'PREFERRED',
    });
  });

  it('hides editing from readers', async () => {
    serve({ ...empty, can_edit: false });
    render(<ClassificationSection itemId="i1" />);
    await screen.findByText('This item has no class yet.');
    expect(screen.queryByRole('button', { name: 'Classify item' })).toBeNull();
  });

  it('fills the form from a suggestion and records the acceptance', async () => {
    const suggestion: ClassificationSuggestion = {
      item_id: 'i1',
      item_number: 'P-1',
      name: 'Hex screw M6x20',
      description: null,
      class_id: 'c-screw',
      class_path: screw.path,
      confidence: 'high',
      values: [
        { key: 'thread', label: 'Thread', value: 'M6', source: '"M6" appears in the item text' },
        { key: 'length', label: 'Length', value: 20, source: 'length from "M6x20"' },
      ],
      candidates: [],
      method: 'rules',
      model_status: 'not_configured',
      reason: '"Screw" appears in the item text',
    };
    const calls = serve(empty);
    const fetchMock = vi.mocked(fetch);
    const original = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (input, init) => {
      if (String(input).endsWith('/classification/suggest')) {
        calls.push({ method: 'POST', url: String(input) });
        return new Response(JSON.stringify(suggestion), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return original(input, init);
    });
    render(<ClassificationSection itemId="i1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Suggest class' }));
    expect(await screen.findByText('Suggested by rules')).toBeInTheDocument();
    expect(screen.getByText('High confidence')).toBeInTheDocument();
    expect(screen.getByLabelText('Class')).toHaveValue('c-screw');
    expect(screen.getByLabelText(/Thread/)).toHaveValue('M6');
    expect(screen.getByLabelText(/Length \(mm\)/)).toHaveValue(20);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Classification saved.');
    expect(calls.find((call) => call.method === 'PUT')?.body).toEqual({
      class_id: 'c-screw',
      attribute_values: { material: null, thread: 'M6', length: 20 },
      accepted_suggestion: 'rules',
    });
  });

  it('converts typed values for the API', () => {
    expect(toPayloadValue(length, '2.5')).toBe(2.5);
    expect(toPayloadValue(length, ' ')).toBeNull();
    expect(toPayloadValue(attribute('locking', { data_type: 'BOOLEAN' }), 'false')).toBe(false);
    expect(toPayloadValue(thread, 'M5')).toBe('M5');
  });
});
