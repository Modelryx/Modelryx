import { platePackage, useCadAgent } from '../support/cad';
import { DESIGNER, REVIEWER } from '../support/stack';
import { expect, processedRevision, signIn, test, uploadedNumbers } from '../support/test';

test('a reviewer approves a part, and its designer releases it', async ({ page, openBrowser }) => {
  await useCadAgent(page, platePackage());
  await signIn(page, DESIGNER);
  await page.goto('/checkin');
  await page.getByRole('button', { name: 'Open CAD File' }).click();
  const list = page.getByRole('listbox', { name: 'Item files' });
  await expect(list.getByRole('option')).toHaveCount(3);
  const number = (await uploadedNumbers(list))['Plate.ipt'];
  await page.getByRole('button', { name: 'Commit New Item (3 files)' }).click();
  const revision = await processedRevision(number);
  const status = page.getByLabel('Revision status');

  await test.step('the designer asks for approval', async () => {
    await page.goto(revision);
    await page.getByRole('button', { name: 'Request approval' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByLabel('What should reviewers verify?').fill('Check the size of the plate.');
    await dialog.getByRole('button', { name: 'Request approval' }).click();
    await expect(dialog.getByText('Review request submitted.')).toBeVisible();
    await dialog.getByRole('button', { name: 'Done' }).click();
    await expect(status).toContainText('Review pending');
  });

  await test.step('the reviewer finds the request and approves it', async () => {
    const reviewer = await openBrowser(REVIEWER);
    await reviewer.goto('/reviews');
    const request = reviewer.getByRole('article').filter({ hasText: number });
    await expect(request).toContainText('Check the size of the plate.');
    await request.getByRole('button', { name: 'Approve' }).click();
    const dialog = reviewer.getByRole('dialog');
    await dialog.getByLabel('Approval evidence').fill('The size is right.');
    const warnings = dialog.getByLabel('I reviewed and accept the processing warnings.');
    if (await warnings.isVisible()) await warnings.check();
    await dialog.getByRole('button', { name: 'Record approval' }).click();
    await expect(dialog).toBeHidden();
  });

  await test.step('the designer releases the approved version', async () => {
    await page.reload();
    await expect(status).toContainText('Approval: Approved');
    await page.getByRole('button', { name: 'Release revision' }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: 'Release revision' }).click();
    await expect(dialog.getByText('Revision released.')).toBeVisible();
    await dialog.getByRole('button', { name: 'Done' }).click();
    await expect(status).toContainText('Released');
  });
});
