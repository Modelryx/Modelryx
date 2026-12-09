import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  LEGACY_TOKEN_KEY,
  authorizedFetch,
  getAccessToken,
  refreshAccessToken,
  restoreSession,
  setAccessToken,
  signIn,
  signOut,
} from './auth-session';
import { mockFetch } from './test/fetch';

const SERVER = 'https://api.example';

function jwt(expSeconds: number) {
  const encode = (value: object) =>
    btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${encode({ alg: 'HS256' })}.${encode({ exp: expSeconds })}.signature`;
}

const tokenBody = (token: string) => ({
  access_token: token,
  expires_in: 900,
  display_name: 'Ada',
  role: 'designer',
  roles: ['designer'],
});

afterEach(() => {
  vi.useRealTimers();
});

describe('signIn', () => {
  it('starts a browser session and keeps the token out of storage', async () => {
    const fetchMock = mockFetch(200, tokenBody('abc'));
    await signIn(`${SERVER}/`, 'ada', 'secret');
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(`${SERVER}/api/v1/auth/login`);
    expect(init).toMatchObject({
      method: 'POST',
      credentials: 'include',
      headers: { 'X-Modelryx-Session': '1' },
    });
    expect(JSON.parse(String(init?.body))).toEqual({
      username: 'ada',
      password: 'secret',
      session: true,
    });
    expect(getAccessToken()).toBe('abc');
    expect(localStorage.getItem('modelryx-server')).toBe(SERVER);
    expect(JSON.stringify(localStorage)).not.toContain('abc');
  });

  it('surfaces the server message on failure', async () => {
    mockFetch(401, { detail: 'Invalid username or password' });
    await expect(signIn(SERVER, 'ada', 'wrong')).rejects.toThrow('Invalid username or password');
    expect(getAccessToken()).toBeNull();
  });
});

describe('restoreSession', () => {
  it('moves a token saved by an older build into memory', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    const legacy = jwt(Math.floor(Date.now() / 1000) + 600);
    localStorage.setItem(LEGACY_TOKEN_KEY, legacy);
    const fetchMock = mockFetch(200, {});
    await expect(restoreSession()).resolves.toBe(true);
    expect(getAccessToken()).toBe(legacy);
    expect(localStorage.getItem(LEGACY_TOKEN_KEY)).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('drops an expired legacy token and uses the session cookie', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    localStorage.setItem(LEGACY_TOKEN_KEY, jwt(Math.floor(Date.now() / 1000) - 60));
    const fetchMock = mockFetch(200, tokenBody('fresh'));
    await expect(restoreSession()).resolves.toBe(true);
    expect(fetchMock.mock.calls[0][0]).toBe(`${SERVER}/api/v1/auth/refresh`);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ credentials: 'include' });
    expect(getAccessToken()).toBe('fresh');
    expect(localStorage.getItem(LEGACY_TOKEN_KEY)).toBeNull();
  });

  it('reports no session when the cookie is missing or expired', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    mockFetch(401, { detail: 'Your session has ended. Sign in again.' });
    await expect(restoreSession()).resolves.toBe(false);
    expect(getAccessToken()).toBeNull();
  });
});

describe('refreshAccessToken', () => {
  it('shares one request between concurrent callers', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    const fetchMock = mockFetch(200, tokenBody('fresh'));
    const results = await Promise.all([refreshAccessToken(), refreshAccessToken()]);
    expect(results).toEqual([true, true]);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it('renews the token shortly before it expires', async () => {
    vi.useFakeTimers();
    localStorage.setItem('modelryx-server', SERVER);
    const fetchMock = mockFetch(200, tokenBody('renewed'));
    setAccessToken('first', 900);
    await vi.advanceTimersByTimeAsync(12 * 60 * 1000);
    expect(fetchMock).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(2 * 60 * 1000);
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(getAccessToken()).toBe('renewed');
  });
});

describe('authorizedFetch', () => {
  it('renews the token after a 401 and retries once', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    setAccessToken('stale', 900);
    const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      if (String(input).endsWith('/auth/refresh'))
        return new Response(JSON.stringify(tokenBody('fresh')), { status: 200 });
      const auth = (init?.headers as Record<string, string>).Authorization;
      return new Response('{}', { status: auth === 'Bearer fresh' ? 200 : 401 });
    });
    vi.stubGlobal('fetch', fetchMock);
    const response = await authorizedFetch(`${SERVER}/api/v1/items`, { method: 'PUT', body: 'x' });
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[2][1]).toMatchObject({
      method: 'PUT',
      body: 'x',
      headers: { Authorization: 'Bearer fresh' },
    });
  });

  it('returns the 401 when the session has ended', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    setAccessToken('stale', 900);
    const fetchMock = mockFetch(401, {});
    const response = await authorizedFetch(`${SERVER}/api/v1/items`);
    expect(response.status).toBe(401);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(getAccessToken()).toBeNull();
  });
});

describe('signOut', () => {
  it('ends the server session and forgets the token', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    setAccessToken('abc', 900);
    const fetchMock = mockFetch(204);
    await signOut();
    expect(fetchMock.mock.calls[0][0]).toBe(`${SERVER}/api/v1/auth/logout`);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({
      method: 'POST',
      credentials: 'include',
      headers: { 'X-Modelryx-Session': '1' },
    });
    expect(getAccessToken()).toBeNull();
  });

  it('still signs out locally when the server cannot be reached', async () => {
    localStorage.setItem('modelryx-server', SERVER);
    setAccessToken('abc', 900);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      })
    );
    await signOut();
    expect(getAccessToken()).toBeNull();
  });
});
