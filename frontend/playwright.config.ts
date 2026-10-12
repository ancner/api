import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 60_000,
  globalTimeout: 1_020_000,
  outputDir: '/tmp/browser-results',
  reporter: [['./e2e/safe-reporter.ts']],
  use: {
    baseURL: 'https://api.test:8443',
    browserName: 'chromium',
    ignoreHTTPSErrors: false,
    trace: 'off',
    screenshot: 'off',
    video: 'off',
    launchOptions: { chromiumSandbox: false },
  },
});
