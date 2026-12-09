import { describe, expect, it, vi } from 'vitest';
import { ApiError, api, authorizationHeader, login, serverApiUrl } from './workflow-api';
import { mockFetch } from './test/fetch';

const signIn = (server = 'https://api.example', token = 'test-token') => {
  localStorage.setItem('modelryx-server', server);
  localStorage.setItem('modelryx-token', token);
};

describe('serverApiUrl', () => {
  it('prefixes relative paths with the configured server and /api/v1', () => {
    signIn('https://api.example/');
    expect(serverApiUrl('/items')).toBe('https://api.example/api/v1/items');
    expect(serverApiUrl('items')).toBe('https://api.example/api/v1/items');
    expect(serverApiUrl('/api/v1/items')).toBe('https://api.example/api/v1/items');
  });

  it('falls back to the page origin when no server is configured', () => {
    expect(serverApiUrl('/items')).toBe('/api/v1/items');
  });

  it('keeps a server that is mounted under a sub path', () => {
    signIn('https://host.example/pdm');
    expect(serverApiUrl('/items')).toBe('https://host.example/pdm/api/v1/items');
    expect(serverApiUrl('https://host.example/pdm/api/v1/items')).toBe(
      'https://host.example/pdm/api/v1/items'
    );
  });

  it.each([
    'https://other.example/api/v1/items',
    'https://api.example/private',
    '/api/v1/../private',
    'https://user:password@api.example/api/v1/items',
    'https://user@api.example/api/v1/items',
  ])('rejects %s before credentials can leave the browser', (path) => {
    signIn();
    expect(() => serverApiUrl(path)).toThrow('unsupported API address');
  });
});

describe('api', () => {
  it('sends the bearer token and a JSON body', async () => {
    signIn();
    const fetchMock = mockFetch(200, { id: 'item-1' });
    await expect(api('/items', 'POST', { name: 'Bracket' })).resolves.toEqual({ id: 'item-1' });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('https://api.example/api/v1/items');
    expect(init).toMatchObject({
      method: 'POST',
      headers: { Authorization: 'Bearer test-token', 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: 'Bracket' }),
    });
  });

  it('omits auth and content headers when there is no token or body', async () => {
    localStorage.setItem('modelryx-server', 'https://api.example');
    const fetchMock = mockFetch(200, []);
    await api('/items');
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ method: 'GET', headers: {} });
  });

  it('returns undefined for 204 responses', async () => {
    signIn();
    mockFetch(204);
    await expect(api('/items/1', 'DELETE')).resolves.toBeUndefined();
  });

  it('clears the token and asks for sign-in on 401', async () => {
    signIn();
    mockFetch(401, { detail: 'Token expired' });
    const listener = vi.fn();
    window.addEventListener('modelryx-auth-required', listener);
    await expect(api('/items')).rejects.toThrow('Token expired');
    window.removeEventListener('modelryx-auth-required', listener);
    expect(localStorage.getItem('modelryx-token')).toBeNull();
    expect(listener).toHaveBeenCalledOnce();
  });

  it('reads the message from a structured error detail', async () => {
    signIn();
    mockFetch(409, { detail: { message: 'Item is checked out', code: 'CHECKED_OUT' } });
    const error = (await api('/items/1').catch((reason) => reason)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.message).toBe('Item is checked out');
    expect(error.status).toBe(409);
    expect(error.detail).toEqual({ message: 'Item is checked out', code: 'CHECKED_OUT' });
  });

  it('turns FastAPI validation errors into readable text', async () => {
    signIn();
    mockFetch(422, {
      detail: [
        { loc: ['body', 'item_number'], msg: 'Field required' },
        { loc: ['query'], msg: 'Bad query' },
      ],
    });
    await expect(api('/items', 'POST', {})).rejects.toThrow(
      'Item number: Field required; Bad query'
    );
  });

  it('falls back to the status code when the error body is not JSON', async () => {
    signIn();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('gateway down', { status: 502 }))
    );
    await expect(api('/items')).rejects.toThrow('Request failed (502)');
  });

  it('never calls fetch for an address on another origin', async () => {
    signIn();
    const fetchMock = mockFetch(200, {});
    await expect(api('https://other.example/api/v1/items')).rejects.toThrow();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe('login', () => {
  it('posts credentials and returns the session', async () => {
    const fetchMock = mockFetch(200, { access_token: 'abc', display_name: 'Ada' });
    await expect(login('https://api.example/', 'ada', 'secret')).resolves.toMatchObject({
      access_token: 'abc',
    });
    expect(fetchMock.mock.calls[0][0]).toBe('https://api.example/api/v1/auth/login');
  });

  it('surfaces the server message on failure', async () => {
    mockFetch(401, { detail: 'Invalid credentials' });
    await expect(login('https://api.example', 'ada', 'wrong')).rejects.toThrow(
      'Invalid credentials'
    );
  });
});

describe('authorizationHeader', () => {
  it('is empty when signed out and a bearer header when signed in', () => {
    expect(authorizationHeader()).toEqual({});
    signIn();
    expect(authorizationHeader()).toEqual({ Authorization: 'Bearer test-token' });
  });
});
