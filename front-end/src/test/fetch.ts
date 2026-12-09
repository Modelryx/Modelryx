import { vi } from 'vitest';

/** Replace fetch with a mock that answers every call with the given JSON body and status. */
export function mockFetch(status: number, body?: unknown) {
  const fetchMock = vi.fn(async (..._args: Parameters<typeof fetch>) => {
    return new Response(body === undefined ? null : JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}
