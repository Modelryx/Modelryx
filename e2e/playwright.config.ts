import { defineConfig } from '@playwright/test';
import { WEB_ORIGIN } from './support/stack';

export default defineConfig({
  testDir: 'tests',
  globalSetup: './support/global-setup.ts',
  // CAD files are processed on the way, one after the other when several tests wait for them.
  timeout: 180_000,
  expect: { timeout: 15_000 },
  workers: 2,
  forbidOnly: !!process.env.CI,
  // A test that only passes the second time is reported as flaky, not hidden.
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI
    ? [['list'], ['html', { open: 'never' }], ['github']]
    : [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: WEB_ORIGIN,
    viewport: { width: 1440, height: 900 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    launchOptions: {
      args: [
        // Plain HTTP on a name that is not localhost, as on a company network. Browsers leave out
        // some functions there, such as crypto.randomUUID.
        '--host-resolver-rules=MAP modelryx.test 127.0.0.1',
        // Draws the 3D preview without a graphics card.
        '--use-angle=swiftshader',
        '--enable-unsafe-swiftshader',
      ],
    },
  },
  webServer: {
    command: 'node scripts/web.mjs build && node scripts/web.mjs serve',
    url: 'http://127.0.0.1:15173',
    timeout: 180_000,
  },
});
