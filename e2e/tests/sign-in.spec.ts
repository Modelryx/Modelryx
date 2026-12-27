import { DESIGNER } from '../support/stack';
import { expect, fillSignIn, signIn, test } from '../support/test';

test('the tests run without a secure context, as on a company network', async ({ page }) => {
  await page.goto('/');
  expect(await page.evaluate(() => window.isSecureContext)).toBe(false);
});

test('refuses a wrong password', async ({ page }) => {
  await page.goto('/');
  await fillSignIn(page, { ...DESIGNER, password: 'not-the-password' });
  await expect(page.getByRole('alert')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible();
});

test('keeps the session after a reload and ends it with Sign out', async ({ page }) => {
  await signIn(page, DESIGNER);
  const account = page.getByRole('button', {
    name: `Account: ${DESIGNER.name}`,
  });
  await page.reload();
  await expect(account).toBeVisible();

  await account.click();
  await page.getByRole('button', { name: 'Sign out' }).click();
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible();
});
