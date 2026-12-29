import { describe, expect, it, vi } from 'vitest';
import { downloadManagedFile, fetchPreviewBlob, login } from './api';
import { getAccessToken, setAccessToken } from './auth-session';
import { mockFetch } from './test/fetch';

const signIn = () => {
  localStorage.setItem('modelryx-server', 'https://api.example');
  setAccessToken('test-token', 900);
};

describe('login', () => {
  it('explains how to fix a server that cannot be reached', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      })
    );
    await expect(login('https://down.example', 'ada', 'secret')).rejects.toThrow(
      'Cannot connect to https://down.example'
    );
  });
});

describe('downloadManagedFile', () => {
  it('refuses download addresses outside the configured server API', async () => {
    signIn();
    const fetchMock = mockFetch(200, {});
    await expect(
      downloadManagedFile('https://evil.example/api/v1/files/1', 'part.step')
    ).rejects.toThrow('unsupported download address');
    await expect(downloadManagedFile('/static/part.step', 'part.step')).rejects.toThrow(
      'unsupported download address'
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('downloads with the token and clicks a temporary link', async () => {
    signIn();
    const fetchMock = mockFetch(200, { content: 'bytes' });
    const createObjectURL = vi.fn(() => 'blob:download');
    vi.stubGlobal(
      'URL',
      class extends URL {
        static createObjectURL = createObjectURL;
        static revokeObjectURL = vi.fn();
      }
    );
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    await downloadManagedFile('/api/v1/files/1/download', 'part.step');
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toBe('https://api.example/api/v1/files/1/download');
    expect(init).toEqual({ headers: { Authorization: 'Bearer test-token' } });
    expect(click).toHaveBeenCalledOnce();
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(document.querySelector('a[download]')).toBeNull();
  });

  it('asks for sign-in again on 401', async () => {
    signIn();
    mockFetch(401);
    await expect(downloadManagedFile('/api/v1/files/1', 'part.step')).rejects.toThrow(
      'Download failed (401)'
    );
    expect(getAccessToken()).toBeNull();
  });
});

describe('fetchPreviewBlob', () => {
  it('only allows revision preview addresses', async () => {
    signIn();
    const fetchMock = mockFetch(200, {});
    const signal = new AbortController().signal;
    await expect(fetchPreviewBlob('/items/1', signal)).rejects.toThrow(
      'unsupported preview address'
    );
    expect(fetchMock).not.toHaveBeenCalled();
    await fetchPreviewBlob('/revisions/r1/preview', signal);
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      'https://api.example/api/v1/revisions/r1/preview'
    );
  });

  it('loads the drawing of a CAD result, and nothing else of its session', async () => {
    signIn();
    const fetchMock = mockFetch(200, {});
    const { signal } = new AbortController();
    await fetchPreviewBlob('/cad-sessions/s1/result/drawing', signal);
    expect(String(fetchMock.mock.calls[0][0])).toBe(
      'https://api.example/api/v1/cad-sessions/s1/result/drawing'
    );
    for (const path of ['/cad-sessions/s1/result', '/cad-sessions/s1/../../auth/me'])
      await expect(fetchPreviewBlob(path, signal)).rejects.toThrow('unsupported preview address');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('loads the model of a new part, but not its other files', async () => {
    signIn();
    const fetchMock = mockFetch(200, {});
    const { signal } = new AbortController();
    await fetchPreviewBlob('/api/v1/part-drafts/p1/files/model', signal);
    await fetchPreviewBlob('/api/v1/part-drafts/p1/files/preview', signal);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (const path of [
      '/part-drafts/p1/files/source',
      '/part-drafts/p1',
      '/part-drafts/p1/discard',
    ])
      await expect(fetchPreviewBlob(path, signal)).rejects.toThrow('unsupported preview address');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('reports the server error detail', async () => {
    signIn();
    mockFetch(404, { detail: 'Preview not generated yet' });
    await expect(
      fetchPreviewBlob('/api/v1/revisions/r1/preview', new AbortController().signal)
    ).rejects.toThrow('Preview not generated yet');
  });

  it('reports progress and keeps the file and its type', async () => {
    signIn();
    const respond = (headers: Record<string, string>) =>
      vi.stubGlobal(
        'fetch',
        vi.fn(
          async () =>
            new Response(
              new ReadableStream({
                start(controller) {
                  controller.enqueue(new Uint8Array([1, 2, 3]));
                  controller.enqueue(new Uint8Array([4]));
                  controller.close();
                },
              }),
              { headers: { 'content-type': 'application/zip', ...headers } }
            )
        )
      );
    const signal = new AbortController().signal;
    const progress = vi.fn();
    respond({ 'content-length': '4' });
    const blob = await fetchPreviewBlob('/revisions/r1/preview', signal, progress);
    expect(progress.mock.calls).toEqual([
      [3, 4],
      [4, 4],
    ]);
    expect([blob.size, blob.type]).toEqual([4, 'application/zip']);

    progress.mockClear();
    respond({ 'content-length': '2', 'content-encoding': 'gzip' });
    await fetchPreviewBlob('/revisions/r1/preview', signal, progress);
    expect(progress.mock.calls).toEqual([
      [3, undefined],
      [4, undefined],
    ]);
  });
});
