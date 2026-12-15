import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCommitProcessing, useStagingValidation } from './useStagingValidation';

type Route = (url: string, init?: RequestInit) => unknown;

function serve(route: Route) {
  const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = String(input);
    const body = route(url, init);
    return body instanceof Response
      ? body
      : new Response(JSON.stringify(body ?? null), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('useStagingValidation', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('runs validation and loads its history', async () => {
    localStorage.setItem('modelryx-server', 'https://api.example');
    const report = { status: 'PASSED', findings: [] };
    serve((url) => (url.includes('/history') ? [report] : report));
    const { result } = renderHook(() => useStagingValidation('stage-1'));
    await act(() => result.current.runValidation());
    expect(result.current.validation).toEqual(report);
    expect(result.current.validationHistory).toEqual([report]);
    expect(result.current.validationBusy).toBe(false);
    expect(result.current.validationError).toBeNull();
  });

  it('reports a failed run and can be reset', async () => {
    localStorage.setItem('modelryx-server', 'https://api.example');
    serve(() => new Response(JSON.stringify({ detail: 'Stage is locked' }), { status: 409 }));
    const { result } = renderHook(() => useStagingValidation('stage-1'));
    await act(() => result.current.runValidation());
    expect(result.current.validationError).toBe('Stage is locked');
    act(() => result.current.resetValidation());
    expect(result.current.validationError).toBeNull();
    expect(result.current.validation).toBeNull();
  });

  it('ignores validation responses after switching to another staging session', async () => {
    let resolve!: (value: Response) => void;
    const fetchMock = vi.fn(
      () =>
        new Promise<Response>((done) => {
          resolve = done;
        })
    );
    vi.stubGlobal('fetch', fetchMock);
    const { result, rerender } = renderHook((id) => useStagingValidation(id), {
      initialProps: 'first',
    });
    let pending!: Promise<void>;
    act(() => {
      pending = result.current.runValidation();
    });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    rerender('second');
    expect(result.current.validationBusy).toBe(false);
    await act(async () => {
      resolve(Response.json({ status: 'PASSED' }));
      await pending;
    });
    expect(result.current.validation).toBeNull();
    expect(result.current.validationHistory).toEqual([]);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it('does nothing without a staging session', async () => {
    const fetchMock = serve(() => ({}));
    const { result } = renderHook(() => useStagingValidation(null));
    await act(() => result.current.runValidation());
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('useCommitProcessing', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('loads the processing jobs of the committed revision', async () => {
    localStorage.setItem('modelryx-server', 'https://api.example');
    const jobs = [{ id: 'job-1', state: 'SUCCEEDED' }];
    const fetchMock = serve(() => jobs);
    const { result } = renderHook(() => useCommitProcessing('rev-1'));
    await waitFor(() => expect(result.current.commitProcessingLoaded).toBe(true));
    expect(result.current.commitProcessingJobs).toEqual(jobs);
    expect(String(fetchMock.mock.calls[0][0])).toContain('/revisions/rev-1/processing-jobs');
  });

  it('waits until a revision is committed', () => {
    const fetchMock = serve(() => []);
    const { result } = renderHook(() => useCommitProcessing(null));
    expect(result.current.commitProcessingLoaded).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
