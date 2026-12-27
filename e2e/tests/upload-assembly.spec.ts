import { staplerPackage, useCadAgent } from '../support/cad';
import { DESIGNER } from '../support/stack';
import {
  clickModel,
  expect,
  processedRevision,
  signIn,
  test,
  uploadedNumbers,
} from '../support/test';

test('an assembly with derived parts and drawings is uploaded, shown and explained', async ({
  page,
}) => {
  await useCadAgent(page, staplerPackage());
  await signIn(page, DESIGNER);
  await page.goto('/checkin');
  await page.getByRole('button', { name: 'Open CAD File' }).click();
  await expect(page.getByText('Assembly references resolved: 9 required files')).toBeVisible();

  const list = page.getByRole('listbox', { name: 'Assembly files' });
  await expect(list.getByRole('option')).toHaveCount(9);
  const numbers = await uploadedNumbers(list);
  await page.getByRole('button', { name: /^Commit Assembly/ }).click();
  await expect(page.getByText('Assembly upload complete.')).toBeVisible({
    timeout: 60_000,
  });

  const parts = ['Bottom - Back.ipt', 'Bottom - Front.ipt', 'Channel - Base.ipt', 'Spring.ipt'];
  const paths: Record<string, string> = {};
  for (const name of ['Stapler.iam', 'Bottom.iam', ...parts])
    paths[name] = await processedRevision(numbers[name]);
  const assembly = paths['Stapler.iam'];

  await test.step('the BOM holds the components, without the master part', async () => {
    await page.goto(`${assembly}?section=structure`);
    for (const name of ['Bottom.iam', 'Channel - Base.ipt', 'Spring.ipt'])
      await expect(page.getByRole('link', { name: numbers[name] }).first()).toBeVisible();
    await expect(page.getByRole('link', { name: numbers['Bottom - Master.ipt'] })).toHaveCount(0);
  });

  await test.step('the drawings belong to the assembly', async () => {
    await page.goto(`${assembly}?section=revision-files`);
    for (const name of ['Stapler.dwg', 'Stapler.idw'])
      await expect(page.getByRole('cell', { name, exact: true }).first()).toBeVisible();
  });

  await test.step('a click in the 3D view selects a component', async () => {
    await page.goto(`${assembly}?section=preview`);
    await clickModel(page);
    const structure = page.getByRole('complementary', {
      name: 'Preview model navigation',
    });
    await expect(structure.locator('[aria-pressed="true"]')).toHaveCount(1);
  });

  await test.step('BOM Intelligence explains the material coverage', async () => {
    await page.goto(`${assembly}?section=intelligence`);
    await expect(page.getByRole('progressbar', { name: 'Material coverage' })).toHaveAttribute(
      'value',
      '75'
    );
    await page.getByRole('textbox', { name: 'Question' }).fill('Why is material coverage 75%?');
    await page.getByRole('button', { name: 'Ask', exact: true }).click();
    const answer = page.locator('.bom-answer');
    await expect(answer).toContainText('3 of 4 parts');
    await expect(answer.getByRole('link')).toHaveCount(1);
    await expect(answer.getByRole('link')).toContainText(numbers['Spring.ipt']);
  });

  await test.step('Ask Modelryx answers it too, and the page stays', async () => {
    await page.getByRole('button', { name: /Ask Modelryx/ }).click();
    const panel = page.getByRole('complementary', { name: 'Ask Modelryx' });
    await panel.getByLabel('Ask Modelryx a question').fill('Why is material coverage 75%?');
    await panel.getByRole('button', { name: 'Ask', exact: true }).click();
    const answer = panel.getByRole('article');
    await expect(answer).toContainText('3 of 4 parts');
    await expect(answer).toContainText(numbers['Spring.ipt']);
    // The feedback form below an answer once blanked the page on plain HTTP.
    await answer.getByText('Report or correct this answer').click();
    await expect(answer.getByRole('button', { name: /feedback/i })).toBeVisible();
    await expect(page.getByRole('navigation', { name: 'Revision sections' })).toBeVisible();
  });
});
