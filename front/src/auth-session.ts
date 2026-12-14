/**
 * Browser sign-in session.
 *
 * The access token lives in memory only, never in localStorage, so injected script cannot
 * lift a long-lived credential from storage. The server keeps the session in an HttpOnly
 * refresh cookie scoped to /api/v1/auth; this module renews the short-lived access token
 * before it expires and after a 401. See docs/security/browser-sessions.md.
 */

/** Storage key used by builds before browser sessions; read once to move it into memory. */
export const LEGACY_TOKEN_KEY = 'modelryx-token';
export const AUTH_REQUIRED_EVENT = 'modelryx-auth-required';
const SESSION_HEADER = { 'X-Modelryx-Session': '1' };
const REFRESH_LOCK = 'modelryx-session-refresh';
/** Renew this long before the access token expires. */
const RENEW_BEFORE_MS = 2 * 60 * 1000;

let accessToken: string | null = null;
let expiresAt = 0;
let canRefresh = false;
let renewTimer: ReturnType<typeof setTimeout> | undefined;
let refreshing: Promise<boolean> | null = null;

export type TokenResult = {
  access_token: string;
  expires_in: number;
  display_name: string;
  role: string;
  roles: string[];
};

const serverUrl = () => (localStorage.getItem('modelryx-server') ?? '').replace(/\/+$/, '');

export function getAccessToken(): string | null {
  return accessToken;
}

export function authorizationHeader(): Record<string, string> {
  return accessToken ? { Authorization: `Bearer ${accessToken}` } : {};
}

function scheduleRenewal() {
  if (renewTimer !== undefined) clearTimeout(renewTimer);
  renewTimer = undefined;
  if (!accessToken || !canRefresh) return;
  const delay = Math.max(5_000, expiresAt - Date.now() - RENEW_BEFORE_MS);
  renewTimer = setTimeout(() => void refreshAccessToken(), delay);
}

/** Keep a token from sign-in or refresh. `refreshable` is false for a legacy stored token. */
export function setAccessToken(token: string, expiresInSeconds: number, refreshable = true) {
  accessToken = token;
  expiresAt = Date.now() + expiresInSeconds * 1000;
  canRefresh = refreshable;
  scheduleRenewal();
}

export function clearAccessToken() {
  accessToken = null;
  expiresAt = 0;
  canRefresh = false;
  if (renewTimer !== undefined) clearTimeout(renewTimer);
  renewTimer = undefined;
  localStorage.removeItem(LEGACY_TOKEN_KEY);
}

/** Forget the token and send the user to the sign-in screen. */
export function requireSignIn() {
  clearAccessToken();
  window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT));
}

function tokenExpiry(token: string): number | null {
  try {
    const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const claims = JSON.parse(atob(payload)) as { exp?: unknown };
    return typeof claims.exp === 'number' ? claims.exp * 1000 : null;
  } catch {
    return null;
  }
}

/**
 * Move a token saved by an older build out of localStorage into memory, so a signed-in
 * user stays signed in across the upgrade until that token expires. Returns true if one
 * was found and is still valid.
 */
export function adoptLegacyToken(): boolean {
  const stored = localStorage.getItem(LEGACY_TOKEN_KEY);
  localStorage.removeItem(LEGACY_TOKEN_KEY);
  if (!stored) return false;
  const expiry = tokenExpiry(stored);
  if (expiry === null || expiry <= Date.now()) return false;
  setAccessToken(stored, (expiry - Date.now()) / 1000, false);
  return true;
}

async function postSession(path: string, body?: unknown): Promise<Response> {
  return fetch(`${serverUrl()}/api/v1/auth/${path}`, {
    method: 'POST',
    credentials: 'include',
    headers: {
      ...SESSION_HEADER,
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

async function refreshOnce(): Promise<boolean> {
  let response: Response;
  try {
    response = await postSession('refresh');
  } catch {
    return false;
  }
  if (!response.ok) {
    if (response.status === 401 || response.status === 403) clearAccessToken();
    return false;
  }
  const result = (await response.json()) as TokenResult;
  setAccessToken(result.access_token, result.expires_in);
  return true;
}

/**
 * Get a new access token from the session cookie. Concurrent callers share one request,
 * and tabs take turns through a Web Lock so they do not race to rotate the same cookie.
 */
export function refreshAccessToken(): Promise<boolean> {
  if (!serverUrl()) return Promise.resolve(false);
  if (!refreshing) {
    const locks = typeof navigator !== 'undefined' ? navigator.locks : undefined;
    // The lock's callback result is a promise; unwrap it so callers get the boolean.
    const run: Promise<boolean> = locks
      ? locks.request(REFRESH_LOCK, refreshOnce).then((value) => value)
      : refreshOnce();
    const pending = run.finally(() => {
      refreshing = null;
    });
    refreshing = pending;
    return pending;
  }
  return refreshing;
}

/** Renew the token if it is missing or about to expire (for example after the laptop slept). */
export async function ensureFreshToken(): Promise<void> {
  if (!accessToken || !canRefresh || expiresAt - Date.now() > RENEW_BEFORE_MS) return;
  await refreshAccessToken();
}

/**
 * fetch with the access token. On 401 it renews the token once and retries; if that fails
 * the 401 response is returned and the caller decides how to report it.
 */
export async function authorizedFetch(input: string | URL, init: RequestInit = {}) {
  await ensureFreshToken();
  const send = () =>
    fetch(input, { ...init, headers: { ...authorizationHeader(), ...headersOf(init) } });
  const response = await send();
  if (response.status !== 401 || !canRetry(init)) return response;
  return (await refreshAccessToken()) ? send() : response;
}

function headersOf(init: RequestInit): Record<string, string> {
  const headers = init.headers;
  if (!headers) return {};
  if (headers instanceof Headers) return Object.fromEntries(headers.entries());
  if (Array.isArray(headers)) return Object.fromEntries(headers);
  return headers as Record<string, string>;
}

/** A streamed body cannot be sent twice. */
function canRetry(init: RequestInit): boolean {
  return !(typeof ReadableStream !== 'undefined' && init.body instanceof ReadableStream);
}

/** Sign in and start a browser session (sets the HttpOnly refresh cookie). */
export async function signIn(url: string, username: string, password: string) {
  const server = url.trim().replace(/\/+$/, '');
  let response: Response;
  try {
    response = await fetch(`${server}/api/v1/auth/login`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json', ...SESSION_HEADER },
      body: JSON.stringify({ username, password, session: true }),
    });
  } catch {
    throw new Error(
      `Cannot connect to ${url}. Check the server URL, network connection, and allowed frontend origin.`
    );
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new Error(
      typeof result.detail === 'string' ? result.detail : `Sign in failed (${response.status})`
    );
  localStorage.setItem('modelryx-server', server);
  localStorage.removeItem(LEGACY_TOKEN_KEY);
  setAccessToken(result.access_token, result.expires_in);
  return result as TokenResult;
}

/** End the browser session on the server and forget the token. */
export async function signOut(): Promise<void> {
  try {
    if (serverUrl()) await postSession('logout');
  } catch {
    // Still sign out locally; the server session expires on its own.
  } finally {
    clearAccessToken();
  }
}

/**
 * Restore a session when the app starts: a legacy stored token if one is still valid,
 * otherwise the refresh cookie. Returns true when there is a token to use.
 */
export async function restoreSession(): Promise<boolean> {
  if (adoptLegacyToken()) return true;
  return refreshAccessToken();
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && accessToken && canRefresh) {
      void ensureFreshToken();
    }
  });
}

/** Test hook: reset module state between tests. */
export function resetSessionForTests() {
  clearAccessToken();
  refreshing = null;
}
