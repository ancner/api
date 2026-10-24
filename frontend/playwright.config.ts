import { defineConfig } from '@playwright/test';

const suite = process.env.BROWSER_SUITE ?? 'identity';
if (
  ![
    'identity',
    'data',
    'claims',
    'devices',
    'presence',
    'tasks',
    'appliance',
    'port_only',
  ].includes(suite)
)
  throw new Error('Invalid test suite');

export default defineConfig({
  testDir: './e2e',
  testMatch:
    suite === 'port_only'
      ? '**/port-only.spec.ts'
      : suite === 'appliance'
        ? '**/setup.spec.ts'
        : suite === 'tasks'
          ? '**/tasks.spec.ts'
          : suite === 'data'
            ? '**/data.spec.ts'
            : suite === 'presence'
              ? '**/presence.spec.ts'
              : suite === 'devices'
                ? '**/devices.spec.ts'
                : suite === 'claims'
                  ? '**/claims.spec.ts'
                  : '**/*.spec.ts',
  testIgnore:
    suite === 'identity'
      ? [
          '**/data.spec.ts',
          '**/claims.spec.ts',
          '**/devices.spec.ts',
          '**/presence.spec.ts',
          '**/tasks.spec.ts',
          '**/setup.spec.ts',
          '**/port-only.spec.ts',
        ]
      : [],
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
