import { readFileSync } from 'node:fs';

/** The addresses that the browser uses; see launchOptions in playwright.config.ts. */
export const WEB_ORIGIN = 'http://modelryx.test:15173';
export const SERVER_URL = 'http://modelryx.test:18000';
/** Where the web server of compose.https.yaml serves the app and the API together. */
export const HTTPS_ORIGIN = 'https://modelryx.test:15443';
/** The same server for requests of the tests themselves. */
const API = 'http://127.0.0.1:18000/api/v1';

const settings = Object.fromEntries(
  readFileSync(new URL('../stack.env', import.meta.url), 'utf8')
    .split(/\r?\n/)
    .filter((line) => line && !line.startsWith('#'))
    .map((line) => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)])
);

export type Account = { username: string; password: string; name: string };
export const ADMIN: Account = {
  username: settings.MODELRYX_BOOTSTRAP_ADMIN_USERNAME,
  password: settings.MODELRYX_BOOTSTRAP_ADMIN_PASSWORD,
  name: 'Administrator',
};
export const DESIGNER: Account = {
  username: 'e2e-designer',
  password: 'e2e-only-designer-password',
  name: 'Dana Designer',
};
export const REVIEWER: Account = {
  username: 'e2e-reviewer',
  password: 'e2e-only-reviewer-password',
  name: 'Robin Reviewer',
};

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string
  ) {
    super(message);
  }
}

/** Calls the API as one account, for preparations and for waiting; the tests use the pages. */
export class Api {
  private constructor(private readonly token: string) {}

  static async signIn(account: Account) {
    const { username, password } = account;
    const result = await send<{ access_token: string }>('/auth/login', 'POST', {
      username,
      password,
    });
    return new Api(result.access_token);
  }

  request<T>(path: string, method = 'GET', body?: unknown) {
    return send<T>(path, method, body, this.token);
  }
}

async function send<T>(path: string, method: string, body?: unknown, token?: string) {
  const response = await fetch(API + path, {
    method,
    headers: {
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  if (!response.ok)
    throw new ApiError(response.status, `${method} ${path}: ${response.status} ${text}`);
  return (text ? JSON.parse(text) : undefined) as T;
}
