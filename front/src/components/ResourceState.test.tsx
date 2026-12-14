import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ResourceState, useResource, type Resource } from './ResourceState';
import { mockFetch } from '../test/fetch';

describe('useResource', () => {
  it('loads data from the API path', async () => {
    localStorage.setItem('modelryx-server', 'https://api.example');
    const fetchMock = mockFetch(200, [{ id: 'a' }]);
    const { result } = renderHook(() => useResource<{ id: string }[]>('/items'));
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toEqual([{ id: 'a' }]);
    expect(result.current.error).toBe('');
    expect(fetchMock.mock.calls[0][0]).toBe('https://api.example/api/v1/items');
  });

  it('does nothing for a null path', () => {
    const fetchMock = mockFetch(200, {});
    const { result } = renderHook(() => useResource(null));
    expect(result.current).toMatchObject({ loading: false, data: undefined, error: '' });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('reports errors and loads again on retry', async () => {
    let fail = true;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        fail
          ? new Response(JSON.stringify({ detail: 'Not allowed' }), { status: 403 })
          : new Response(JSON.stringify({ ok: true }), { status: 200 })
      )
    );
    const { result } = renderHook(() => useResource<{ ok: boolean }>('/items'));
    await waitFor(() => expect(result.current.error).toBe('Not allowed'));
    fail = false;
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.data).toEqual({ ok: true }));
    expect(result.current.error).toBe('');
  });

  it('hides data from a previous path while the next one loads', async () => {
    mockFetch(200, { name: 'first' });
    const { result, rerender } = renderHook(({ path }) => useResource(path), {
      initialProps: { path: '/items/1' },
    });
    await waitFor(() => expect(result.current.data).toEqual({ name: 'first' }));
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise<Response>(() => {}))
    );
    rerender({ path: '/items/2' });
    expect(result.current.data).toBeUndefined();
    expect(result.current.loading).toBe(true);
  });
});

describe('ResourceState', () => {
  const state = (patch: Partial<Resource<unknown>>): Resource<unknown> => ({
    loading: false,
    error: '',
    retry: vi.fn(),
    ...patch,
  });

  it('shows a loading status', () => {
    render(<ResourceState state={state({ loading: true })} />);
    expect(screen.getByRole('status')).toHaveTextContent('Loading…');
  });

  it('shows the error with a working Retry button', async () => {
    const retry = vi.fn();
    render(<ResourceState state={state({ error: 'Server down', retry })} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Server down');
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it('renders nothing once data is ready', () => {
    const { container } = render(<ResourceState state={state({ data: {} })} />);
    expect(container).toBeEmptyDOMElement();
  });
});
