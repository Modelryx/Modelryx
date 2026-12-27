import { test as base, expect, type Locator, type Page } from '@playwright/test';
import { Api, DESIGNER, SERVER_URL, type Account } from './stack';

export { expect };

type Fixtures = {
  /** Fails a test when a page throws, or when its security policy blocks something. */
  pageErrors: void;
  /** Opens a second browser, so that two people can work in one test. */
  openBrowser: (account: Account) => Promise<Page>;
};

function collectErrors(page: Page, errors: string[]) {
  page.on('pageerror', (error) => errors.push(error.stack ?? error.message));
  page.on('console', (message) => {
    if (/Content Security Policy/i.test(message.text())) errors.push(message.text());
  });
}

export const test = base.extend<Fixtures>({
  pageErrors: [
    async ({ page }, use) => {
      const errors: string[] = [];
      collectErrors(page, errors);
      await use();
      expect(errors, 'Errors on the page').toEqual([]);
    },
    { auto: true },
  ],
  openBrowser: async ({ browser }, use) => {
    const errors: string[] = [];
    const opened: Page[] = [];
    await use(async (account) => {
      const context = await browser.newContext();
      const page = await context.newPage();
      collectErrors(page, errors);
      opened.push(page);
      await signIn(page, account);
      return page;
    });
    await Promise.all(opened.map((page) => page.context().close()));
    expect(errors, 'Errors on the page of the second person').toEqual([]);
  },
});

export async function fillSignIn(page: Page, { username, password }: Account) {
  await page.getByLabel('Server URL').fill(SERVER_URL);
  await page.getByLabel('Username').fill(username);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Sign in' }).click();
}

export async function signIn(page: Page, account: Account) {
  await page.goto('/');
  await fillSignIn(page, account);
  await expect(page.getByRole('button', { name: `Account: ${account.name}` })).toBeVisible();
}

type Revision = { id: string; state: string };
type Item = { id: string; item_number: string };
type Stage = {
  item_number: string | null;
  workflow_state: string | null;
  workflow_error_detail: string | null;
};

/** Waits until an uploaded Item is processed, and gives the address of its revision. */
export async function processedRevision(itemNumber: string) {
  const api = await Api.signIn(DESIGNER);
  let found: { path: string; state: string } | undefined;
  await expect
    .poll(
      async () => {
        const { items } = await api.request<{ items: Item[] }>(
          '/items?limit=100&include_incomplete=true'
        );
        const item = items.find(({ item_number }) => item_number === itemNumber);
        if (!item) {
          const { items: stages } = await api.request<{ items: Stage[] }>('/staging?limit=100');
          const stage = stages.find(({ item_number }) => item_number === itemNumber);
          if (stage?.workflow_state === 'FAILED')
            throw new Error(`The upload of ${itemNumber} failed: ${stage.workflow_error_detail}`);
          return 'not created yet';
        }
        const [revision] = await api.request<Revision[]>(`/items/${item.id}/revisions`);
        found = {
          path: `/items/${item.id}/revisions/${revision.id}`,
          state: revision.state,
        };
        return revision.state;
      },
      {
        message: `${itemNumber} is processed`,
        timeout: 150_000,
        intervals: [1000],
      }
    )
    .toMatch(/^(READY|READY_WITH_WARNINGS|FAILED)$/);
  expect(found?.state, `Processing of ${itemNumber}`).toMatch(/^READY/);
  return found!.path;
}

/** The numbers that Modelryx gave to the files of an upload, by file name. */
export async function uploadedNumbers(list: Locator) {
  const rows = list.getByRole('option');
  // The page numbers the files one after the other.
  await expect(list.getByText('Item number pending')).toHaveCount(0);
  const numbers: Record<string, string> = {};
  for (const row of await rows.all()) {
    const name = await row.locator('.assembly-file-identity strong').innerText();
    numbers[name] = (await row.innerText()).match(/\b(?:PART|ASM)-\d+\b/)?.[0] ?? '';
  }
  return numbers;
}

/** Clicks the middle of the 3D preview, once it shows the model. */
export async function clickModel(page: Page) {
  const model = page.getByLabel('3D model preview');
  await expect(page.getByText('Drag to orbit · Scroll to zoom')).toBeVisible({
    timeout: 60_000,
  });
  const box = (await model.boundingBox())!;
  await model.click({ position: { x: box.width / 2, y: box.height / 2 } });
}
