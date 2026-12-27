import { platePackage, stepFile, useCadAgent } from '../support/cad';
import { DESIGNER, WEB_ORIGIN } from '../support/stack';
import {
  clickModel,
  expect,
  processedRevision,
  signIn,
  test,
  uploadedNumbers,
} from '../support/test';

test('a part with drawings becomes one Item, and its 3D shape can be selected', async ({
  page,
}) => {
  await useCadAgent(page, platePackage());
  await signIn(page, DESIGNER);
  await page.goto('/checkin');
  await page.getByRole('button', { name: 'Open CAD File' }).click();
  await expect(page.getByText('Part document packaged: 3 files.')).toBeVisible();

  const list = page.getByRole('listbox', { name: 'Item files' });
  await expect(list.getByRole('option')).toHaveCount(3);
  await expect(list.getByText('Drawing · attached to model')).toHaveCount(2);
  const number = (await uploadedNumbers(list))['Plate.ipt'];
  await page.getByRole('button', { name: 'Commit New Item (3 files)' }).click();
  await expect(page.getByRole('status').filter({ hasText: /complete|background/ })).toBeVisible();

  const revision = await processedRevision(number);
  await test.step('all three files are saved in the Item', async () => {
    await page.goto(`${revision}?section=revision-files`);
    for (const name of ['Plate.ipt', 'Plate.dwg', 'Plate.idw'])
      await expect(page.getByRole('cell', { name, exact: true }).first()).toBeVisible();
  });

  await test.step('the part was processed, not one of its drawings', async () => {
    await page.goto(`${revision}?section=properties`);
    await expect(page.getByText('Steel').first()).toBeVisible();
  });

  await test.step('the structure and the 3D view select, hide and show the same part', async () => {
    await page.goto(`${revision}?section=preview`);
    const structure = page.getByRole('complementary', {
      name: 'Preview model navigation',
    });
    const part = structure.getByRole('button', {
      name: 'Plate.ipt',
      exact: true,
    });
    await clickModel(page);
    await expect(part).toHaveAttribute('aria-pressed', 'true');
    await page.getByRole('button', { name: 'Clear', exact: true }).click();
    await expect(part).toHaveAttribute('aria-pressed', 'false');
    await part.click();
    await expect(part).toHaveAttribute('aria-pressed', 'true');
    await structure.getByRole('button', { name: 'Hide Plate.ipt' }).click();
    await structure.getByRole('button', { name: 'Show Plate.ipt' }).click();
    await expect(structure.getByRole('button', { name: 'Hide Plate.ipt' })).toBeEnabled();
  });
});

test('a STEP file is converted to a 3D preview', async ({ page }) => {
  await signIn(page, DESIGNER);
  await page.goto('/checkin');
  await page.getByTestId('step-file-input').setInputFiles(stepFile());
  const field = page.getByRole('textbox', { name: 'Item Number' });
  await expect(field).toHaveValue(/^PART-\d+$/);
  const number = await field.inputValue();
  await page.getByRole('button', { name: 'Commit New Item' }).click();

  await page.goto(`${await processedRevision(number)}?section=preview`);
  await clickModel(page);
  await expect(page.locator('.model-status')).not.toContainText('Drag to orbit');
});

test('names the address that the Local CAD Agent must allow', async ({ page }) => {
  await useCadAgent(page, 'forbidden');
  await signIn(page, DESIGNER);
  await page.goto('/checkin');
  await page.getByRole('button', { name: 'Open CAD File' }).click();
  await expect(page.getByRole('alert')).toContainText(`does not allow ${WEB_ORIGIN}`);
});
