/** Browser-stored client settings. Keep every storage key used by the app here. */

const SERVER_KEY = 'modelryx-server';

/** The API server chosen at sign-in, without a trailing slash, or '' before the first sign-in. */
export function getServerUrl(): string {
  return (localStorage.getItem(SERVER_KEY) ?? '').replace(/\/+$/, '');
}

export function setServerUrl(url: string): void {
  localStorage.setItem(SERVER_KEY, url.trim().replace(/\/+$/, ''));
}

export function hasServerUrl(): boolean {
  return Boolean(localStorage.getItem(SERVER_KEY));
}
