import { execFileSync } from 'node:child_process';
import { get } from 'node:https';
import { platePackage, useCadAgent } from '../support/cad';
import { DESIGNER, HTTPS_ORIGIN } from '../support/stack';
import { clickModel, expect, processedRevision, test, uploadedNumbers } from '../support/test';

// The test browser does not know the certificate authority; the first test checks it instead.
test.use({ baseURL: HTTPS_ORIGIN, ignoreHTTPSErrors: true });

const { hostname, port } = new URL(HTTPS_ORIGIN);

/** Asks the HTTPS server like a computer that trusts only this certificate authority. */
function request(path: string, ca?: string) {
  type Answer = { status?: number; headers: Record<string, unknown>; body: string };
  return new Promise<Answer>((resolve, reject) => {
    get(
      {
        host: '127.0.0.1',
        port,
        path,
        ca,
        servername: hostname,
        headers: { Host: `${hostname}:${port}` },
      },
      (response) => {
        let body = '';
        response.setEncoding('utf8');
        response.on('data', (chunk) => (body += chunk));
        response.on('error', reject);
        response.on('end', () =>
          resolve({ status: response.statusCode, headers: response.headers, body })
        );
      }
    ).on('error', reject);
  });
}

test('computers that trust the certificate authority reach the app and the API', async () => {
  const root = execFileSync(
    'docker',
    ['exec', 'modelryx-e2e-web-1', 'cat', '/data/caddy/pki/authorities/local/root.crt'],
    { encoding: 'utf8' }
  );
  await expect(request('/')).rejects.toThrow(/certificate/);

  const app = await request('/items/any/page', root);
  expect(app.status).toBe(200);
  expect(app.headers).toMatchObject({
    'content-type': expect.stringContaining('text/html'),
    'cache-control': 'no-cache',
    'strict-transport-security': 'max-age=31536000',
    'content-security-policy': expect.stringContaining("connect-src 'self' http://127.0.0.1:47832"),
    'x-frame-options': 'DENY',
  });
  // The header and the policy in the page both have to let it start the Local CAD Agent.
  const startsAgent = /frame-src [^;]*modelryx-cad:/;
  expect(app.headers['content-security-policy']).toMatch(startsAgent);
  expect(app.body.replaceAll('&#39;', "'")).toMatch(startsAgent);
  expect((await request('/assets/missing.js', root)).status).toBe(404);
  const api = await request('/health/ready', root);
  expect(api.status).toBe(200);
  expect(api.headers['content-type']).toContain('application/json');
});

test('plain HTTP leads to the HTTPS address', async () => {
  const response = await fetch('http://127.0.0.1:15080/library?search=plate', {
    redirect: 'manual',
  });
  expect(response.status).toBe(302);
  expect(response.headers.get('location')).toBe(`${HTTPS_ORIGIN}/library?search=plate`);
});

test('signs in, uploads and shows a part in 3D over HTTPS', async ({ page, context }) => {
  await useCadAgent(page, platePackage());
  await page.goto('/');
  expect(await page.evaluate(() => window.isSecureContext)).toBe(true);
  // The app already knows where the API is.
  await expect(page.getByLabel('Server URL')).toHaveValue(HTTPS_ORIGIN);
  await page.getByLabel('Username').fill(DESIGNER.username);
  await page.getByLabel('Password', { exact: true }).fill(DESIGNER.password);
  await page.getByRole('button', { name: 'Sign in' }).click();
  const account = page.getByRole('button', { name: `Account: ${DESIGNER.name}` });
  await expect(account).toBeVisible();
  const [cookie] = await context.cookies(`${HTTPS_ORIGIN}/api/v1/auth`);
  expect(cookie).toMatchObject({ name: 'modelryx_session', secure: true, httpOnly: true });
  await page.reload();
  await expect(account).toBeVisible();

  await page.goto('/checkin');
  await page.getByRole('button', { name: 'Open CAD File' }).click();
  const list = page.getByRole('listbox', { name: 'Item files' });
  await expect(list.getByRole('option')).toHaveCount(3);
  const number = (await uploadedNumbers(list))['Plate.ipt'];
  await page.getByRole('button', { name: 'Commit New Item (3 files)' }).click();
  await expect(page.getByRole('status').filter({ hasText: /complete|background/ })).toBeVisible();
  await page.goto(`${await processedRevision(number)}?section=preview`);
  await clickModel(page);
  await expect(page.locator('.model-status')).not.toContainText('Drag to orbit');
});
